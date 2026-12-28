#!/usr/bin/env python3
"""Robot queries, explicit previews and durable task creation/control."""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from api_client import ApiClient, DEFAULT_CONFIG, Platform, RobotError, load_config, segment, READ_ONLY_DEPLOYMENT
from schema_registry import Registry
from voice_assignment import available
from task_service import ACTIONS, DEFAULT_STATE, SnapshotPlatform, create_payload, create_request_body, control_payload, preview_command_id, task_outcome, charging_query
from execution_store import DELIVERY_SESSION_ENV, ExecutionStore, command_namespace, delivery_session_scope

def parser():
    p = argparse.ArgumentParser(description='机器人平台查询、参数预检及正式任务创建/控制。')
    p.add_argument('--config', default=str(DEFAULT_CONFIG))
    p.add_argument('--schema-dir', help='额外正式任务类型 schema 的目录；不覆盖已登记类型')
    p.add_argument('--json-errors', action='store_true', help='HTTP业务拒绝输出stdout JSON（ok=false）；配置、网络或受理结果未知仍返回失败')
    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('schemas', help='列出已登记参数类型和动作分支；不联网')
    sub.add_parser('execution-status', help='读取本地执行能力设置，不下发任务')
    queries = [sub.add_parser('list', help='查询当前凭证的全部机器人')]
    robot = sub.add_parser('robot'); robot.add_argument('--robot-id', required=True); queries.append(robot)
    charging = sub.add_parser('charging', help='按当前 supportedTaskTypes 查询正确的充电目录；只读，不下发')
    charging.add_argument('--robot-id', required=True); queries.append(charging)
    options = sub.add_parser('options'); options.add_argument('--robot-id', required=True)
    options.add_argument('--task-type', required=True); options.add_argument('--action', help='仅 CLEANING 的动作目录')
    queries.append(options)
    refresh = sub.add_parser('refresh-catalog', help='只读刷新授权机器人各任务/动作的中文点位、清扫方案和返航点目录，不改 Skill 或下发任务')
    refresh.add_argument('--robot-id', help='仅刷新指定的当前授权机器人；省略时刷新已接入业务类别')
    queries.append(refresh)
    task = sub.add_parser('task'); task.add_argument('--task-id', required=True); queries.append(task)
    command = sub.add_parser('command'); command.add_argument('--task-id', required=True)
    command.add_argument('--command-id', required=True); queries.append(command)
    create = sub.add_parser('create', help='创建任务；--execute正式下发，--dry-run仅预检')
    create.add_argument('--robot-id', required=True); create.add_argument('--task-type', required=True)
    create.add_argument('--name', required=True); create.add_argument('--parameters-json', required=True)
    create.add_argument('--priority', type=int, default=50)
    create.add_argument('--site-config', help='有来源的现场 ID 许可表；不证明当前现场安全')
    control = sub.add_parser('control', help='按 allowedActions 控制任务；--execute正式提交')
    control.add_argument('--task-id', required=True); control.add_argument('--action', choices=ACTIONS, required=True)
    control.add_argument('--reason', default=None)
    for item in queries + [create, control]: item.add_argument('--offline-snapshot', help='offline:true 的离线演示 JSON')
    for item in [create, control]:
        item.add_argument('--operation-id', required=True, help='本次业务请求的稳定来源标识；重复处理保持相同标识')
        mode = item.add_mutually_exclusive_group()
        mode.add_argument('--dry-run', action='store_true'); mode.add_argument('--execute', action='store_true', help='正式创建/控制任务')
        item.add_argument('--state-dir', default=str(DEFAULT_STATE), help='执行请求及受理结果的持久记录目录')
    event = sub.add_parser('mqtt-event', help='纯离线校验 MQTT 信封；不订阅也不发布')
    event.add_argument('--file', required=True); event.add_argument('--topic', required=True)
    return p

def read_json(path, code):
    try: return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError): raise RobotError(code, '无法读取有效的本地 JSON 文件。')

def dispatch(args, source=None, *, delivery_scope=None, prior_task_id=None, assigned_type=None):
    mutation = args.command in ('create', 'control')
    if mutation and args.execute and args.offline_snapshot:
        raise RobotError('OFFLINE_EXECUTION_FORBIDDEN', '离线快照只能查询或预检，不用于正式下发。')
    if args.command == 'schemas':
        return {'ok': True, 'mode': 'local-schema', 'data': Registry(args.schema_dir).summary()}
    if args.command == 'execution-status':
        config = load_config(args.config)
        return {'ok': True, 'mode': 'local-execution-status', 'data': {
            'writesEnabled': not READ_ONLY_DEPLOYMENT and config.get('writes_enabled') is True,
            'readOnlyDeployment': READ_ONLY_DEPLOYMENT, 'tokenConfigured': bool(config.get('token')),
            'formalFlag': '--execute', 'previewFlag': '--dry-run', 'mqttPublishEnabled': False}}
    if args.command == 'mqtt-event':
        from mqtt_events import parse_event
        data = parse_event(args.topic, read_json(args.file, 'EVENT_INVALID'))
        return {'ok': True, 'mode': 'offline-event-validation', 'dataSource': 'local_file', 'data': data,
                'notice': '离线文件校验，不代表收到现场 MQTT 消息。'}
    offline = bool(args.offline_snapshot)
    source = source if source is not None else (SnapshotPlatform(read_json(args.offline_snapshot, 'SNAPSHOT_INVALID')) if offline else Platform(ApiClient(load_config(args.config))))
    if mutation and args.execute:
        source.client.assert_write_allowed()
        registry = Registry(args.schema_dir)
        if args.command == 'create':
            try: params = json.loads(args.parameters_json)
            except ValueError: raise RobotError('PARAMETERS_INVALID', 'parameters-json 不是有效 JSON。')
            body = create_request_body(args.robot_id, args.task_type, args.name, params, args.priority, registry)
            path = '/api/v1/external/tasks'
            def check():
                if assigned_type or source.client.config.get("voice_dispatch"):
                    if hasattr(source, "invalidate_status"):
                        source.invalidate_status()
                    robot = source.robot(args.robot_id)
                    if assigned_type and (robot.get('id') != args.robot_id or
                                          not available(robot, args.task_type, (assigned_type,))):
                        raise RobotError('ROBOT_UNAVAILABLE','所选机器人状态已变化，未下发。')
                    if (robot.get("workStatus") not in ("IDLE", "CHARGING") or robot.get("currentTaskId")
                            or robot.get("managementStatus") not in ("ONLINE", "ENABLED")):
                        raise RobotError("ROBOT_UNAVAILABLE", "设备未处于可接单的空闲或充电状态，本轮没有下发任务。")
                site = read_json(args.site_config, 'SITE_CONFIGURATION_INVALID') if args.site_config else None
                checked, warnings = create_payload(source, args.robot_id, args.task_type, args.name, params,
                                                   args.priority, registry, site, prior_task_id=prior_task_id)
                return warnings
            submit = source.create
        else:
            segment(args.task_id)
            body = {'action': args.action}
            if args.reason is not None: body['reason'] = args.reason
            path = '/api/v1/external/tasks/' + segment(args.task_id) + '/commands'
            def check():
                if source.client.config.get("voice_dispatch") and hasattr(source, "invalidate_status"):
                    source.invalidate_status()
                checked, current, warnings = control_payload(source, args.task_id, args.action, args.reason)
                if args.action == 'RETRY':
                    robot = source.robot(current.get('robotId'))
                    if (robot.get('managementStatus') == 'DISABLED' or robot.get('onlineStatus') != 'ONLINE'
                            or robot.get('workStatus') == 'MANUAL'
                            or current.get('taskType') not in robot.get('supportedTaskTypes', [])):
                        raise RobotError('ROBOT_UNAVAILABLE', '重试要求设备启用、在线、非手动且支持原任务类型。')
                return warnings
            submit = lambda payload: source.control(args.task_id, payload)
        scope = delivery_scope or delivery_session_scope(source.client.config, os.environ.get(DELIVERY_SESSION_ENV))
        store = ExecutionStore(args.state_dir, command_namespace(source.client))
        try: sent = store.send(args.operation_id, path, body, check, submit, delivery_scope=scope)
        finally: store.close()
        return {'ok': True, 'mode': 'execute', 'dataSource': 'platform_POST' if sent['networkPostSent'] else 'persisted_acceptance',
                'submitted': True, 'operationId': args.operation_id, **sent,
                'notice': '平台已受理；任务是否完成须查询platformTaskId，控制生效须查询控制结果及任务状态。'}
    if args.command == 'list': data = source.list_robots()
    elif args.command == 'refresh-catalog':
        from catalog_service import refresh_catalog
        data = refresh_catalog(source, Registry(args.schema_dir), args.robot_id)
    elif args.command == 'robot': data = source.robot(args.robot_id)
    elif args.command == 'options': data = source.options(args.robot_id, args.task_type.strip().upper(), args.action)
    elif args.command == 'charging': data = charging_query(source, args.robot_id, Registry(args.schema_dir))
    elif args.command == 'task': data = source.task(args.task_id)
    elif args.command == 'command': data = source.command(args.task_id, args.command_id)
    else:
        if args.command == 'create':
            try: params = json.loads(args.parameters_json)
            except ValueError: raise RobotError('PARAMETERS_INVALID', 'parameters-json 不是有效 JSON。')
            site = read_json(args.site_config, 'SITE_CONFIGURATION_INVALID') if args.site_config else None
            body, warnings = create_payload(source, args.robot_id, args.task_type, args.name, params,
                                            args.priority, Registry(args.schema_dir), site, prior_task_id=prior_task_id)
            path = '/api/v1/external/tasks'
        else:
            body, current, warnings = control_payload(source, args.task_id, args.action, args.reason)
            path = '/api/v1/external/tasks/' + segment(args.task_id) + '/commands'
        preview = {'commandId': preview_command_id(args.operation_id, path, body), **body}
        result = {'ok': True, 'mode': 'offline-dry-run' if offline else 'dry-run', 'submitted': False,
                  'dataSource': 'offline_snapshot' if offline else 'live_GET', 'warnings': warnings,
                  'plannedRequest': {'method': 'POST', 'path': path,
                                     'headers': {'Content-Type': 'application/json', 'Idempotency-Key': preview['commandId']},
                                     'body': preview},
                  'notice': '仅预检，未下发任务或控制命令。预览 commandId 不是已发送记录。' +
                            ('离线快照不代表当前机器人状态。' if offline else '')}
        if args.command == 'control': result['observedTaskStatus'] = current.get('status')
        return result
    result = {'ok': True, 'mode': 'offline-query' if offline else 'query',
              'dataSource': 'offline_snapshot' if offline else 'live_GET', 'data': data}
    if args.command == 'refresh-catalog':
        result['notice'] = ('本次按当前授权范围重新查询目录，不持久缓存或修改 Skill；部分失败须检查 data.complete。'
                            '目录获取成功不代表现场可执行，正式执行仍重新查询相应目录。')
    if args.command == 'task':
        result['outcome'] = task_outcome(data)
        result['handoffPending'] = result['outcome'] == 'HANDOFF_PENDING'
        if result['handoffPending']:
            result['notice'] = '平台配送任务已标记 COMPLETED，仍需完成取货确认；请保留交接操作并依据最新 allowedActions。'
        elif data.get('taskType') in ('DOOR_OPEN', 'DOOR_CLOSE'):
            result['notice'] = '独立舱门任务的 COMPLETED 仅表示指令已被接受，不证明舱门物理到位或物品已交接。'
    if args.command == 'options':
        registry = Registry(args.schema_dir)
        typ = args.task_type.strip().upper()
        robot_type = source.robot(args.robot_id).get('type')
        action = args.action.strip().upper() if args.action else ('EXECUTE_PROGRAM' if typ == 'CLEANING' else None)
        result['labels'] = {'taskType': {'code': typ, 'label': registry.task_label(typ, robot_type)},
                            'action': {'code': action, 'label': registry.action_label(typ, action)} if action else None,
                            'operations': [{'code': item.get('id'), 'label': registry.operation_label(item.get('id'))}
                                           for item in data.get('operations', []) if isinstance(item, dict)],
                            'namespace': 'external_api_string_codes', 'numericUiAliasesAccepted': False}
        result['labels']['robotType'] = robot_type
        result['labels']['parametersRegistered'] = registry.parameters_registered(typ, robot_type)
    if offline: result['notice'] = '离线演示数据，不代表当前现场状态。'
    return result

def main(argv=None):
    args = parser().parse_args(argv)
    try:
        print(json.dumps(dispatch(args), ensure_ascii=False, allow_nan=False))
        return 0
    except RobotError as error:
        handled = (args.json_errors and error.context.get('source') == 'platform_http'
                   and error.context.get('status') in (400, 401, 403, 404, 409, 422)
                   and error.context.get('acceptance') != 'UNKNOWN')
        result = {'ok': False, 'submitted': error.context.get('submitted', False), 'error': error.as_dict()}
        if handled: result['handledHttpBusinessError'] = True
        print(json.dumps(result, ensure_ascii=False), file=sys.stdout if handled else sys.stderr)
        return 0 if handled else 2
    except (ValueError, OSError, TypeError, KeyError, AttributeError, sqlite3.Error) as error:
        print(json.dumps({'ok': False, 'submitted': False, 'error': {'code': 'LOCAL_ERROR',
                         'message': '本地配置、快照或输入处理失败。', 'type': type(error).__name__}}, ensure_ascii=False), file=sys.stderr)
        return 2

if __name__ == '__main__': sys.exit(main())
