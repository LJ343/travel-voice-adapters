"""Android airport service on the existing task client and durable Worker journal."""

import re
import time

from api_client import RobotError
from execution_store import baggage_approach_superseded

HANDOFF_REPLY = "配送由机器人平台处理装货、取货与等待。本次没有追加交接指令。"
_TASK_END = {"COMPLETED", "FAILED", "REJECTED", "DISPATCH_FAILED", "CANCELLED", "TIMEOUT"}
_JOURNEY_SECONDS = 20 * 60
BAGGAGE_ABANDONED = "已结束本次托运行李流程。"
DEFAULT_PICKUP = "美食店"
DEFAULT_DESTINATION = "1号登机口"
DELIVERY_UNAVAILABLE = "所有配送机器人都在工作中，目前暂时无法安排配送，请您稍后再试。"

# Each delivery robot keeps its own pickup point; a single shared shop made all
# three robots queue at the same counter.
_ROBOT_PICKUP = {1: "美食店", 2: "问询台", 3: "咖啡店"}
_NUMBER_WORD = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5}


def bound_pickup(robot_name):
    """Pickup point bound to this delivery robot by its number, or ''."""
    match = re.search(r"([0-9]+|[一二两三四五])", robot_name or "")
    if not match:
        return ""
    token = match.group(1)
    index = int(token) if token.isdigit() else _NUMBER_WORD.get(token, 0)
    return _ROBOT_PICKUP.get(index, "")


def _delivery_devices(platform):
    return sorted(
        (robot for robot in platform.list_robots()
         if robot.get("type") == "DELIVERY" and "DELIVERY" in (robot.get("supportedTaskTypes") or ())),
        key=lambda robot: (robot.get("name") or "", robot["id"]),
    )


def _available(robot):
    return (robot.get("onlineStatus") == "ONLINE"
            and robot.get("managementStatus") not in (None, "DISABLED")
            and robot.get("workStatus") in ("IDLE", "CHARGING") and not robot.get("currentTaskId"))


def delivery_offer(platform, cargo="", *, again=False):
    # Only the question is spoken: the pickup and destination both have fixed
    # defaults, so listing points would just add noise.
    return "您还需要配送服务吗？" if again else "您需要配送服务吗？"


def service_plan(request, platform, context, stamp, *, folder=None):
    from robot_fastpath import Clarify, resolve_option, resolve_robot

    action = request["action"]
    state = context.get("airport_baggage") or {}
    if action.startswith("baggage_") and state:
        expired = (request.get("conversation_scoped") is not True
                   and stamp - state.get("started", 0) > _JOURNEY_SECONDS)
        superseded = state["leg"] == "baggage_start" and folder is not None and baggage_approach_superseded(
            folder, platform.client, state["robot_id"], state["task_id"],
        )
        if expired or superseded:
            context.pop("airport_baggage", None)
            state = {}
    if action == "robot_call":
        # Same deterministic path for every robot type the catalog exposes.
        kind, target = request.get("robot") or "", request.get("target") or ""
        if not kind or not target:
            return "请说明要调度哪台机器人和目标点位。", None
        robot = resolve_robot(platform, kind + "机器人")
        if not _available(robot):
            name = robot.get("name") or kind + "机器人"
            return f"{name}当前有任务或状态不可用，请稍后再试。", None
        return None, {"kind": "create", "action": "call", "robot": robot["id"],
                      "target": target, "destination_name": target}
    if action in ("baggage_return", "baggage_call"):
        # Deterministic CALL; no model decides whether the robot is dispatched.
        target = "待命点" if action == "baggage_return" else (request.get("target") or "")
        if not target:
            return "请说明要前往的点位。", None
        if target.startswith("托运"):
            # Reuse the loading rule: a bare go-to command never skips handoff.
            if state.get("leg") == "baggage_start":
                return "请先确认行李已放好。放稳后请说，行李已放好。", None
            if state.get("leg") == "baggage_loaded":
                observed = platform.task(state["task_id"])
                if observed.get("robotId") != state["robot_id"] or observed.get("taskType") != "CALL":
                    return "暂时无法核对上一次托运任务，本次未下发。", None
                status = observed.get("status")
                if status not in _TASK_END:
                    return "上一次托运任务尚未确认结束，本次未新建任务。", None
                context.pop("airport_baggage")
                state = {}
        robot = resolve_robot(platform, "行李机器人")
        if robot.get("type") != "BAGGAGE_TRANSPORT":
            return "未找到现场行李机器人，请稍后再试。", None
        catalog = platform.options(robot["id"], "CALL")
        point_id, target = resolve_option(catalog, target, robot["name"])
        welcome_id, _ = resolve_option(catalog, "迎宾点", robot["name"])
        if state.get("leg") == "baggage_start" and state.get("robot_id") == robot["id"] and point_id == welcome_id:
            status = platform.task(state["task_id"]).get("status")
            if status == "COMPLETED":
                return "行李机器人已到迎宾点。放稳行李后，请说行李已放好。", None
            if status not in _TASK_END:
                return "行李机器人正在前往迎宾点，无需再次呼叫。", None
        if not _available(robot):
            return "行李机器人当前有任务或状态不可用，请稍后再试。", None
        return None, {"kind": "create", "action": "call", "robot": robot["id"],
                      "target": point_id, "destination_name": target, "airport_baggage_navigation": point_id != welcome_id}
    if action == "delivery_handoff":
        return HANDOFF_REPLY, None
    if action == "delivery_offer":
        return delivery_offer(platform, request.get("cargo", "")), None
    if action == "delivery_order":
        devices = _delivery_devices(platform)
        if not devices:
            return DELIVERY_UNAVAILABLE, None
        snapshots = [platform.robot(robot["id"]) for robot in devices]
        available = sorted(
            (r for r in snapshots if _available(r) and "DELIVERY" in (r.get("supportedTaskTypes") or ())),
            key=lambda r: r.get("workStatus") != "IDLE",
        )
        if not available:
            return DELIVERY_UNAVAILABLE, None
        spoken = request.get("pickup") or ""
        destination = (request.get("destination") or "").strip() or DEFAULT_DESTINATION
        # A named shop prefers the robot bound to it, so another robot cannot
        # grab the order and load from a different counter.
        if spoken:
            owned = [r for r in available if bound_pickup(r.get("name") or "") == spoken]
            if owned:
                available = owned + [r for r in available if r not in owned]
        fallbacks = [DEFAULT_PICKUP, "问询台", "咖啡店", "便利店"]
        for robot in available:
            catalog = platform.options(robot["id"], "DELIVERY")
            bound = bound_pickup(robot.get("name") or "")
            pickups = []
            for name in ([bound] if bound else []) + ([spoken] if spoken else []) + fallbacks:
                if name and name not in pickups:
                    pickups.append(name)
            for pickup in pickups:
                try:
                    first, _ = resolve_option(catalog, pickup, robot["name"], spoken_meal_pickup=True)
                    last, _ = resolve_option(catalog, destination, robot["name"])
                except Clarify:
                    continue
                if first != last:
                    return None, {
                        "kind": "create", "action": "delivery", "robot": robot["id"], "delivery_mode": "REMOTE",
                        "pickup": first, "destination": last,
                    }
        return "空闲机器人无法匹配这两个不同的点位。" + delivery_offer(platform), None

    if action == "baggage_loaded_short":
        # A bare yes only loads when this session is actually waiting for it.
        if not state or state.get("leg") != "baggage_start":
            return "当前没有等待装载的行李任务。需要托运请说，需要托运。", None
        action = "baggage_loaded"
    if action not in ("baggage_start", "baggage_loaded", "baggage_status"):
        return "暂不支持这项机场服务。", None
    if not state and action != "baggage_start":
        return "当前没有等待装载的行李任务。需要的话，请说需要托运。", None
    if state:
        observed = platform.task(state["task_id"])
        if observed.get("robotId") != state["robot_id"] or observed.get("taskType") != "CALL":
            return "暂时无法核对这笔行李任务，请稍后再试。", None
        status = observed.get("status")
        if state["leg"] == "baggage_loaded" and status == "COMPLETED":
            if action != "baggage_start":
                return "行李机器人已到托运点。" + delivery_offer(platform), None
        elif status not in _TASK_END - {"COMPLETED"}:
            if state["leg"] == "baggage_loaded":
                return "行李机器人正在前往托运点。您也可以说，我要配送。", None
            if status != "COMPLETED":
                return "行李机器人正在前往迎宾点。到达后请放好行李，再说行李已放好。", None
            if action != "baggage_loaded":
                return "行李机器人已到迎宾点。放稳行李后，请说行李已放好。", None
            robot = platform.robot(state["robot_id"])
            if not _available(robot):
                return "行李机器人当前有任务或状态不可用，请稍后再说行李已放好。", None
            return None, {"kind": "create", "action": "call", "robot": state["robot_id"],
                          "target": "托运点", "airport_leg": action}
        if status != "COMPLETED" and action != "baggage_start":
            return "这笔行李机器人任务未完成，请联系现场工作人员。", None

    robot = resolve_robot(platform, "行李机器人")
    if robot.get("type") != "BAGGAGE_TRANSPORT":
        return "未找到现场行李机器人，请稍后再试。", None
    if not _available(robot):
        return "行李机器人当前有任务或状态不可用，请稍后再试。", None
    return None, {"kind": "create", "action": "call", "robot": robot["id"],
                  "target": "迎宾点", "airport_leg": "baggage_start"}


def observe_baggage_result(platform, context, robot, task_id, leg, observed, stamp):
    previous = context.get("airport_baggage") or {}
    context["airport_baggage"] = {
        "task_id": task_id, "robot_id": robot["id"], "leg": leg,
        "started": previous.get("started", stamp) if leg == "baggage_loaded" else stamp,
    }
    if leg == "baggage_start":
        if observed and observed.get("status") in _TASK_END - {"COMPLETED"}:
            return None
        location = "行李机器人已到迎宾点。" if (
            observed and observed.get("status") == "COMPLETED" and observed.get("robotId") == robot["id"]
            and observed.get("taskType") == "CALL"
        ) else "已呼叫行李机器人前往迎宾点。"
        return location + "机器人到达并放稳行李后，请说，行李已放好。您也可以继续问其他问题。"
    # Never block the answer on the robot driving to the counter: the caller
    # waits for this turn to finish. Report what the last read already shows and
    # let a later 行李到了吗 turn confirm the arrival.
    if (observed and observed.get("status") == "COMPLETED" and observed.get("robotId") == robot["id"]
            and observed.get("taskType") == "CALL"):
        try:
            return "行李机器人已到托运点。" + delivery_offer(platform)
        except RobotError:
            return "行李机器人已到托运点。您需要配送服务吗？可以说，我要配送。"
    if observed and observed.get("status") not in _TASK_END:
        try:
            return "行李机器人正在前往托运点。" + delivery_offer(platform, again=True)
        except RobotError:
            return "行李机器人正在前往托运点。您还需要配送服务吗？可以说，我要配送。"
    return None
