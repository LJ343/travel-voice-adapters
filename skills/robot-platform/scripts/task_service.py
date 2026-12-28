"""Shared parameter and current capability validation for previews and execution."""
import hashlib
import json
import os
import uuid
from pathlib import Path
from api_client import RobotError, segment
from schema_registry import Registry, normal, text, values_at

HANDOFF_ACTIONS = ('OPEN_LOADING', 'CONFIRM_LOADING', 'OPEN_UNLOADING', 'CONFIRM_UNLOADING')
ACTIONS = ('PAUSE', 'RESUME', 'CANCEL', 'RETRY') + HANDOFF_ACTIONS
DEFAULT_STATE = Path(os.getenv('ROBOT_PLATFORM_STATE_DIR', str(Path.home() / 'hermes-8003/state/robot')))
NAMESPACE = uuid.UUID('5e370ea3-c55c-4671-8574-a94c09f1a8d1')

def validate_parameters(task_type, params, registry=None, robot_type=None):
    return (registry or Registry()).select(task_type, params, robot_type=robot_type)

def validate_catalog(robot, options, task_type, params, registry=None, site=None):
    task_type, action, entry = validate_parameters(task_type, params, registry, robot_type=robot.get('type'))
    supported = robot.get('supportedTaskTypes')
    if not isinstance(supported, list) or task_type not in supported:
        raise RobotError('CAPABILITY_NOT_SUPPORTED', '机器人当前 supportedTaskTypes 不包含该任务类型。')
    if robot.get('managementStatus') == 'DISABLED' or robot.get('onlineStatus') != 'ONLINE' or robot.get('workStatus') == 'MANUAL':
        raise RobotError('ROBOT_UNAVAILABLE', '机器人停用、离线/信息不新鲜或为手动模式，不能通过创建预检。')
    if (not isinstance(options, dict) or options.get('robotId') != robot.get('id')
            or normal(options.get('taskType')) != task_type or not isinstance(options.get('options'), list)):
        raise RobotError('INVALID_RESPONSE', '任务目录的设备、类型或 options 不匹配。')
    ids = {item['id'] for item in options['options'] if isinstance(item, dict) and isinstance(item.get('id'), str)}
    operations = {normal(item['id']) for item in options.get('operations', [])
                  if isinstance(item, dict) and isinstance(item.get('id'), str)}
    for field in entry.get('optionFields', []):
        for value in values_at(params, field):
            if value not in ids:
                raise RobotError('OPTION_NOT_FOUND', field + ' 不在本设备/类型/动作的当前目录中。', field=field)
    for field in entry.get('operationFields', []):
        for value in values_at(params, field):
            if normal(value) not in operations:
                raise RobotError('OPTION_NOT_FOUND', field + ' 不在本次目录的动作集合中。', field=field)
    for field in entry.get('onsiteFields', []):
        for value in values_at(params, field):
            if not isinstance(site, dict) or not isinstance(site.get('source'), str) or not site['source'].strip():
                raise RobotError('SITE_CONFIGURATION_REQUIRED', '该 ID 不由 HTTP 目录返回，必须提供有来源的现场许可表。', field=field)
            allowed = site.get('robots', {}).get(robot['id'], {}).get(task_type, {}).get(action, {}).get(field, [])
            if not isinstance(allowed, list) or value not in allowed:
                raise RobotError('SITE_CONFIGURATION_REQUIRED', field + ' 未列入本机器人、本动作的现场许可表。', field=field)
    warnings = ['目录校验不能证明道路、负载、工装、取卸站用途或人工确认条件已满足。']
    charging_courier = (robot.get('type') == 'DELIVERY' and robot.get('workStatus') == 'CHARGING'
                        and not robot.get('currentTaskId') and task_type in ('DELIVERY', 'CALL'))
    if robot.get('workStatus') != 'IDLE' and not charging_courier:
        warnings.append('设备在线且非手动，但当前非 IDLE；真实请求可能排队或后续失败。')
    if task_type == 'AGV_ORDER' or (task_type == 'AGV_JOB' and robot.get('type') == 'COMPOSITE'):
        warnings.append('loadIndex 表示每组动作的抓取框数量（1 至 100）；name 仅展示。预检不证明指定数量的现场物理动作可执行。')
    if task_type == 'AGV_JOB' and robot.get('type') == 'COMPOSITE':
        warnings.append('actions 按数组顺序执行，重复站点不合并；接口不提供每个抓取动作独立的完成状态。')
    if task_type == 'DELIVERY' and robot.get('type') == 'DELIVERY':
        warnings.append('配送交接依据任务最新 allowedActions；到达点位或任务 COMPLETED 不证明物品已交接或舱门已物理到位。')
    if task_type in ('DOOR_OPEN', 'DOOR_CLOSE'):
        warnings.append('独立舱门任务不代替上货或取货确认；完成仅表示舱门控制指令已被设备接受。')
    return warnings

class SnapshotPlatform:
    """Offline data source; cannot open network or mutate state."""
    def __init__(self, data):
        if not isinstance(data, dict) or data.get('offline') is not True:
            raise RobotError('SNAPSHOT_INVALID', '离线快照必须明确标记 offline: true。')
        if (not isinstance(data.get('robots', []), list) or not isinstance(data.get('task_options', []), list)
                or not isinstance(data.get('tasks', {}), dict) or not isinstance(data.get('commands', {}), dict)):
            raise RobotError('SNAPSHOT_INVALID', '离线快照的数组或对象字段格式无效。')
        self.data = data

    def list_robots(self): return self.data.get('robots', [])
    def robot(self, robot_id):
        for item in self.list_robots():
            if isinstance(item, dict) and item.get('id') == robot_id: return item
        raise RobotError('SNAPSHOT_MISSING', '离线快照缺少机器人数据。')
    def options(self, robot_id, task_type, action=None):
        wanted_action = normal(action) if action is not None else 'EXECUTE_PROGRAM'
        for item in self.data.get('task_options', []):
            if not isinstance(item, dict): continue
            actual_action = normal(item.get('action', 'EXECUTE_PROGRAM'))
            if (item.get('robotId') == robot_id and item.get('taskType') == task_type
                    and (task_type != 'CLEANING' or actual_action == wanted_action)
                    and isinstance(item.get('options'), list)): return item
        raise RobotError('SNAPSHOT_MISSING', '离线快照缺少本设备/类型/动作对应的任务目录。')
    def task(self, task_id):
        data = self.data.get('tasks', {}).get(task_id)
        if not isinstance(data, dict) or data.get('platformTaskId') != task_id:
            raise RobotError('SNAPSHOT_MISSING', '离线快照缺少对应任务详情。')
        return data
    def command(self, task_id, command_id):
        data = self.data.get('commands', {}).get(task_id, {}).get(command_id)
        if not isinstance(data, dict) or data.get('platformTaskId') != task_id or data.get('commandId') != command_id:
            raise RobotError('SNAPSHOT_MISSING', '离线快照缺少对应控制命令。')
        return data

def create_request_body(robot_id, task_type, name, params, priority=50, registry=None):
    text(robot_id, 'robotId', 128)
    text(task_type, 'taskType', 64)
    text(name, 'name', 200)
    if priority is None: priority = 50
    if type(priority) is not int or not 0 <= priority <= 100:
        raise RobotError('PARAMETERS_INVALID', 'priority 必须是 0 至 100 的 JSON 整数；省略或 null 为 50。')
    registry = registry or Registry()
    task_type = registry.validate_unbound(task_type, params)
    if task_type == 'DELIVERY' and 'destinationPointId' in params:
        # The platform's dispatch form serializes blank contacts as strings.
        params = dict(params)
        params.setdefault('unloadingCode', '')
        if params.get('deliveryMode', 'REMOTE') == 'REMOTE':
            params.setdefault('loadingCode', '')
    return {'name': name, 'robotId': robot_id, 'taskType': task_type, 'priority': priority, 'parameters': params}

def check_independent_open(platform, robot, prior_task_id=None):
    if robot.get('workStatus') not in ('IDLE', 'CHARGING'):
        raise RobotError('DOOR_STATIONARY_UNCONFIRMED',
                         '移动中不能独立开舱。当前工作状态无法确认已停稳，本轮未下发开舱。')
    for task_id in dict.fromkeys((robot.get('currentTaskId'), prior_task_id)):
        if not task_id:
            continue
        task = platform.task(task_id)
        if task.get('robotId') != robot['id'] or task.get('platformTaskId') != task_id:
            raise RobotError('INVALID_RESPONSE', '当前任务与设备信息未能核实，本轮未下发开舱。')
        if task.get('status') in ('COMPLETED', 'CANCELLED', 'REJECTED', 'FAILED', 'DISPATCH_FAILED', 'TIMEOUT'):
            continue
        if task.get('taskType') in ('DOOR_OPEN', 'DOOR_CLOSE'):
            continue
        allowed = task.get('allowedActions')
        if task.get('taskType') == 'DELIVERY' and isinstance(allowed, list) and any(a in allowed for a in HANDOFF_ACTIONS):
            continue
        if task.get('taskType') == 'CALL':
            raise RobotError('DOOR_STATIONARY_UNCONFIRMED',
                             '召唤任务尚未结束，移动中不能开舱。本轮未下发；请在设备停稳后再打开舱门。')
        raise RobotError('DOOR_STATIONARY_UNCONFIRMED',
                         '当前任务仍在进行，尚无法确认机器人已停稳，本轮未下发开舱。')


def create_payload(platform, robot_id, task_type, name, params, priority=50, registry=None, site=None, *, prior_task_id=None):
    registry = registry or Registry()
    body = create_request_body(robot_id, task_type, name, params, priority, registry)
    params = body['parameters']
    if body['taskType'] == 'DOOR_OPEN' and hasattr(platform, 'invalidate_status'):
        platform.invalidate_status()
    robot = platform.robot(robot_id)
    task_type, action, _ = registry.select(body['taskType'], params, robot_type=robot.get('type'))
    options = platform.options(robot_id, task_type, action=action if task_type == 'CLEANING' else None)
    warnings = validate_catalog(robot, options, task_type, params, registry, site)
    if task_type == 'DOOR_OPEN':
        check_independent_open(platform, robot, prior_task_id)
    return body, warnings

def control_payload(platform, task_id, action, reason=None):
    segment(task_id)
    if action not in ACTIONS: raise RobotError('PARAMETERS_INVALID', '控制 action 必须严格使用已登记的大写控制动作。', allowed=list(ACTIONS))
    if reason is not None and not isinstance(reason, str): raise RobotError('PARAMETERS_INVALID', 'reason 应为字符串或 null。')
    task = platform.task(task_id)
    allowed = task.get('allowedActions')
    if not isinstance(allowed, list): raise RobotError('INVALID_RESPONSE', '任务缺少 allowedActions，不能猜测控制能力。')
    if action not in allowed:
        raise RobotError('ACTION_NOT_ALLOWED', '当前凭证和任务状态的 allowedActions 不包含该控制动作。',
                         allowedActions=allowed, observedTaskStatus=task.get('status'))
    if action in HANDOFF_ACTIONS:
        robot = platform.robot(task.get('robotId'))
        if robot.get('type') != 'DELIVERY' or task.get('taskType') != 'DELIVERY':
            raise RobotError('CAPABILITY_NOT_SUPPORTED', '交接动作仅用于配送机器人的配送任务。')
        supported = robot.get('supportedTaskTypes')
        if not isinstance(supported, list):
            raise RobotError('INVALID_RESPONSE', '机器人缺少有效 supportedTaskTypes，不能确认交接能力。')
        if (robot.get('managementStatus') == 'DISABLED' or robot.get('onlineStatus') != 'ONLINE'
                or robot.get('workStatus') == 'MANUAL'
                or 'DELIVERY' not in supported):
            raise RobotError('ROBOT_UNAVAILABLE', '交接要求配送设备启用、在线、非手动且仍支持配送。')
    body = {'action': action}
    if reason is not None: body['reason'] = reason
    warnings = ['allowedActions 是查询时的快照，后续状态变化仍可能使真实提交被拒绝。']
    if action == 'RETRY': warnings.append('RETRY 是业务重做，可能按原完整参数再次执行并重复已完成动作，不是网络重放或默认从失败步骤继续；须先核实重做范围及现场。')
    if action in HANDOFF_ACTIONS:
        warnings.append('交接控制使用原任务和当前接入凭证；只有现场实际装卸完成后才能提交对应完成确认。')
    return body, task, warnings

def preview_command_id(operation_id, path, body):
    text(operation_id, 'operation-id', 256)
    canonical = json.dumps({'path': path, 'body': body}, ensure_ascii=False, sort_keys=True, allow_nan=False)
    fingerprint = hashlib.sha256(canonical.encode('utf-8')).hexdigest()
    return str(uuid.uuid5(NAMESPACE, operation_id + ':' + fingerprint))

def task_outcome(task):
    status = task.get('status')
    allowed = task.get('allowedActions')
    if (status == 'COMPLETED' and task.get('taskType') == 'DELIVERY'
            and isinstance(allowed, list) and 'CONFIRM_UNLOADING' in allowed):
        return 'HANDOFF_PENDING'
    if status == 'COMPLETED': return 'SUCCESS'
    if status == 'CANCELLED': return 'CANCELLED'
    if status in ('DISPATCH_FAILED', 'REJECTED', 'TIMEOUT', 'FAILED'): return 'ATTEMPT_FAILED'
    if status in ('CREATED', 'DISPATCHING', 'DISPATCHED', 'ACCEPTED', 'EXECUTING', 'PAUSED', 'CANCELLING'): return 'IN_PROGRESS'
    return 'UNCONFIRMED'

def charging_query(platform, robot_id, registry=None):
    """Choose the documented charging query route using current published capabilities."""
    robot = platform.robot(robot_id)
    supported = robot.get('supportedTaskTypes')
    if not isinstance(supported, list) or any(not isinstance(t, str) for t in supported):
        raise RobotError('INVALID_RESPONSE', '机器人缺少有效的 supportedTaskTypes，不能猜测充电接口。')
    registry = registry or Registry()
    candidates = []
    if 'CLEANING' in supported:
        candidates.append({'taskType': 'CLEANING', 'taskTypeLabel': registry.task_label('CLEANING'),
                           'action': 'CHARGE', 'actionLabel': registry.action_label('CLEANING', 'CHARGE'),
                           'parameterTemplate': {'action': 'CHARGE'},
                           'requiredParameters': ['action'], 'optionalParameters': ['targetPointId'],
                           'targetSource': '省略 targetPointId 使用已配置默认站；指定站 ID 由现场提供，此目录不返回充电站清单。'})
    if 'RECHARGE' in supported:
        candidates.append({'taskType': 'RECHARGE', 'taskTypeLabel': registry.task_label('RECHARGE'),
                           'action': None, 'actionLabel': '回充', 'parameterTemplate': {},
                           'requiredParameters': [], 'optionalParameters': [],
                           'targetSource': '使用设备已配置的充电位置，不能指定充电站或目标电量。'})
    result = {'intent': 'CHARGING', 'robotId': robot_id, 'robot': robot,
              'supportedTaskTypes': supported, 'route': None, 'catalog': None,
              'executionReadiness': 'NOT_VALIDATED', 'physicalChargingCapability': 'NOT_INFERRED',
              'notice': '这是只读充电接口查询，未创建任务；ONLINE、IDLE 或目录成功不证明现场可立即执行。'}
    if len(candidates) == 0:
        result.update({'supportStatus': 'NOT_DECLARED', 'needsClarification': True,
                       'message': '当前 supportedTaskTypes 未公布已知的外部充电路由；不能据此断言设备不能充电。'})
        return result
    if len(candidates) > 1:
        result.update({'supportStatus': 'AMBIGUOUS', 'needsClarification': True, 'candidateRoutes': candidates,
                       'message': '同时公布 CLEANING 与 RECHARGE，需确认要查询哪一种充电路由；没有自动猜测或下发。'})
        return result
    route = candidates[0]
    catalog = platform.options(robot_id, route['taskType'], action=route['action'])
    if not isinstance(catalog, dict) or not isinstance(catalog.get('options'), list):
        raise RobotError('INVALID_RESPONSE', '充电任务目录缺少 options 数组。')
    empty = not catalog['options']
    result.update({'supportStatus': 'DECLARED', 'needsClarification': False, 'route': route, 'catalog': catalog,
                   'optionsSemantics': {'empty': empty,
                       'message': ('空 options 只表示此目录没有可选目标；该充电路由允许使用默认配置，不代表不支持充电。'
                                   if empty else '目录已原样返回；不能将其他类型的方案或点位当成充电站。')}})
    return result
