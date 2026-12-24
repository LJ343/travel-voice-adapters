"""Aggregate current authorized directories; never submit tasks or persist point IDs."""
from collections import defaultdict
from datetime import datetime, timezone

from api_client import RobotError
from schema_registry import Registry

def _directory(data, robot_id, task_type, action):
    if (not isinstance(data, dict) or data.get('robotId') != robot_id
            or data.get('taskType') != task_type or not isinstance(data.get('options'), list)
            or not isinstance(data.get('operations', []), list)
            or ('action' in data and data['action'] != action)):
        raise RobotError('INVALID_RESPONSE', '目录设备、任务类型、动作或选项结构不匹配。')
    for item in data['options'] + data.get('operations', []):
        if (not isinstance(item, dict) or not isinstance(item.get('id'), str) or not item['id'].strip()
                or (item.get('name') is not None and not isinstance(item['name'], str))):
            raise RobotError('INVALID_RESPONSE', '目录选项必须有非空字符串 ID，名称须为字符串或空值。')
    names = defaultdict(list)
    for item in data['options']:
        name = item.get('name')
        if isinstance(name, str) and name.strip() and item['id'] not in names[name]:
            names[name].append(item['id'])
    return [{'name': name, 'ids': ids} for name, ids in names.items() if len(ids) > 1]


def refresh_catalog(platform, registry=None, robot_id=None):
    registry = registry or Registry()
    robots = platform.list_robots()
    if (not isinstance(robots, list) or any(not isinstance(robot, dict)
            or not isinstance(robot.get('id'), str) or not robot['id'].strip() for robot in robots)
            or len({robot['id'] for robot in robots}) != len(robots)):
        raise RobotError('INVALID_RESPONSE', '授权机器人列表格式无效或设备 ID 重复。')
    if robot_id is not None:
        robots = [robot for robot in robots if robot['id'] == robot_id]
        if not robots:
            raise RobotError('ROBOT_NOT_FOUND', '指定机器人不在当前授权列表中。')
    result = {'refreshedAt': None, 'complete': True, 'robotCount': 0, 'catalogCount': 0,
              'successfulCatalogs': 0, 'failedCatalogs': 0, 'skippedRobots': [], 'robots': []}
    for robot in robots:
        record = {'robotId': robot['id'], 'robotName': robot.get('name'), 'robotType': robot.get('type'),
                  'onlineStatus': robot.get('onlineStatus'), 'workStatus': robot.get('workStatus'),
                  'catalogs': []}
        result['robots'].append(record)
        supported = robot.get('supportedTaskTypes')
        if not isinstance(supported, list) or any(not isinstance(t, str) or not t.strip() for t in supported):
            record['catalogs'].append({'taskType': None, 'action': None, 'ok': False,
                                       'error': {'code': 'INVALID_RESPONSE',
                                                 'message': '设备未返回有效的支持任务类型列表。'}})
            continue
        for task_type in dict.fromkeys(supported):
            entry = registry.tasks.get(task_type, {})
            actions = list(entry.get('variants', {})) if task_type == 'CLEANING' else [None]
            if not actions:
                record['catalogs'].append({'taskType': task_type, 'action': None, 'ok': False,
                                           'parametersRegistered': False,
                                           'error': {'code': 'UNSUPPORTED_SCHEMA',
                                                     'message': '未登记该清洁指令的动作目录，不能声称已刷新所有分支。'}})
            for action in actions:
                catalog = {'taskType': task_type, 'taskTypeName': registry.task_label(task_type, robot.get('type')),
                           'action': action, 'actionName': registry.action_label(task_type, action) if action else None,
                           'parametersRegistered': registry.parameters_registered(task_type, robot.get('type'))}
                record['catalogs'].append(catalog)
                try:
                    data = platform.options(robot['id'], task_type, action=action)
                    duplicates = _directory(data, robot['id'], task_type, action)
                    catalog.update({'ok': True, 'options': data['options'],
                                    'operations': data.get('operations', []),
                                    'operationLabels': [{'id': item['id'], 'name': registry.operation_label(item['id'])}
                                                        for item in data.get('operations', [])],
                                    'refreshedAt': data.get('refreshedAt'), 'duplicateNames': duplicates})
                except RobotError as error:
                    catalog.update({'ok': False, 'error': error.as_dict()})
    result['robotCount'] = len(result['robots'])
    catalogs = [catalog for robot in result['robots'] for catalog in robot['catalogs']]
    result['catalogCount'] = len(catalogs)
    result['successfulCatalogs'] = sum(catalog['ok'] for catalog in catalogs)
    result['failedCatalogs'] = result['catalogCount'] - result['successfulCatalogs']
    result['complete'] = result['failedCatalogs'] == 0
    result['refreshedAt'] = datetime.now(timezone.utc).isoformat()
    return result
