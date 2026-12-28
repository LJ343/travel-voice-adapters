"""Deterministic Chinese robot replies. This module performs no I/O or network calls."""
from datetime import datetime, timedelta, timezone
import math
import re

from schema_registry import SEMANTIC_ROUTES

BEIJING = timezone(timedelta(hours=8))
TASK_STATUS = {
    'CREATED': '已受理', 'DISPATCHING': '调度中', 'DISPATCHED': '已下发',
    'ACCEPTED': '设备已接受', 'EXECUTING': '执行中', 'PAUSED': '已暂停',
    'CANCELLING': '取消中', 'COMPLETED': '已完成', 'CANCELLED': '已取消',
    'DISPATCH_FAILED': '下发失败', 'REJECTED': '已拒绝', 'TIMEOUT': '超时',
    'FAILED': '失败', 'UNKNOWN': '任务状态未知', 'NOT_SUBMITTED': '未下发',
}
DEVICE_STATUS = {
    'ONLINE': '在线', 'OFFLINE': '离线', 'STALE': '通信数据较旧',
    'IDLE': '空闲', 'MANUAL': '手动模式', 'AUTO': '自动模式',
    'CHARGING': '正在充电', 'BUSY': '忙碌', 'WORKING': '作业中',
    'EXECUTING': '作业中', 'CLEANING': '清扫中', 'MOVING': '移动中',
    'PAUSED': '已暂停', 'ERROR': '异常', 'FAULT': '异常',
    'DISABLED': '已停用', 'ENABLED': '已启用', 'UNKNOWN': '状态未确认',
}
CONTROL_ACTION = {
    'PAUSE': '暂停', 'RESUME': '恢复', 'CANCEL': '取消', 'RETRY': '重试',
    'OPEN_LOADING': '开舱上货', 'CONFIRM_LOADING': '确认上货完成',
    'OPEN_UNLOADING': '开舱取货', 'CONFIRM_UNLOADING': '确认取货完成',
}
COMMAND_STATUS = {
    'CREATED': '已创建，等待处理', 'PROCESSING': '处理中',
    'ACCEPTED': '已受理，任务是否生效仍需查询任务状态',
    'REJECTED': '已拒绝',
}
TASK_NAMES = {
    'CALL': '呼叫机器人', 'DELIVERY': '配送任务', 'TRAY_TRANSFER': '顶升任务',
    'DOOR_OPEN': '打开舱门', 'DOOR_CLOSE': '关闭舱门',
    'RECHARGE': '一键回充', 'CLEANING': '清洁指令', 'AGV_ORDER': '抓取并转运行李框',
}
CLEANING_ACTIONS = {
    'EXECUTE_PROGRAM': '清扫任务', 'CHARGE': '充电任务', 'SUPPLY': '补给任务',
    'RETURN_HOME': '一键返航', 'RETURN_TO_POINT': '返回返航点',
    'START_SCHEDULE': '启动已有定时任务',
}
OPERATIONS = {'MOVE': '移动', 'PICKUP': '取货', 'DROPOFF': '卸货'}
CHARGING_ROUTES = {'recharge': ('RECHARGE', None), 'charge': ('CLEANING', 'CHARGE')}


def _text(value, default=''):
    if value is None:
        return default
    return re.sub(r'[\r\n\t]+', ' ', str(value)).strip() or default


def _public_text(value, default=''):
    """Handoff phones are request parameters, not spoken task summaries."""
    return re.sub(r'(?<![0-9])1[3-9][0-9]{9}(?![0-9])', '（手机号已隐藏）', _text(value, default))


def _awaits_unloading(task):
    actions = _dict(task).get('allowedActions')
    return isinstance(actions, list) and 'CONFIRM_UNLOADING' in actions


def _dict(value):
    return value if isinstance(value, dict) else {}


def _unwrap(value):
    if isinstance(value, dict) and isinstance(value.get('data'), (dict, list)):
        return value['data']
    return value


def _code(value):
    return _text(value).upper()


def _name(robot):
    return _text(_dict(robot).get('name') or _dict(robot).get('robotName'), '机器人')


def _number(value):
    """Read percentages naturally while retaining exact numeric information."""
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    if value < 0 or value > 100:
        return None
    whole = int(value)
    digits = '零一二三四五六七八九'
    if whole == 100:
        result = '一百'
    elif whole < 10:
        result = digits[whole]
    elif whole < 20:
        result = '十' + (digits[whole % 10] if whole % 10 else '')
    else:
        result = digits[whole // 10] + '十' + (digits[whole % 10] if whole % 10 else '')
    if value != whole:
        decimal = format(value, '.12f').rstrip('0').split('.')[1]
        result += '点' + ''.join(digits[int(x)] for x in decimal)
    return result


def _percent(value):
    number = _number(value)
    return '百分之' + number if number is not None else None


def _status(value, *, device=False, english=False, command=False):
    code = _code(value)
    mapping = DEVICE_STATUS if device else COMMAND_STATUS if command else TASK_STATUS
    label = mapping.get(code, '状态释义未确认' if code else '状态暂未获取到')
    return (code + '（' + label + '）') if english and code else label


def _task_label(registry, task_type, robot_type=None, english=False):
    label = None
    if registry is not None:
        label = registry.task_label(task_type, robot_type)
    if not label or label == task_type:
        if task_type == 'AGV_JOB':
            label = {'COMPOSITE': '抓取行李框', 'TRAY_TRANSPORT': '转运行李框'}.get(robot_type)
        else:
            label = TASK_NAMES.get(task_type)
    label = label or '未登记中文释义的任务类型'
    return label + '（' + task_type + '）' if english and task_type else label


def _action_label(registry, task_type, action, english=False):
    label = registry.action_label(task_type, action) if registry else None
    if not label or label == action:
        label = CLEANING_ACTIONS.get(action) or CONTROL_ACTION.get(action) or '未登记中文释义的动作'
    return label + '（' + action + '）' if english and action else label


def _operation_label(registry, code, english=False):
    label = registry.operation_label(code) if registry else None
    if not label or label == code:
        label = OPERATIONS.get(code, '未登记中文释义的操作')
    return label + '（' + code + '）' if english and code else label


def _catalog_route(data, spec=None):
    """Real directory metadata takes precedence over intent vocabulary."""
    spec = _dict(spec)
    semantic = spec.get('action')
    inferred_type, inferred_action = CHARGING_ROUTES.get(semantic) or SEMANTIC_ROUTES.get(semantic, (None, None))
    typ = data.get('taskType') or spec.get('task_type') or spec.get('taskType') or inferred_type
    typ = _code(typ)
    if typ != 'CLEANING':
        return typ, None
    action = data.get('action')
    if not action:
        action = inferred_action or semantic or 'EXECUTE_PROGRAM'
    return typ, _code(action)


def _catalog_label(registry, task_type, action, robot, english=False):
    if task_type == 'CLEANING':
        label = {'EXECUTE_PROGRAM':'清扫方案', 'CHARGE':'充电动作', 'SUPPLY':'补给动作',
                 'RETURN_HOME':'一键返航动作', 'RETURN_TO_POINT':'返航点',
                 'START_SCHEDULE':'已有定时任务'}.get(action)
    elif task_type in ('CALL', 'DELIVERY', 'TRAY_TRANSFER'):
        label = {'CALL':'呼叫目标点', 'DELIVERY':'配送目标点', 'TRAY_TRANSFER':'顶升任务点位'}[task_type]
    elif task_type == 'RECHARGE':
        label = '回充动作'
    elif task_type == 'AGV_JOB' and (_dict(robot).get('type') or _dict(robot).get('robotType')) == 'COMPOSITE':
        label = '抓取站点'
    elif task_type in ('AGV_JOB', 'AGV_ORDER'):
        label = '作业站点' if task_type == 'AGV_JOB' else '抓取并转运目的站点'
    else:
        label = None
    if not label:
        label = (_action_label(registry, task_type, action) if action else
                 _task_label(registry, task_type, _dict(robot).get('type') or _dict(robot).get('robotType')))
    if english and task_type:
        kind = _dict(robot).get('type') or _dict(robot).get('robotType')
        label += '，任务类型为' + _task_label(registry, task_type, kind, english=True)
        if action:
            label += '，指令类型为' + _action_label(registry, task_type, action, english=True)
    return label


def _time(value):
    if not value:
        return '暂未获取到'
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if dt.tzinfo is None:
            return '记录缺少时区，暂无法确认北京时间'
        return '北京时间' + dt.astimezone(BEIJING).strftime('%Y年%m月%d日%H时%M分%S秒')
    except (ValueError, TypeError):
        return '时间记录无法解析'


def _robot_line(robot, fields, registry=None):
    english = 'english' in fields
    details = 'details' in fields
    parts = []
    if details or 'online' in fields:
        parts.append(_status(robot.get('onlineStatus'), device=True, english=english))
    if details or 'work' in fields:
        parts.append('工作状态为' + _status(robot.get('workStatus'), device=True, english=english))
    if details or 'management' in fields:
        parts.append('管理状态为' + _status(robot.get('managementStatus'), device=True, english=english))
    if details or 'battery' in fields:
        charge = _percent(robot.get('battery'))
        prefix = '最后记录的电量为' if robot.get('onlineStatus') == 'OFFLINE' else '电量'
        parts.append(prefix + charge if charge is not None else '电量暂未获取到')
    if details or 'task_types' in fields:
        tasks = robot.get('supportedTaskTypes')
        if isinstance(tasks, list):
            labels = [_task_label(registry, t, robot.get('type'), english) for t in tasks]
            parts.append('支持' + '、'.join(labels) if labels else '当前未公布可用任务类型')
        else:
            parts.append('支持的任务类型暂未获取到')
    if details or 'id' in fields:
        parts.append('机器人编号为' + _text(robot.get('id') or robot.get('robotId'), '未返回'))
    if details or 'last_report' in fields:
        parts.append('最后上报时间为' + _time(robot.get('lastSeenAt')))
    if 'position' in fields:
        position = _dict(robot.get('position'))
        x, y = _number(position.get('x')), _number(position.get('y'))
        updated = robot.get('positionUpdatedAt')
        if x is None or y is None or not updated:
            parts.append('位置或更新时间缺失，无法确认当前位置')
        else:
            parts.append('最后记录的地图坐标为横向' + str(x) + '%，纵向' + str(y) + '%')
            parts.append('位置更新时间为' + _time(updated))
            parts.append('地图为' + _text(robot.get('mapId'), '未知') + '，版本为' +
                         _text(robot.get('mapVersion'), '未知'))
            if robot.get('onlineStatus') != 'ONLINE':
                parts.append('设备当前通信状态无法证明位置仍然有效')
    return _name(robot) + ('，' + '，'.join(parts) if parts else '') + '。'


def _catalog_lines(data, robot, fields, registry, task_type=None, action=None):
    english = 'english' in fields or 'details' in fields
    technical = 'id' in fields or 'details' in fields
    task_type, action = _catalog_route(data, {'task_type':task_type,'action':action})
    label = _catalog_label(registry, task_type, action, robot, english)
    options = data.get('options')
    if not isinstance(options, list):
        return [label + '目录暂未获取到。']
    lines = []
    for item in options:
        if not isinstance(item, dict):
            continue
        name = _text(item.get('name'), '未返回名称的选项')
        suffix = '，编号为' + _text(item.get('id'), '未返回') if technical else ''
        lines.append(label + '：' + name + suffix + '。')
    if not options:
        lines.append(label + '目录本次没有列出可选项，空选项不代表不支持该操作。')
        if task_type == 'CLEANING' and action == 'CHARGE':
            lines.append('未指定充电目标时使用设备已配置的默认站；此目录不返回充电站清单。')
        elif task_type == 'RECHARGE':
            lines.append('一键回充使用设备已配置的充电位置，不指定充电站或目标电量。')
    operations = data.get('operations')
    if isinstance(operations, list) and (operations or 'operations' in fields or 'details' in fields):
        names = [_operation_label(registry, _text(item.get('id')), english)
                 for item in operations if isinstance(item, dict)]
        lines.append('动作目录包括' + '、'.join(names) + '。' if names else '本次动作目录没有列出操作。')
    return lines


def _target_query_lines(spec, data, robot, fields, registry, include_notice=True):
    targets = []
    for field in ('target', 'destination', 'pickup'):
        value = spec.get(field)
        if isinstance(value, str) and value.strip() and value not in targets:
            targets.append(value)
    if not targets:
        return None
    typ, action = _catalog_route(data, spec)
    english = 'english' in fields or 'details' in fields
    technical = 'id' in fields or 'details' in fields
    label = _catalog_label(registry, typ, action, robot, english)
    options = data.get('options')
    if not isinstance(options, list):
        return [label + '目录暂未获取到，尚不能核对指定目标。']
    lines = []
    for target in targets:
        matches = {item['id']:item for item in options if isinstance(item, dict)
                   and isinstance(item.get('id'),str)
                   and (item['id'] == target or item.get('name') == target)}
        if not matches:
            lines.append('当前' + label + '目录中没有找到“' + _text(target) + '”，无法确认该目标已登记；请核对平台目录名称。')
        elif len(matches) > 1:
            lines.append('当前' + label + '目录中“' + _text(target) + '”对应多个不同点位，请说明具体点位编号。')
            if technical:
                for item in matches.values():
                    lines.append(_text(item.get('name'), '未返回名称的选项') + '，编号为' + item['id'] + '。')
        else:
            item = next(iter(matches.values()))
            value = _text(item.get('name'), '用户指定的目标')
            lines.append('当前' + label + '目录中包含“' + value + '”' + ('，编号为' + item['id'] if technical else '') + '。')
    if include_notice:
        lines.append('本次仅核对目录，未下发任务；点位已登记不代表当前现场一定可执行。')
    return lines


def _aggregated_options(spec, data, record, fields, registry):
    robots = [item for item in data.get('robots', []) if isinstance(item, dict)]
    title_robot = robots[0] if len(robots) == 1 else record
    lines = [_name(title_robot) + '点位目录查询结果']
    failed = False
    targeted = False
    for robot in robots:
        if len(robots) > 1:
            lines.append(_name(robot) + '。')
        for catalog in robot.get('catalogs', []):
            if not isinstance(catalog, dict):
                continue
            if catalog.get('ok') is True:
                target_lines = _target_query_lines(spec, catalog, robot, fields, registry,
                                                   include_notice=False)
                if target_lines is None:
                    lines.extend(_catalog_lines(catalog, robot, fields, registry))
                else:
                    targeted = True
                    lines.extend(target_lines)
            else:
                failed = True
                typ, action = _catalog_route(catalog)
                label = _catalog_label(registry, typ, action, robot,
                                       'english' in fields or 'details' in fields)
                message = _text(_dict(catalog.get('error')).get('message'), '没有取得结果')
                lines.append(label + '目录本次未查询成功：' + message + '。')
    if len(lines) == 1:
        lines.append('本次没有取得该机器人的点位目录。')
    if failed or data.get('complete') is False:
        lines.append('部分目录查询未成功，以上不能视为完整的可用点位清单。')
    if targeted:
        lines.append('本次仅核对目录，未下发任务；点位已登记不代表当前现场一定可执行。')
    return '\n'.join(lines)


def _declared_task_label(registry, task_type, robot_type, english):
    label = _task_label(registry, task_type, robot_type, english)
    if label.startswith('未登记中文释义的任务类型'):
        return _text(task_type, '未返回任务类型') + '（中文释义未登记）'
    return label


def _declared_action_label(registry, task_type, action, english):
    label = _action_label(registry, task_type, action, english)
    if label.startswith('未登记中文释义的动作'):
        return _text(action, '未返回动作') + '（中文释义未登记）'
    return label


def _declared_operation_label(registry, operation, english):
    code = operation.get('id')
    label = _operation_label(registry, code, english)
    if label.startswith('未登记中文释义的操作'):
        name = _public_text(operation.get('name'))
        if name and name != code:
            return name + ('（' + code + '）' if english else '')
        return code + '（中文释义未登记）'
    return label


def _aggregated_capabilities(data, fields, registry):
    """Describe fleet declarations and queried operations, never infer control authority."""
    robots = [item for item in data.get('robots', []) if isinstance(item, dict)]
    lines = ['各机器人任务与操作查询结果']
    failed = data.get('complete') is False
    english = 'english' in fields or 'details' in fields
    for robot in robots:
        heading = _name(robot)
        if robot.get('onlineStatus'):
            heading += '（' + _status(robot['onlineStatus'], device=True, english=english) + '）'
        lines.extend(['', heading])
        if 'id' in fields or 'details' in fields:
            lines.append('机器人编号：' + _text(robot.get('robotId') or robot.get('id'), '未返回') + '。')
        catalogs = robot.get('catalogs')
        if not isinstance(catalogs, list):
            failed = True
            lines.append('支持的任务与操作目录本次未获取到。')
            continue
        if not catalogs:
            lines.append('当前授权目录未公布可用任务类型，不能据此判断机器人硬件不支持。')
            continue
        groups = {}
        for catalog in catalogs:
            if not isinstance(catalog, dict):
                failed = True
                lines.append('部分操作目录格式未确认，未据此推断能力。')
                continue
            groups.setdefault(catalog.get('taskType'), []).append(catalog)
        for task_type, entries in groups.items():
            if not isinstance(task_type, str) or not task_type:
                failed = True
                message = _public_text(_dict(entries[0].get('error')).get('message'), '未取得有效的支持任务类型')
                lines.append('支持的任务类型本次未完整获取：' + message + '。')
                continue
            label = _declared_task_label(registry, task_type, robot.get('robotType') or robot.get('type'), english)
            lines.append(label + '。')
            successful = [entry for entry in entries if entry.get('ok') is True]
            if task_type == 'CLEANING':
                actions = list(dict.fromkeys(entry['action'] for entry in successful
                                            if isinstance(entry.get('action'), str) and entry['action']))
                if actions:
                    labels = [_declared_action_label(registry, task_type, action, english) for action in actions]
                    lines.append('目录已查到的清洁指令：' + '、'.join(labels) + '。')
            for entry in entries:
                action = entry.get('action')
                scope = (_declared_action_label(registry, task_type, action, english)
                         if isinstance(action, str) and action else label)
                if entry.get('ok') is not True:
                    failed = True
                    message = _public_text(_dict(entry.get('error')).get('message'), '没有取得结果')
                    lines.append(scope + '操作目录本次未查询成功：' + message + '。')
                    continue
                operations = entry.get('operations', [])
                if isinstance(operations, list):
                    labels = [_declared_operation_label(registry, operation, english)
                              for operation in operations if isinstance(operation, dict)
                              and isinstance(operation.get('id'), str) and operation['id']]
                    if labels:
                        prefix = scope + '目录公布操作：' if action else '目录公布操作：'
                        lines.append(prefix + '、'.join(dict.fromkeys(labels)) + '。')
            if entries and all(entry.get('parametersRegistered') is False for entry in entries):
                lines.append('此设备的该类任务尚未开放客户端新建参数。')
    if not robots:
        lines.append('本次授权目录没有返回机器人。')
    if failed:
        lines.append('部分操作目录未查询成功，未取得的内容不能据此判断为不支持。')
    lines.append('以上为平台已公布的任务和查询到的操作；具体执行与控制仍以设备状态及当前任务允许操作为准。')
    return '\n'.join(lines)


def delivery_progress(robot, task):
    """Describe the live device, the bound delivery, and its currently permitted handoff."""
    name = _public_text(robot.get('name'), '配送机器人')
    work = _status(robot.get('workStatus'), device=True)
    status = task.get('status')
    route = _public_text(task.get('name'), '当前配送任务')
    lines = [name + '当前' + work + '。配送单“' + route + '”' + _status(status) + '。']
    allowed = task.get('allowedActions')
    terminal = status in ('COMPLETED', 'CANCELLED', 'FAILED', 'REJECTED', 'DISPATCH_FAILED', 'TIMEOUT')
    awaiting = status == 'COMPLETED' and isinstance(allowed, list) and 'CONFIRM_UNLOADING' in allowed
    if terminal and not awaiting:
        lines.append('这笔配送当前没有待办交接。')
        return '\n'.join(lines), False
    if robot.get('onlineStatus') != 'ONLINE' or robot.get('managementStatus') == 'DISABLED' or robot.get('workStatus') == 'MANUAL':
        lines.append('请先核实设备是否在线、已启用并处于自动模式，再继续交接。')
    elif not isinstance(allowed, list):
        lines.append('平台暂未返回可用的交接动作，请稍后再查进度。')
    else:
        prompts = {
            'OPEN_LOADING': '要装货，请说“开舱上货”',
            'CONFIRM_LOADING': '货物放好后，请说“确认上货”',
            'OPEN_UNLOADING': '要取货，请说“开舱取货”',
            'CONFIRM_UNLOADING': '取走货物后，请及时说“确认取货”',
        }
        next_steps = [phrase for action, phrase in prompts.items()
                      if action in allowed and (not terminal or action == 'CONFIRM_UNLOADING')]
        lines.append('。'.join(next_steps) + '。' if next_steps else '当前没有可操作的装卸步骤，请等设备更新进度。')
    return '\n'.join(lines), True


def render_query(op, robot, data, registry=None):
    """Return final plain Chinese text, or None for unsupported/complex rendering.

    ``op`` is a kind string or a mapping with kind, fields, task_type and action.
    The caller must fall back safely when None is returned; this function cannot
    infer calibration, maps or coordinates from a position object.
    """
    spec = op if isinstance(op, dict) else {'kind': op}
    kind = spec.get('kind')
    kind = {'refresh-catalog': 'refresh', 'execution-status': 'execution_status'}.get(kind, kind)
    fields = set(spec.get('fields') or [])
    data = _unwrap(data)
    record = _dict(robot)
    if kind == 'list':
        if not isinstance(data, list):
            return None
        fields = fields or {'online', 'battery'}
        title = '机器人电量查询结果' if 'battery' in fields else '机器人列表查询结果'
        lines = [_robot_line(item, fields, registry) for item in data if isinstance(item, dict)]
        return '\n'.join([title] + (lines or ['本次授权目录没有返回机器人。']))
    if kind in ('robot', 'capabilities'):
        if kind == 'capabilities' and isinstance(data, dict) and isinstance(data.get('robots'), list):
            return _aggregated_capabilities(data, fields, registry)
        data = _dict(data)
        record = data or record
        if kind == 'robot':
            fields = fields or {'online', 'work', 'management', 'battery'}
            return _name(record) + '状态查询结果\n' + _robot_line(record, fields, registry)
        types = record.get('supportedTaskTypes')
        lines = [_name(record) + '任务能力查询结果']
        if not isinstance(types, list):
            lines.append('支持的任务类型暂未获取到。')
        elif not types:
            lines.append('当前授权目录未公布可用任务类型，不能据此判断机器人硬件没有这些能力。')
        else:
            english = 'english' in fields or 'details' in fields
            for typ in types:
                lines.append(_task_label(registry, typ, record.get('type'), english) + '。')
                if typ == 'CLEANING':
                    variants = getattr(registry, 'tasks', {}).get(typ, {}).get('variants', {}) if registry else CLEANING_ACTIONS
                    labels = [_action_label(registry, typ, code, english) for code in variants]
                    if labels:
                        lines.append('已登记指令包括' + '、'.join(labels) + '；具体可选内容以各指令目录为准。')
        if 'id' in fields or 'details' in fields:
            lines.append('机器人编号：' + _text(record.get('id') or record.get('robotId'), '未返回') + '。')
        return '\n'.join(lines)
    if kind == 'options':
        data = _dict(data)
        if isinstance(data.get('robots'), list):
            return _aggregated_options(spec, data, record, fields, registry)
        typ, action = _catalog_route(data, spec)
        title = _name(record) + _catalog_label(registry, typ, action, record) + '目录查询结果'
        lines = _target_query_lines(spec, data, record, fields, registry)
        if lines is None:
            lines = _catalog_lines(data, record, fields, registry, typ, action)
        return '\n'.join([title] + lines)
    if kind == 'charging':
        data = _dict(data)
        record = _dict(data.get('robot')) or record
        lines = [_name(record) + '充电路径查询结果']
        route = data.get('route')
        if isinstance(route, dict):
            english = 'english' in fields or 'details' in fields
            label = _task_label(registry, route.get('taskType'), record.get('type'), english)
            if route.get('action'):
                label += '中的' + _action_label(registry, route['taskType'], route['action'], english)
            lines.append('充电使用' + label + '。')
            target = route.get('targetSource')
            if target:
                # Prefer business language over parameter field names by default.
                if route.get('taskType') == 'RECHARGE':
                    lines.append('使用设备已配置的充电位置，不指定充电站或目标电量。')
                elif route.get('taskType') == 'CLEANING' and route.get('action') == 'CHARGE':
                    lines.append('未指定目标时使用已配置的默认站；此目录不返回充电站清单。')
            catalog = data.get('catalog')
            if isinstance(catalog, dict):
                lines += _catalog_lines(catalog, record, fields, registry, route.get('taskType'), route.get('action'))
        elif data.get('supportStatus') == 'AMBIGUOUS':
            lines.append('当前公布了多条充电路径，需要明确要查询哪一条；本次没有下发任务。')
        else:
            lines.append('当前任务能力未公布已知的外部充电路径，不能据此断言设备不能充电。')
        return '\n'.join(lines)
    if kind == 'refresh':
        data = _dict(data)
        lines = ['机器人点位目录查询结果']
        for item in data.get('robots', []):
            if not isinstance(item, dict):
                continue
            lines.append(_name(item) + '。')
            for catalog in item.get('catalogs', []):
                if catalog.get('ok'):
                    lines.extend(_catalog_lines(catalog, item, fields, registry))
                else:
                    label = _action_label(registry, catalog.get('taskType'), catalog.get('action')) if catalog.get('action') else _task_label(registry, catalog.get('taskType'), item.get('robotType'))
                    lines.append(label + '目录本次未查询成功：' + _text(_dict(catalog.get('error')).get('message'), '没有取得结果') + '。')
        if len(lines) == 1:
            lines.append('本次没有返回已接入机器人的目录。')
        lines.append('本次仅重新读取平台目录，未修改平台点位、技能或下发任务。')
        return '\n'.join(lines)
    if kind == 'task':
        data = _dict(data)
        fields = fields or {'progress', 'failure', 'allowed_actions'}
        english = 'english' in fields or 'details' in fields
        title = _public_text(data.get('name'), _name(record) + '已有任务') + '查询结果'
        lines = [title, '任务' + _status(data.get('status'), english=english) + '。']
        if _awaits_unloading(data):
            lines.append('交接仍需取货确认，尚未确认取货完成。')
        if 'progress' in fields or 'details' in fields:
            progress = _percent(data.get('progress'))
            lines.append('任务进度为' + progress + '。' if progress else '任务进度暂未获取到。')
        if ('failure' in fields or 'details' in fields) and data.get('resultMessage'):
            lines.append('平台说明：' + _public_text(data['resultMessage']) + '。')
        if 'allowed_actions' in fields or 'details' in fields:
            actions = data.get('allowedActions')
            if isinstance(actions, list):
                labels = [_action_label(registry, None, a, english) for a in actions]
                lines.append('当前允许' + '、'.join(labels) + '。' if labels else '当前没有可用控制动作。')
        if 'id' in fields or 'details' in fields:
            lines.append('任务编号：' + _text(data.get('platformTaskId'), '未返回') + '。')
        return '\n'.join(lines)
    if kind == 'command':
        data = _dict(data)
        english = 'english' in fields or 'details' in fields
        label = _action_label(registry, None, data.get('action'), english)
        lines = [_name(record) + label + '命令查询结果', '控制命令' + _status(data.get('status'), command=True, english=english) + '。']
        if 'id' in fields or 'details' in fields:
            lines.append('控制命令编号：' + _text(data.get('commandId'), '未返回') + '。')
            lines.append('任务编号：' + _text(data.get('platformTaskId'), '未返回') + '。')
        return '\n'.join(lines)
    if kind == 'execution_status':
        data = _dict(data)
        return '机器人任务执行能力查询结果\n' + ('正式任务执行已启用。' if data.get('writesEnabled') is True else '当前未启用正式任务执行。') + '\n消息接收不发布业务指令。'
    if kind == 'schemas':
        data = _dict(data)
        english = 'english' in fields or 'details' in fields
        lines = ['机器人已登记任务类型查询结果']
        for typ, entry in data.items():
            if not isinstance(entry, dict):
                continue
            labels = entry.get('robotLabels', {})
            if labels:
                for robot_type, label in labels.items():
                    prefix = {'COMPOSITE': '复合机器人', 'TRAY_TRANSPORT': '转运机器人',
                              'DELIVERY': '配送机器人', 'BAGGAGE_TRANSPORT': '行李机器人'}.get(robot_type, '对应机器人')
                    lines.append(prefix + '支持' + _text(label) + ('（' + typ + '）' if english else '') + '。')
            else:
                lines.append(_task_label(registry, typ, english=english) + '。')
            actions = entry.get('actions') or []
            if actions:
                lines.append('指令包括' + '、'.join(_action_label(registry, typ, a, english) for a in actions) + '。')
        return '\n'.join(lines)
    return None


def _error_dict(error):
    if hasattr(error, 'as_dict'):
        error = error.as_dict()
    error = _dict(error)
    return _dict(error.get('error')) or error


def _error_detail(error):
    parts = []
    if error.get('status') is not None:
        parts.append('HTTP状态 ' + _text(error['status']))
    if error.get('code'):
        parts.append('错误码 ' + _text(error['code']))
    if error.get('message'):
        parts.append('错误内容 ' + _text(error['message']))
    if error.get('requestId'):
        parts.append('请求编号 ' + _text(error['requestId']))
    return '；'.join(parts)


def _warning_messages(submission):
    # Validation notices are not evidence of a problem with this particular task.
    boilerplate = ('allowedActions 是查询时', 'RETRY 是业务重做', '目录', '校验',
                   'ONLINE', '手动模式', '任务是否完成', '现场', '预检', '本地')
    actual = []
    for warning in submission.get('warnings', []):
        if isinstance(warning, str) and not any(term in warning for term in boilerplate):
            if any(term in warning for term in ('当前正在', '暂未', '失败', '异常', '受理不明', '受理结果未知')):
                actual.append(_text(warning))
    return actual


def _device_warning(submission, task_text, robot_name, observed_task):
    robot = _dict(submission.get('observedRobot'))
    if not robot:
        return None
    online, work = robot.get('onlineStatus'), robot.get('workStatus')
    if online == 'OFFLINE':
        return robot_name + '本次查询显示离线，任务受理不代表设备已经接收或执行。'
    if online == 'STALE':
        return robot_name + '通信数据较旧，任务实际执行情况尚需确认。'
    if work == 'CHARGING':
        if any(term in task_text for term in ('回充', '充电')):
            return None
        if observed_task.get('status') in ('EXECUTING', 'COMPLETED'):
            return None
        if robot.get('type') == 'DELIVERY' and not robot.get('currentTaskId'):
            return None
        return robot_name + '本次查询显示正在充电，新任务可能等待或后续失败。'
    if work and work != 'IDLE' and not observed_task.get('status'):
        state = DEVICE_STATUS.get(work)
        if state:
            return robot_name + '本次查询的工作状态为' + state + '，不能据此判断新任务已经开始。'
    return None


def render_execution(task_text, robot_name, *, submission=None, observed_task=None,
                     creation_command_id=None, error=None, clock=None, control_action=None):
    """Produce exactly a specific title and nine fixed fields from real evidence."""
    task_text = _public_text(task_text, '任务内容未确定')
    robot_name = _public_text(robot_name, '未确定')
    submission = _dict(submission)
    response = _dict(_unwrap(submission))
    observed_task = _dict(_unwrap(observed_task))
    error = _error_dict(error)
    accepted_unknown = error.get('acceptance') == 'UNKNOWN'
    rejected = error.get('acceptance') == 'REJECTED'
    if observed_task.get('status'):
        status = _code(observed_task['status'])
        meaning = TASK_STATUS.get(status, '释义未确认')
        if status == 'COMPLETED' and _awaits_unloading(observed_task):
            meaning = '已完成，待取货确认'
    elif accepted_unknown:
        status, meaning = 'UNKNOWN', '受理结果未知'
    elif rejected or control_action:
        status, meaning = 'UNKNOWN', '任务状态未知'
    elif error and error.get('submitted') is False:
        status, meaning = 'NOT_SUBMITTED', '未下发'
    elif not control_action and response.get('status'):
        status = _code(response['status'])
        meaning = TASK_STATUS.get(status, '释义未确认')
    elif submission.get('submitted') is False:
        status, meaning = 'NOT_SUBMITTED', '未下发'
    else:
        status, meaning = 'UNKNOWN', '任务状态未知'
    task_id = observed_task.get('platformTaskId') or response.get('platformTaskId') or error.get('platformTaskId')
    command_id = submission.get('commandId') or response.get('commandId')
    if control_action:
        if not command_id and (accepted_unknown or rejected):
            command_id = error.get('commandId')
    else:
        command_id = creation_command_id or command_id or error.get('commandId')
    source = submission.get('dataSource')
    if rejected:
        source_text = '平台 POST 拒绝'
    elif accepted_unknown:
        source_text = '平台 POST 受理结果待确认'
    elif source == 'persisted_acceptance' or (submission.get('networkPostSent') is False and response):
        source_text = '持久化受理记录'
    elif source == 'platform_POST' or submission.get('networkPostSent') is True:
        source_text = '平台 POST 受理'
    elif error.get('submitted') is False:
        source_text = '本地校验（未发送 POST）'
    else:
        source_text = '未取得受理证据'
    if observed_task:
        source_text = ('实时 GET 查询' if source_text == '未取得受理证据'
                       else source_text + ' + 实时 GET 查询')
    warnings = _warning_messages(submission)
    if control_action == 'OPEN_UNLOADING' and response and not error and not _awaits_unloading(observed_task):
        warnings.append('取走货物后请及时说“确认取货”')
    if _awaits_unloading(observed_task):
        warnings.append('交接仍需取货确认，尚未确认取货完成')
    device_warning = _device_warning(submission, task_text, robot_name, observed_task)
    if device_warning:
        if _dict(submission.get('observedRobot')).get('workStatus') == 'CHARGING':
            generic = '设备在线且非手动，但当前非 IDLE；真实请求可能排队或后续失败'
            warnings = [warning for warning in warnings if warning.rstrip('。；;') != generic]
        warnings.append(device_warning)
    if (not control_action and response and _dict(submission.get('observedRobot')).get('type') == 'DELIVERY'
            and (observed_task.get('taskType') or submission.get('requestedTaskType')) == 'CALL'):
        warnings.append('召唤到点后会自动返回充电桩，移动中不能打开舱门')
    if error:
        warnings.append(_error_detail(error) or '本次未取得明确结果。')
    followup = _error_dict(submission.get('followupError'))
    if followup:
        explanation = ('任务状态仍未确认' if control_action else '当前保留受理响应中的任务状态')
        warnings.append('受理后的任务状态查询未成功，' + explanation + '；' +
                        (_error_detail(followup) or '暂未取得实时任务状态'))
    if observed_task.get('status') in ('DISPATCH_FAILED', 'REJECTED', 'TIMEOUT', 'FAILED'):
        failure = observed_task.get('resultMessage')
        if failure:
            warnings.append(_text(failure))
    if control_action and response.get('status'):
        command_status = '控制命令' + _status(response['status'], command=True)
        if not observed_task:
            command_status += '，尚未取得任务状态'
        warnings.append(command_status)
    instant = clock() if callable(clock) else clock
    instant = instant or datetime.now(BEIJING)
    if not isinstance(instant, datetime):
        raise TypeError('clock must be a datetime or a callable returning datetime')
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=BEIJING)
    title_base = task_text + ('' if task_text.endswith('任务') else '任务')
    title = title_base + (meaning[2:] if meaning.startswith('任务') else meaning)
    warnings = list(dict.fromkeys(_public_text(warning).rstrip('。；;') for warning in warnings if warning))
    lines = [title, '结果类型：' + ('拒绝' if rejected else '任务执行'),
             '任务：' + task_text, '机器人：' + robot_name,
             '任务状态：' + status + '（' + meaning + '）',
             '必要提醒：' + ('；'.join(warnings) if warnings else '无'),
             '任务ID：' + _text(task_id, '无'), '命令ID：' + _text(command_id, '无'),
             '数据来源：' + source_text,
             '查询时间：' + instant.astimezone(BEIJING).strftime('%Y-%m-%d %H:%M:%S +08:00')]
    return '\n'.join(lines)


def render_preview(task_text, robot_name, result):
    result = _dict(result)
    task_text = _public_text(task_text, _public_text(robot_name, '机器人') + '任务')
    offline = result.get('mode') == 'offline-dry-run' or result.get('dataSource') == 'offline_snapshot'
    if result.get('ok') is False:
        message = _public_text(_error_dict(result).get('message'), '参数校验未通过。')
        return task_text + '预检结果\n参数校验未通过，尚未下发任务。\n' + message
    if result.get('ok') is not True:
        return task_text + '预检结果\n本次没有取得明确的参数校验结果，尚未下发任务。'
    lines = [task_text + '预检结果', '参数校验通过，尚未下发任务。']
    if offline:
        lines.append('本次使用离线模拟数据，不代表当前现场状态。')
    body = _dict(_dict(result.get('plannedRequest')).get('body'))
    parameters = _dict(body.get('parameters'))
    if body.get('taskType') == 'RECHARGE':
        lines.append('使用设备已配置的默认充电位置。')
    elif body.get('taskType') == 'CLEANING' and parameters.get('action') in ('CHARGE', 'charge') and not parameters.get('targetPointId'):
        lines.append('未指定目标，将使用设备已配置的默认站。')
    return '\n'.join(lines)


def render_error(title, error, details=False):
    error = _error_dict(error)
    message = _public_text(error.get('message'), '本次没有取得所问结果。')
    title = _public_text(title, '机器人查询未成功')
    if not any(term in title for term in ('未成功', '未下发', '需要', '未确认')):
        title += '未成功'
    lines = [title, message]
    if details:
        technical = _error_detail(error)
        if technical:
            lines.append(_public_text(technical))
    return '\n'.join(lines)
