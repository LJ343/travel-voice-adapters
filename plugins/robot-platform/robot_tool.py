"""Native Hermes tool backed exclusively by local robot fixtures."""

from collections import OrderedDict
from datetime import datetime
import json
import importlib
import os
from pathlib import Path
import re
import sys
import time
from zoneinfo import ZoneInfo


TOOL = "robot_platform_dispatch"
SIMULATION_PREFIX = re.compile(r"^\s*(?:离线模拟|模拟测试)[：:]\s*")
ROBOT_DOMAIN = re.compile(r"机器人|配送点|开[舱仓]|关[舱仓]|确认上货|确认取货|货已.*放好|配送任务|AGV", re.I)
SCHEMA = {
    "name": TOOL,
    "description": "运行 robot-platform Skill。用当前用户原话和本会话状态查询、预检或模拟调度机器人。仅有离线模拟数据。",
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}


class FixtureClient:
    base_url = "https://offline.invalid"
    config = {"application_code": "hermes-robot-simulation", "state_namespace": "dialog-fixtures"}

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
        from robot_intent import ParserConfig, _future, _query_only
        from task_service import SnapshotPlatform
    finally:
        sys.path.remove(scripts)

    data_root = home / ("robot-native" if production else "robot-simulation")
    data_root.mkdir(mode=0o700, exist_ok=True)
    turns = OrderedDict()
    confirmed_replies = OrderedDict()

    def log(stage, **fields):
        path = data_root / "tool-trace.jsonl"
        if path.is_file() and path.stat().st_size > 2 * 1024 * 1024:
            path.replace(data_root / "tool-trace.previous.jsonl")
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"time_utc": time.time(), "stage": stage, **fields}, ensure_ascii=False) + "\n")

    def remember(session_id=None, turn_id=None, user_message=None, **_):
        if session_id and turn_id and isinstance(user_message, str):
            turns[session_id] = (turn_id, user_message)
            turns.move_to_end(session_id)
            if len(turns) > 50:
                turns.popitem(last=False)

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

    class ReadOnlyClient(ApiClient):
        def assert_write_allowed(self):
            raise RobotError("WRITES_DISABLED", "当前只开放机器人查询和预检，没有发送真实调度命令。")

    def dispatch(args, session_id=None, **_):
        turn = turns.get(session_id)
        if not turn or args:
            return json.dumps({"simulation": True, "ok": False, "answer": "无法核对本轮用户原话，模拟未提交。"}, ensure_ascii=False)
        turn_id, original = turn
        simulated = not production or bool(SIMULATION_PREFIX.match(original))
        text = SIMULATION_PREFIX.sub("", original, count=1) if production and simulated else original
        start = time.monotonic()

        def record(stage, **fields):
            log(stage, session_id=session_id, turn_id=turn_id, **fields)

        if production and not simulated and not ROBOT_DOMAIN.search(text):
            return json.dumps({"ok": False, "out_of_scope": True,
                               "answer": "当前原话没有指定机器人业务，请按本轮问题选择相应工具。"}, ensure_ascii=False)
        record("native_tool_call", tool=TOOL, arguments=args, user_message=original,
               normalized_text=text, simulation=simulated)
        profile = home / "robot-native.json"
        if not simulated and not profile.is_file():
            result = {"result_type": "unavailable", "ok": False,
                      "answer": "机器人 Skill 已启用，真实平台的只读授权尚未配置。可以加上“离线模拟：”体验。"}
        elif _future(text) and not _query_only(text):
            result = {"result_type": "clarification", "ok": True,
                      "answer": ("本轮未提交模拟任务。" if simulated else "本轮没有下发任务。")
                      + "指定时间没有可用的调度契约。"}
        else:
            source = (FixturePlatform(session_id, record) if simulated else
                      Platform(ReadOnlyClient({**load_config(profile), "writes_enabled": False,
                                               "application_code": "hermes-robot-readonly",
                                               "state_namespace": "hermes-robot-readonly"})))
            state_dir = data_root if simulated else data_root / "read-only"
            result = handle_fast_task(
                {"payload": {"request": text}, "session_key": session_id,
                 "execution_context": {"source_channel": "test", "idempotency_key": turn_id}},
                source=source, parser_config=ParserConfig("", "", ""),
                state_dir=state_dir, clock=lambda: datetime.now(ZoneInfo("Asia/Shanghai")),
            )
        answer = result.get("answer") or "本轮未下发。请明确要操作的设备和点位。"
        output = {"simulation": simulated, "real_dispatches": 0, "ok": result.get("ok") is True,
                  "result_type": result.get("result_type", "clarification"),
                  "answer": ("离线模拟。 " if simulated else "") + answer}
        if simulated:
            output["real_platform_calls"] = 0
        confirmed_replies[turn_id] = output["answer"]
        confirmed_replies.move_to_end(turn_id)
        if len(confirmed_replies) > 50:
            confirmed_replies.popitem(last=False)
        record("native_tool_result", result=output, elapsed_s=round(time.monotonic() - start, 3))
        return json.dumps(output, ensure_ascii=False)

    def final_reply(turn_id=None, **_):
        return confirmed_replies.pop(turn_id, None)

    # Opt in exclusively for the tool-free text path agreed by every reply transform.
    def allow_text_stream(turn_id, text):
        return (isinstance(text,str) and not ROBOT_DOMAIN.search(text) and not SIMULATION_PREFIX.match(text)
                and turn_id not in confirmed_replies and (turn_id,text) in tuple(turns.values()))

    final_reply.allow_text_stream = allow_text_stream
    ctx.register_hook("pre_llm_call", remember)
    ctx.register_hook("transform_llm_output", final_reply, hold_stream=True)
    schema = {**SCHEMA, "description": (
        "仅处理机器人：查询状态、电量、点位、任务、预检及配送交接。"
        "读取本轮原话。以“离线模拟：”开头时使用离线样本。本版本不发送真实调度命令。"
    )} if production else SCHEMA
    ctx.register_tool(name=TOOL, toolset="robot-platform", schema=schema, handler=dispatch)
