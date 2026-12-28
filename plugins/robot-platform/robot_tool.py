"""Native Hermes tool with separate simulated and explicitly enabled platform execution."""

from collections import OrderedDict
from datetime import datetime
import json
import importlib
import os
from pathlib import Path
import re
import sys
import time
from threading import RLock
from zoneinfo import ZoneInfo


TOOL = "robot_platform_dispatch"
SIMULATION_PREFIX = re.compile(r"^\s*(?:离线模拟|模拟测试)[：:]\s*")
ROBOT_DOMAIN = re.compile(r"机器人|配送点|开[舱仓]|关[舱仓]|确认上货|确认取货|货已.*放好|配送任务|AGV", re.I)
SCHEMA = {
    "name": TOOL,
    "description": "运行 robot-platform Skill。用当前用户原话和本会话状态查询、预检或模拟调度机器人。仅有离线模拟数据。",
    "parameters": {"type": "object", "properties": {
        "pickup_category": {"type": "string", "description": "仅用于缺少取货点的品类建议。", "maxLength": 12}
    }, "additionalProperties": False},
}


def voice_answer(result):
    """Shorten a single verified platform receipt only. Keep the journal unchanged."""
    answer = result.get("answer") or "本轮未下发。请说明机器人要做什么，配送请说取货点和送达点。"
    records = result.get("records") or []
    if result.get("result_type") != "execution" or not result.get("ok") or len(records) != 1:
        return answer
    record = records[0]
    lines = answer.splitlines()
    if (record.get("submitted") is not True or not record.get("ok") or len(lines) != 10
            or not lines[4].startswith(("任务状态：CREATED（", "任务状态：DISPATCHING（", "任务状态：EXECUTING（",
                                        "任务状态：COMPLETED（", "任务状态：ACCEPTED（"))
            or not lines[5].startswith("必要提醒：")):
        return answer
    notice = lines[5].removeprefix("必要提醒：")
    return lines[0] + "。" + (notice if notice != "无" else "")


class FixtureClient:
    base_url = "https://offline.invalid"
    config = {"voice_dispatch": True, "application_code": "hermes-robot-simulation", "state_namespace": "dialog-fixtures"}

    def assert_write_allowed(self):
        pass


def register(ctx):
    register_robot(ctx, production=False)


def register_robot(ctx, *, production):
    home = Path(os.environ["HERMES_HOME"])
    skill = home / "skills/robot-platform"
    if not production and not (home / ".robot-simulation-only").is_file():
        raise ValueError("This plugin requires the isolated robot simulation profile")
    scripts = str(skill / "scripts")
    sys.path.insert(0, scripts)
    try:
        from api_client import ApiClient, Platform, RobotError, load_config
        # The CLI resolves this lazily. Preload it before restoring Hermes' import path.
        importlib.import_module("catalog_service")
        from robot_fastpath import handle_fast_task
        from robot_intent import ParserConfig, _future, _query_only, _preview, _negated_operation, _unsupported_text
        from task_service import SnapshotPlatform
        from voice_delivery import advance
        from robot_intent import baggage_call, direct_delivery_plan, delivery_followup
    finally:
        sys.path.remove(scripts)

    data_root = home / ("robot-native" if production else "robot-simulation")
    data_root.mkdir(mode=0o700, exist_ok=True)
    lock = RLock()
    turns = OrderedDict()
    confirmed_replies = OrderedDict()
    sessions = OrderedDict()
    focused = set()

    def log(stage, **fields):
        path = data_root / "tool-trace.jsonl"
        if path.is_file() and path.stat().st_size > 2 * 1024 * 1024:
            path.replace(data_root / "tool-trace.previous.jsonl")
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"time_utc": time.time(), "stage": stage, **fields}, ensure_ascii=False) + "\n")

    def hold_reply(turn_id, answer):
        with lock:
            confirmed_replies[turn_id] = answer
            confirmed_replies.move_to_end(turn_id)
            if len(confirmed_replies) > 256:
                confirmed_replies.popitem(last=False)

    def remember(session_id=None, turn_id=None, user_message=None, **_):
        if not session_id or not turn_id or not isinstance(user_message, str):
            return
        sim = not production or bool(SIMULATION_PREFIX.match(user_message)) or (home / ".robot-simulation-only").exists()
        text = SIMULATION_PREFIX.sub("", user_message, count=1) if sim else user_message
        with lock:
            previous = sessions.pop(session_id, {})
            now = time.monotonic()
            if previous.get("turn") == turn_id:
                sessions[session_id] = previous
                return
            adjacent = previous.get("sim") == sim and now < previous.get("until", 0)
            draft = previous.get("draft") if adjacent else None
            step = advance(text, draft) or {}
            state = dict(turn=turn_id, sim=sim, until=now + 90, draft=step.get("draft"))
            sessions[session_id] = state
            turns[session_id] = (turn_id, user_message, step, sim, previous.get("turn") if adjacent else None)
            turns.move_to_end(session_id)
            if len(sessions) > 256:
                expired, old = sessions.popitem(last=False)
                turns.pop(expired, None)
                focused.discard(old["turn"])
            focused.discard(previous.get("turn"))
            if step.get("converse"):
                return {"context":"本轮只表达个人需求，并未指定操作。按聊天语境自然简短回应，"
                        "若意图不清用一句话问想找附近的店还是想让机器人配送。不要自行查询或调度。"}
            if step.get("lookup"):
                focused.add(turn_id)
                return {"context":"已明确需要机器人配送。直接调用 robot_platform_dispatch。"
                        "可传 pickup_category 表示物品对应的通用品类，不传设备、点位或命令。只调用一次。"}
            if step.get("ask"):
                # No tool, network read or execution is needed for missing fields.
                hold_reply(turn_id, ("离线模拟。 " if sim else "") + step["ask"])
                return {"context":"配送信息待补充。只简短追问缺项，不调用工具，不承诺已提交。"}
            if step or (ROBOT_DOMAIN.search(text) and (
                    baggage_call(text) or direct_delivery_plan(text) or delivery_followup(text))):
                focused.add(turn_id)
                return {"context":"本轮为机器人单项请求或本会话的补充。直接调用 robot_platform_dispatch 一次，"
                        "参数为空对象，无需先读文档。只用本轮工具结果简短回复。"}

    class FixturePlatform(SnapshotPlatform):
        client = FixtureClient()

        def __init__(self, session, record):
            super().__init__(json.loads((skill / "references/offline-example.json").read_text(encoding="utf-8")))
            self.record = record
            from hashlib import sha256
            self.path = data_root / ("tasks-" + sha256(session.encode()).hexdigest() + ".json")
            if self.path.exists():
                self.data["tasks"].update(json.loads(self.path.read_text(encoding="utf-8")))
            self.data["robots"].append({
                "id": "offline-delivery-1", "name": "配送机器人1", "type": "DELIVERY",
                "onlineStatus": "ONLINE", "managementStatus": "ENABLED", "workStatus": "IDLE",
                "battery": 76, "supportedTaskTypes": ["DELIVERY", "CALL"],
            })
            for task_type in ("DELIVERY", "CALL"):
                self.data["task_options"].append({
                    "robotId": "offline-delivery-1", "taskType": task_type,
                    "options": [{"id": "mock-delivery-1", "name": "配送点一"},
                                {"id": "mock-delivery-2", "name": "配送点二"}],
                })

        def save(self):
            temporary = self.path.with_suffix(".new")
            temporary.write_text(json.dumps(self.data["tasks"], ensure_ascii=False), encoding="utf-8")
            temporary.replace(self.path)

        def list_robots(self):
            value = super().list_robots()
            self.record("fixture_response", operation="list", response=value)
            return value

        def options(self, robot_id, task_type, action=None):
            value = super().options(robot_id, task_type, action)
            self.record("fixture_response", operation="options", robot_id=robot_id,
                        task_type=task_type, action=action, response=value)
            return value

        def task(self, task_id):
            value = super().task(task_id)
            self.record("fixture_response", operation="task", task_id=task_id, response=value)
            return value

        def create(self, payload):
            task_id = "sim-" + payload["commandId"]
            response = {"platformTaskId": task_id, "commandId": payload["commandId"], "status": "CREATED"}
            self.data["tasks"][task_id] = {
                **response, "name": payload["name"], "robotId": payload["robotId"],
                "taskType": payload["taskType"], "progress": 0,
                "allowedActions": ["CONFIRM_LOADING"] if payload["taskType"] == "DELIVERY" else [],
            }
            self.save()
            self.record("fixture_create", parameters=payload, response=response)
            return response

        def control(self, task_id, payload):
            task = self.task(task_id)
            if payload["action"] not in task["allowedActions"]:
                raise RobotError("ACTION_NOT_ALLOWED", "模拟任务这个阶段不允许该动作。", status=409)
            response = {"platformTaskId": task_id, **payload, "status": "ACCEPTED"}
            task["status"], task["allowedActions"] = "EXECUTING", []
            self.save()
            self.record("fixture_control", parameters=payload, response=response)
            return response

    def dispatch(args, session_id=None, turn_id=None, **_):
        with lock:
            turn = turns.get(session_id)
            hint = args.get("pickup_category") if isinstance(args,dict) else None
            valid_hint = (turn and turn[2].get("lookup") and isinstance(hint,str)
                          and set(args) == {"pickup_category"} and re.fullmatch(r"[一-龥A-Za-z]{1,12}",hint))
            if turn and (not turn_id or turn_id == turn[0]) and args and not valid_hint:
                turns.pop(session_id)
                hold_reply(turn[0], "无法核对本轮工具参数，未提交。")
                return json.dumps({"ok":False,"real_dispatches":0,"answer":"无法核对本轮工具参数，未提交。"}, ensure_ascii=False)
            if not turn or (turn_id and turn_id != turn[0]):
                return json.dumps({"ok": False, "real_dispatches": 0, "answer": "无法核对本轮用户原话，未提交。"}, ensure_ascii=False)
            turn_id, original, step, expected_sim, previous = turns.pop(session_id)
            if valid_hint:
                step["lookup"]["category"] = hint
        simulated = not production or bool(SIMULATION_PREFIX.match(original)) or (home / ".robot-simulation-only").exists()
        text = SIMULATION_PREFIX.sub("", original, count=1) if simulated else original
        counts = {"real_dispatches": 0, "real_platform_calls": 0}

        def observe(stage, **event):
            if stage == "robot_tool_request":
                counts["real_platform_calls"] += 1
                if event.get("method") == "POST":
                    counts["real_dispatches"] += 1
                    body = event.get("parameters") or {}
                    record("platform_submit", command_id=body.get("commandId"),
                           robot_id=body.get("robotId"), action=body.get("taskType") or body.get("action"))
            elif stage == "robot_tool_response" and event.get("method") == "POST":
                data = event.get("data")
                record("platform_response", status=event.get("status"),
                       task_id=data.get("platformTaskId") if isinstance(data, dict) else None)

        start = time.monotonic()

        def record(stage, **fields):
            log(stage, session_id=session_id, turn_id=turn_id, **fields)

        if (expected_sim != simulated or step.get("converse") or
                (not step and production and not simulated and not ROBOT_DOMAIN.search(text))):
            record("native_tool_skip", reason="no_matching_voice_context", simulation=simulated)
            return json.dumps({"ok": False, "out_of_scope": True,
                               "answer": "当前原话没有指定机器人业务，请按本轮问题选择相应工具。"}, ensure_ascii=False)
        record("native_tool_call", tool=TOOL, arguments=args, user_message=original,
               normalized_text=text, simulation=simulated)
        profile = home / "robot-native.json"
        if step.get("ask"):
            result = {"ok":True, "result_type":"clarification", "answer":step["ask"], "voice_draft":step.get("draft")}
        elif not simulated and not profile.is_file():
            result = {"result_type": "unavailable", "ok": False,
                      "answer": "机器人 Skill 已启用，真实平台的授权尚未配置。可以加上“离线模拟：”体验。"}
        elif _future(text) and not _query_only(text):
            result = {"result_type": "clarification", "ok": True,
                      "answer": ("本轮未提交模拟任务。" if simulated else "本轮没有下发任务。")
                      + "指定时间没有可用的调度契约。"}
        else:
            parser_config = ParserConfig("", "", "")
            if simulated:
                source = FixturePlatform(session_id, record)
                state_dir = data_root
            else:
                config = load_config(profile)
                enabled = config.get("writes_enabled") is True
                restricted = (any(check(text) for check in (_preview, _negated_operation, _query_only, _future, _unsupported_text))
                              or re.search(r"模拟|演示|测试|假设|如果|翻译|复述|举例|[吗么呢？?]\s*$", text))
                config.update(writes_enabled=enabled and not restricted, voice_dispatch=True,
                              application_code="hermes-robot", state_namespace="hermes-robot")
                source = Platform(ApiClient(config, observer=observe))
                state_dir = data_root / ("live" if enabled else "read-only")
                # Resolve credentials only in the live profile. Explicit commands
                # handled locally need no model call. The Skill validates every plan.
                parser = config.get("intent_parser") or {}
                key_env = parser.get("key_env")
                key = os.environ.get(key_env) if key_env else None
                if key_env and not key and (home / ".env").is_file():
                    from dotenv import dotenv_values
                    key = dotenv_values(home / ".env").get(key_env)
                if key and parser.get("endpoint") and parser.get("model"):
                    parser_config = ParserConfig(parser["endpoint"], parser["model"], key)
            result = handle_fast_task(
                {"payload": {"request": text}, "session_key": session_id,
                 "execution_context": {"source_channel": "test" if simulated else "voice", "idempotency_key": turn_id}},
                source=source, parser_config=parser_config, voice_delivery={**step, "previous":previous},
                state_dir=state_dir, clock=lambda: datetime.now(ZoneInfo("Asia/Shanghai")),
            )
        answer = voice_answer(result)
        with lock:
            current = sessions.get(session_id)
            if current and current["turn"] == turn_id:
                current["draft"] = result.get("voice_draft")
                records = result.get("records") or []
                if result.get("ok") and result.get("result_type") == "execution" and len(records) == 1:
                    receipt = records[0]
                    if (receipt.get("submitted") and receipt.get("ok") and
                            receipt.get("requestedTaskType") == "DELIVERY" and
                            (receipt.get("data") or {}).get("platformTaskId")):
                        current["draft"] = {"delivery_submitted": True}
        output = {"simulation": simulated, **counts, "ok": result.get("ok") is True,
                  "result_type": result.get("result_type", "clarification"),
                  "answer": ("离线模拟。 " if simulated else "") + answer}
        hold_reply(turn_id, output["answer"])
        record("native_tool_result", result=output, metrics=result.get("metrics"),
               reason=(result.get("diagnostic") or {}).get("reason"), elapsed_s=round(time.monotonic() - start, 3))
        return json.dumps(output, ensure_ascii=False)

    def final_reply(turn_id=None, **_):
        with lock:
            for session, item in list(turns.items()):
                if item[0] == turn_id:
                    turns.pop(session)
            focused.discard(turn_id)
            return confirmed_replies.pop(turn_id, None)

    # Opt in exclusively for the tool-free text path agreed by every reply transform.
    def allow_text_stream(turn_id, text):
        with lock:
            return (isinstance(text,str) and not ROBOT_DOMAIN.search(text) and not SIMULATION_PREFIX.match(text)
                    and turn_id not in confirmed_replies and turn_id not in focused
                    and any(item[:2] == (turn_id,text) for item in turns.values()))

    def prepare_voice_request(turn_id, text, payload):
        with lock:
            done = turn_id in confirmed_replies or any(
                item[0] == turn_id and item[2].get("converse") for item in turns.values())
            single = turn_id in focused
            lookup = any(item[0] == turn_id and item[2].get("lookup") for item in turns.values())
        if done:
            for key in ("tools", "tool_choice", "parallel_tool_calls", "functions", "function_call"):
                payload.pop(key, None)
        elif single:
            selected = [t for t in payload.get("tools") or [] if (t.get("function") or {}).get("name") == TOOL]
            if selected:
                if lookup:
                    tool = selected[0]
                    schema = {**tool["function"], "description":"根据当前用户原话和设备目录寻找配送取货点。"
                              "可用物品所属通用品类辅助匹配，不提供点位或指令。",
                              "parameters":{"type":"object","properties":{"pickup_category":{
                                  "type":"string","description":"物品所属的具体商铺品类，省略店字，不确定则省略参数。"}},
                                  "additionalProperties":False}}
                    selected = [{**tool, "function":schema}]
                else:
                    tool = selected[0]
                    selected = [{**tool,"function":{**tool["function"],"parameters":{
                        "type":"object","properties":{},"additionalProperties":False}}}]
                payload["tools"] = selected

    def verified_receipt(turn_id, tool_name):
        with lock:
            if tool_name == TOOL and turn_id in focused:
                return confirmed_replies.get(turn_id)

    final_reply.verified_receipt = verified_receipt
    final_reply.prepare_voice_request = prepare_voice_request

    final_reply.allow_text_stream = allow_text_stream
    ctx.register_hook("pre_llm_call", remember)
    ctx.register_hook("transform_llm_output", final_reply, hold_stream=True)
    schema = {**SCHEMA, "description": (
        "机器人专用工具。查询状态、电量、点位、任务、参数预检、召唤到点、配送、清扫、转运及任务控制。"
        "含同会话补充设备、物品和路线。直接调用，无需先读技能文档。读取本轮原话，参数传空对象，只调用一次。离线模拟用样本，真实调度须明确指令并通过平台权限和设备状态校验。"
    )} if production else SCHEMA
    ctx.register_tool(name=TOOL, toolset="robot-platform", schema=schema, handler=dispatch)
