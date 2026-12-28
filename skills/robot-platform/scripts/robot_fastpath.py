"""One fact extraction followed by existing robot client calls and final text.

Unsupported requests return to the original Agent before any POST. Point names
are resolved from live, invocation-scoped directories, never from Skill prose.
"""
import contextlib
import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from api_client import ApiClient, Platform, RobotError
from execution_store import delivery_session_scope, session_delivery
from schema_registry import Registry, SEMANTIC_ROUTES
from task_service import DEFAULT_STATE
import robot_cli
import robot_intent
from robot_intent import _normal, _numbered_name_parts, _numbered_robot_key
import robot_reply
import voice_assignment
from airport_service import BAGGAGE_ABANDONED, observe_baggage_result, service_plan

ACTION_NAMES = {'call':'呼叫', 'delivery':'配送', 'tray_transfer':'顶升转运', 'charge':'充电',
    'clean':'清扫', 'supply':'补给', 'return_home':'一键返航', 'return_to_point':'返回返航点',
    'start_schedule':'启动已有定时任务', 'move':'移动', 'pickup':'取货', 'dropoff':'卸货',
    'grab':'抓取行李框', 'grab_transfer':'抓取并转运行李框',
    'door_open':'打开舱门', 'door_close':'关闭舱门',
    'PAUSE':'暂停', 'RESUME':'恢复', 'CANCEL':'取消', 'RETRY':'重试',
    'OPEN_LOADING':'开舱上货', 'CONFIRM_LOADING':'确认上货',
    'OPEN_UNLOADING':'开舱取货', 'CONFIRM_UNLOADING':'确认取货'}


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))


class Fallback(Exception):
    pass


class Clarify(Exception):
    def __init__(self, title, message, *, matching_ids=()):
        self.title, self.message = title, message
        self.matching_ids = matching_ids


class DeliveryPointQuestion(Clarify):
    def __init__(self, question, slot, robot, catalog):
        super().__init__(question.title, question.message)
        self.slot = slot
        self.robot_id = robot['id']
        self.robot_name = robot.get('name') or self.robot_id
        self.names = [item['name'] for item in catalog.get('options', [])
                      if isinstance(item, dict) and isinstance(item.get('name'), str)]
        self.choices = [item[key] for item in catalog.get('options', []) if isinstance(item, dict)
                        for key in ('name', 'id') if isinstance(item.get(key), str)]


class InvocationPlatform:
    """GET memoization is scoped to this invocation and exact directory branch."""
    def __init__(self, source):
        self.source = source
        self.client = getattr(source, 'client', None)
        self.cache = {}
        self.get_calls = 0

    def _get(self, key, call):
        if key not in self.cache:
            self.cache[key] = call()
            self.get_calls += 1
        return copy.deepcopy(self.cache[key])

    def list_robots(self):
        return self._get(('list',), self.source.list_robots)

    def robot(self, robot_id):
        return self._get(('robot', robot_id), lambda: self.source.robot(robot_id))

    def options(self, robot_id, task_type, action=None):
        action = action.strip().upper() if isinstance(action, str) else None
        if task_type == 'CLEANING':
            action = action or 'EXECUTE_PROGRAM'
        return self._get(('options', robot_id, task_type, action),
                         lambda: self.source.options(robot_id, task_type, action=action))

    def task(self, task_id):
        return self._get(('task', task_id), lambda: self.source.task(task_id))

    def command(self, task_id, command_id):
        return self._get(('command', task_id, command_id), lambda: self.source.command(task_id, command_id))

    def invalidate_status(self):
        self.cache = {key:value for key,value in self.cache.items() if key[0] == 'options'}

    def create(self, payload):
        try:
            return self.source.create(payload)
        finally:
            self.invalidate_status()

    def control(self, task_id, payload):
        try:
            return self.source.control(task_id, payload)
        finally:
            self.invalidate_status()


class Journal:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self.folder / 'fast.sqlite3'
        if path.is_symlink():
            raise RobotError('STATE_INVALID', '快速入口记录文件不能是符号链接。')
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        if os.name == 'posix':
            os.chmod(path, 0o600)
        self.db = sqlite3.connect(str(path), timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('CREATE TABLE IF NOT EXISTS robot_fast_sessions (session TEXT PRIMARY KEY, context TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS robot_fast_turns (session TEXT NOT NULL, turn TEXT NOT NULL, input_hash TEXT NOT NULL, prepared TEXT, result TEXT, PRIMARY KEY(session,turn))')
        self.db.commit()

    def close(self):
        self.db.close()

    def context(self, session, value=None):
        if value is not None:
            self.db.execute('INSERT OR REPLACE INTO robot_fast_sessions VALUES (?,?)', (session, encoded(value)))
            self.db.commit()
            return value
        row = self.db.execute('SELECT context FROM robot_fast_sessions WHERE session=?', (session,)).fetchone()
        return json.loads(row['context']) if row else {}

    def turn(self, session, turn):
        return self.db.execute('SELECT * FROM robot_fast_turns WHERE session=? AND turn=?', (session, turn)).fetchone()

    def unfinished(self, session, exclude_turn):
        return self.db.execute('SELECT * FROM robot_fast_turns WHERE session=? AND turn!=? AND result IS NULL ORDER BY rowid',
                               (session, exclude_turn)).fetchall()

    def prepare(self, session, turn, text, prepared, *, result=None, context=None):
        with self.db:
            self.db.execute('INSERT INTO robot_fast_turns VALUES (?,?,?,?,?)',
                            (session, turn, digest(text), encoded(prepared),
                             encoded(result) if result is not None else None))
            if context is not None:
                self.db.execute('INSERT OR REPLACE INTO robot_fast_sessions VALUES (?,?)',
                                (session, encoded(context)))

    def finish(self, session, turn, result, *, context=None, related_turns=()):
        # The answer, UNKNOWN guard and completed recovery origins are one
        # durable change. A crash cannot leave a saved UNKNOWN answer unguarded.
        with self.db:
            for target in set([turn, *related_turns]):
                self.db.execute('UPDATE robot_fast_turns SET result=? WHERE session=? AND turn=?',
                                (encoded(result), session, target))
            if context is not None:
                self.db.execute('INSERT OR REPLACE INTO robot_fast_sessions VALUES (?,?)', (session, encoded(context)))


@contextlib.contextmanager
def session_guard(folder, key):
    path = Path(folder) / ('fast-lock-' + key)
    with path.open('a+b') as handle:
        if os.name == 'posix':
            import fcntl
            os.chmod(path, 0o600)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RobotError('SESSION_BUSY', '本会话上一轮机器人操作仍在处理中，请稍候；没有重复提交。') from None
        try:
            yield
        finally:
            if os.name == 'posix':
                fcntl.flock(handle, fcntl.LOCK_UN)


def resolve_robot(source, name):
    if not name:
        raise Clarify('机器人操作需要补充信息', '请说明要操作哪台机器人。')
    robots = source.list_robots()
    if not isinstance(robots, list) or any(not isinstance(r, dict) or not isinstance(r.get('id'), str) for r in robots):
        raise RobotError('INVALID_RESPONSE', '授权机器人列表格式无效。')
    exact = [r for r in robots if r['id'] == name or _normal(r.get('name') or '') == _normal(name)]
    alias = _numbered_robot_key(name)
    if not exact and alias is not None:
        exact = [r for r in robots if isinstance(r.get('name'), str)
                 and _numbered_robot_key(r['name']) == alias]
    if not exact and alias is None:
        alias_type = {'行李机器人':'BAGGAGE_TRANSPORT','行李':'BAGGAGE_TRANSPORT','t300':'BAGGAGE_TRANSPORT',
                      '行你机器人':'BAGGAGE_TRANSPORT','行疑机器人':'BAGGAGE_TRANSPORT',
                      '转运机器人':'TRAY_TRANSPORT','转运':'TRAY_TRANSPORT','复合机器人':'COMPOSITE','复合':'COMPOSITE',
                      '清扫机器人':'CLEANING','清洁机器人':'CLEANING','清理机器人':'CLEANING','保洁机器人':'CLEANING','清理':'CLEANING','保洁':'CLEANING',
                      '配送机器人':'DELIVERY'}
        typ = alias_type.get(_normal(name))
        if typ:
            exact = [r for r in robots if r.get('type') == typ]
        elif '室内' in name or 'cc1' in name.casefold():
            exact = [r for r in robots if r.get('type') == 'CLEANING' and ('室内' in (r.get('name') or '') or 'cc1' in (r.get('name') or '').casefold() or 'cc1' in r['id'].casefold())]
        elif '室外' in name or 'mt1' in name.casefold():
            exact = [r for r in robots if r.get('type') == 'CLEANING' and ('室外' in (r.get('name') or '') or 'mt1' in (r.get('name') or '').casefold() or 'mt1' in r['id'].casefold())]
    if len(exact) != 1:
        if exact:
            raise Clarify('机器人名称需要确认', '匹配到多台机器人：' + '、'.join(r.get('name') or r['id'] for r in exact) + '。请说明具体哪台。',
                          matching_ids=tuple(r['id'] for r in exact))
        raise Clarify('机器人名称需要确认', '当前授权列表没有唯一匹配“' + name + '”的机器人，请核对名称。')
    robot = exact[0]
    return source.robot(robot['id'])


def _matching_capabilities(platform, text):
    """Use the current list once, and share it with subsequent resolution in this turn."""
    numbered = {_numbered_robot_key(match.group()) for match in
                re.finditer(robot_intent._DELIVERY_NAME, text)}
    numbered.discard(None)
    rows = []
    for item in platform.list_robots():
        name = item.get('name') if isinstance(item, dict) else None
        if not isinstance(name, str) or not name:
            continue
        number = _numbered_robot_key(name)
        mentioned = number in numbered if number and number[0] == '配送机器人' else name in text
        if not mentioned:
            continue
        types = item.get('supportedTaskTypes')
        if isinstance(types, list) and all(isinstance(typ, str) for typ in types):
            rows.append({'name': name[:128], 'type': item.get('type'),
                         'supportedTaskTypes': [typ[:64] for typ in types[:24]]})
    return rows[:8]


def _option_alias_key(value):
    """Known point labels only, within the directory used for this operation."""
    normalized = _normal(value)
    if normalized in ('取餐点', '取餐口'):
        return 'meal-pickup', ''
    match = re.fullmatch(r'(?:[待代带戴][命名民](?:点|处|店)|daiming?dian)([0-9]*)', normalized)
    if match:
        return 'standby-place', match.group(1)
    match = re.fullmatch(r'(托运|迎宾|安检)(?:点|处)([0-9]*)', normalized)
    if match:
        return match.group(1), match.group(2)
    return _numbered_name_parts(value, r'(?:登机口|配送点)')


def resolve_option(catalog, name, robot_name, *, spoken_meal_pickup=False):
    items = [v for v in catalog.get('options', []) if isinstance(v, dict) and isinstance(v.get('id'), str)]
    names = list(dict.fromkeys(v['name'] if isinstance(v.get('name'), str) and v['name'] else v['id']
                               for v in items))
    choices = ('当前可选：' + '、'.join(names) + '。') if names else '当前目录未列出可选项。'
    if not name:
        raise Clarify(robot_name + '需要补充目标', '请说明具体目标或方案。' + choices)
    normalized = _normal(name)
    match_names = {normalized}
    spoken_meal = spoken_meal_pickup and normalized in ('来取餐点', '来取餐口')
    if spoken_meal:
        # A spoken leading 来 may be part of the real name. Check both
        # interpretations together before selecting a point, by unique ID.
        match_names.update(('取餐点', '取餐口'))
    exact = [v for v in items if v['id'] == name
             or isinstance(v.get('name'), str) and _normal(v['name']) in match_names]
    # Other lookups preserve exact-name precedence. Aliases are always
    # limited to this robot's live task/action directory.
    if not exact:
        alias = _option_alias_key(name)
        if alias is not None:
            exact = [v for v in items if isinstance(v.get('name'), str)
                     and _option_alias_key(v['name']) == alias]
    by_id = {v['id']:v for v in exact}
    if len(by_id) != 1:
        if by_id:
            detail = '当前目录中“' + name + '”对应多个点位'
            if spoken_meal:
                matched = dict.fromkeys(v['name'] if isinstance(v.get('name'), str) else v['id'] for v in exact)
                detail += '（' + '、'.join(matched) + '）'
            raise Clarify(robot_name + '目标名称需要确认', detail + '，请提供具体点位编号。')
        raise Clarify(robot_name + '目标需要确认', '当前对应目录中没有“' + name + '”。' + choices)
    item = next(iter(by_id.values()))
    return item['id'], item.get('name') or item['id']


def _delivery_point(catalog, value, robot, slot):
    label = robot.get('name') or '机器人'
    try:
        return resolve_option(catalog, value, label, spoken_meal_pickup=slot == 'pickup')
    except Clarify as question:
        # Preserve a literal site name first, including names ending in a verb.
        # A unique live pickup can also be followed by a spoken cargo phrase.
        if value and question.title == label + '目标需要确认':
            pickup = re.fullmatch(r'(.+?)取(?:东西|物品|货物|件|货|餐)', value) if slot == 'pickup' else None
            if pickup:
                try:
                    return resolve_option(catalog, pickup[1], label, spoken_meal_pickup=True)
                except Clarify:
                    pass
            if '升机口' in value:
                try:
                    _, suggestion = resolve_option(catalog, value.replace('升机口', '登机口'), label)
                except Clarify:
                    pass
                else:
                    question.message = '听到“' + value + '”。您指的是“' + suggestion + '”吗？'
        raise DeliveryPointQuestion(question, slot, robot, catalog) from question


def _point_reply(pending, text):
    """Only a whole catalogue name or numbered alias can fill a requested slot."""
    if not isinstance(text, str) or len(text) > 256:
        return None
    spoken = re.sub(r'^(?:我说的是|是)', '', text.strip().rstrip('。！!')).strip()
    if not spoken or not re.fullmatch(r'[\w#· -]+', spoken):
        return None
    key = _option_alias_key(spoken)
    if any(_normal(spoken) == _normal(option) or key is not None and key == _option_alias_key(option)
           for option in pending['choices']):
        return spoken
    return None


def _route(robot, operation):
    action = operation.get('action')
    if action == 'charge':
        choices = [t for t in ('CLEANING','RECHARGE') if t in robot.get('supportedTaskTypes', [])]
        if len(choices) != 1:
            raise Clarify(robot.get('name') + '充电路径需要确认', '当前未公布唯一的外部充电路径，请先查询该机器人的充电能力。')
        return choices[0], 'CHARGE' if choices[0] == 'CLEANING' else None
    if action not in SEMANTIC_ROUTES:
        raise Fallback()
    typ, branch = SEMANTIC_ROUTES[action]
    if operation.get('task_type') and operation['task_type'] != typ:
        raise Fallback()
    return typ, branch


def _count(value, robot_name):
    if value is None:
        raise Clarify(robot_name + '抓取需要补充数量', '这次需要抓取几个行李框？')
    if type(value) is not int or not 1 <= value <= 100:
        raise RobotError('PARAMETERS_INVALID', '抓取数量必须是1至100的整数。')
    return value


def _prepare_create(op, robot, source, mode, operation_id, folder):
    name = robot.get('name') or '机器人'
    action = op.get('action')
    typ, branch = _route(robot, op)
    onsite = action == 'start_schedule' or action in ('charge', 'supply') and bool(op.get('target'))
    site_config = source.client.config.get('site_config') if onsite else None
    if onsite and not site_config:
        raise RobotError('SITE_CONFIGURATION_REQUIRED', '请先登记该机器人和动作的现场许可表。')
    if typ not in robot.get('supportedTaskTypes', []):
        published = robot.get('supportedTaskTypes') or []
        if robot.get('type') == 'DELIVERY' and action == 'move' and 'CALL' in published:
            raise Clarify(name + '操作需要确认', '是要它空车前往一个点位，还是从上货点配送物品到目的地？')
        raise RobotError('CAPABILITY_NOT_SUPPORTED', name + '当前未公布' + Registry().task_label(typ, robot.get('type'))
                         + '（' + typ + '）。', selectedAction=action, requestedTaskType=typ,
                         supportedTaskTypes=published)
    cat = source.options(robot['id'], typ, action=branch)
    target = lambda value: resolve_option(cat, value, name)
    delivery_fields = ('delivery_mode', 'loading_phone', 'unloading_phone')
    if any(op.get(key) is not None for key in delivery_fields) and not (
            action == 'delivery' and robot.get('type') == 'DELIVERY'):
        raise Fallback()
    if action == 'delivery' and robot.get('type') == 'DELIVERY':
        if op.get('count') is not None or op.get('steps') is not None:
            raise Fallback()
        if op.get('target') and op.get('destination') and op['target'] != op['destination']:
            raise Fallback()
        delivery_mode = op.get('delivery_mode') or 'REMOTE'
        if delivery_mode not in ('REMOTE', 'ONSITE'):
            raise RobotError('PARAMETERS_INVALID', '配送模式必须为 REMOTE 或 ONSITE。')
        if delivery_mode == 'ONSITE' and (op.get('pickup') or op.get('loading_phone')):
            raise RobotError('PARAMETERS_INVALID', '现场装货不接受上货点或上货手机号，请核对配送模式。')
        destination = op.get('destination') or op.get('target')
        missing = []
        if delivery_mode == 'REMOTE' and not op.get('pickup'):
            missing.append('上货点')
        if not destination:
            missing.append('取货点')
        if missing:
            question = Clarify(name + '配送需要补充信息', '请提供' + '、'.join(missing) + '。')
            if len(missing) == 1:
                slot = 'pickup' if destination else 'destination'
                raise DeliveryPointQuestion(question, slot, robot, cat)
            raise question
        last, last_name = _delivery_point(cat, destination, robot, 'destination')
        params = {'deliveryMode':delivery_mode, 'destinationPointId':last}
        if op.get('unloading_phone') is not None:
            params['unloadingCode'] = op['unloading_phone']
        if delivery_mode == 'REMOTE':
            first, first_name = _delivery_point(cat, op['pickup'], robot, 'pickup')
            if first == last:
                raise Clarify(name + '配送目标需要确认', '取货和送达匹配到同一处，请提供两个不同的点位。')
            params['pickupPointId'] = first
            if op.get('loading_phone') is not None:
                params['loadingCode'] = op['loading_phone']
            text = name + '从' + first_name + '配送到' + last_name
        else:
            text = name + '现场装货后配送到' + last_name
    elif action in ('door_open', 'door_close'):
        if any(op.get(key) is not None for key in ('target','pickup','destination','count','steps')):
            raise Fallback()
        params = {}
        text = name + ACTION_NAMES[action]
    elif action in ('call','delivery'):
        if op.get('pickup') or op.get('steps') or op.get('count') is not None:
            raise Fallback()
        value = op.get('target') or op.get('destination')
        if action == 'call' and robot.get('type') == 'DELIVERY':
            point, label = _delivery_point(cat, value, robot, 'target')
        else:
            point, label = target(value)
        params = {'targetPointId':point}
        text = ('呼叫' + name if action == 'call' else name + '配送') + '到' + label
    elif action == 'tray_transfer':
        first, first_name = target(op.get('pickup'))
        last, last_name = target(op.get('destination') or op.get('target'))
        params = {'pickupPointId':first, 'destinationPointId':last}
        text = name + '从' + first_name + '顶升转运到' + last_name
    elif action == 'clean':
        point, label = target(op.get('target'))
        params = {'action':'EXECUTE_PROGRAM','programId':point}
        text = name + '执行“' + label + '”清扫任务'
    elif action == 'start_schedule':
        if not op.get('target'):
            raise Clarify(name + '清扫计划需要确认', '请提供已经登记的现场清扫计划编号。')
        params = {'action': branch, 'scheduleId': op['target']}
        text = name + '启动已有清扫计划'
    elif action in ('charge','supply','return_home'):
        params = {'action':branch} if typ == 'CLEANING' else {}
        if onsite:
            if typ != 'CLEANING':
                raise RobotError('CAPABILITY_NOT_SUPPORTED', '该回充动作仅支持平台设定的返充位置。')
            params['targetPointId'] = op['target']
        text = name + ('回充' if typ == 'RECHARGE' else ACTION_NAMES[action])
    elif action == 'return_to_point':
        point, label = target(op.get('target'))
        params = {'action':branch,'targetPointId':point}
        text = name + '返回“' + label + '”返航点'
    elif action in ('move','pickup','dropoff'):
        if robot.get('type') != 'TRAY_TRANSPORT':
            raise Fallback()
        steps, labels = [], []
        for step in op.get('steps') or [{'target':op.get('target') or op.get('destination'), 'action':action}]:
            point, label = target(step.get('target'))
            operation = {'move':'MOVE','pickup':'PICKUP','dropoff':'DROPOFF'}.get(step.get('action') or action)
            if operation is None:
                raise Fallback()
            steps.append({'siteId':point,'operation':operation})
            labels.append('到' + label + ACTION_NAMES[step.get('action') or action])
        params = {'steps':steps}
        text = name + '依次' + '、'.join(labels)
    elif action in ('grab','grab_transfer'):
        if robot.get('type') != 'COMPOSITE':
            raise Fallback()
        if action == 'grab_transfer' and op.get('steps'):
            raise Fallback()
        steps, labels = [], []
        for step in op.get('steps') or [{'target':op.get('target') or op.get('destination'), 'count':op.get('count')}]:
            point, label = target(step.get('target'))
            count = _count(step.get('count'), name)
            steps.append({'destinationId':point,'loadIndex':count})
            labels.append('在' + label + ('抓取并转运' if action == 'grab_transfer' else '抓取') + str(count) + '个行李框')
        params = {'actions':steps} if action == 'grab' else steps[0]
        text = name + '、再'.join(labels)
    else:
        raise Fallback()
    # The live task list is discovery data, not a new parameter contract.
    # Check the selected device's registered schema before any batch can POST.
    Registry().select(typ, params, robot_type=robot.get('type'))
    priority = 50 if op.get('priority') is None else op['priority']
    argv = ['create','--robot-id',robot['id'],'--task-type',typ,'--name',text,
            '--parameters-json',encoded(params),'--priority',str(priority),
            '--operation-id',operation_id,'--state-dir',str(folder),
            '--execute' if mode == 'execute' else '--dry-run']
    if site_config:
        argv += ['--site-config', site_config]
    return {'op':op,'robot':robot,'task_text':text,'argv':argv,'mutation':True}


def _restore_delivery_reference(context, folder, platform, scope):
    if not context.get('delivery_task'):
        reference = session_delivery(folder, platform.client, scope)
        if reference:
            if not reference['robot_id']:
                reference['robot_id'] = platform.task(reference['task_id']).get('robotId')
            context['delivery_task'] = reference


def _delivery_progress(context, folder, platform, scope, task_id):
    _restore_delivery_reference(context, folder, platform, scope)
    reference = context.get('delivery_task') or {}
    if not task_id or reference.get('task_id') != task_id:
        raise Clarify('配送任务需要确认', '请说明要查询哪台机器人或哪笔配送任务。')
    plan = _delivery_followup_plan((None, 'STATUS'), platform, context)
    if not plan or plan['operations'][0]['task_id'] != task_id:
        raise Clarify('配送任务需要确认', '未能核对本次接待的原配送单，请说明任务编号。')
    task = platform.task(task_id)
    robot = platform.robot(reference['robot_id'])
    if task.get('platformTaskId') != task_id or robot.get('id') != task.get('robotId'):
        raise RobotError('INVALID_RESPONSE', '平台返回的设备或任务编号不匹配，暂时无法核实进度。')
    return robot_reply.delivery_progress(robot, task)


def _delivery_followup_plan(followup, source, context):
    name, action = followup
    previous = context.get('delivery_task') or context.get('last_task') or {}
    current = context.get('current') or {}
    if not name and current.get('robots'):
        raise Clarify('配送任务需要确认', '请说明是哪台配送机器人或提供任务编号。')

    if name:
        robot = resolve_robot(source, name)
    elif previous.get('robot_id') and previous.get('task_id'):
        robot = resolve_robot(source, previous['robot_id'])
    elif action == 'STATUS':
        return None
    else:
        raise Clarify('配送任务需要确认', '请说明是哪台配送机器人或提供任务编号。')

    if not name and current.get('robot') not in (None, robot.get('name')):
        raise Clarify('配送任务需要确认', '请说明是哪台配送机器人或提供任务编号。')
    if robot.get('type') != 'DELIVERY':
        if not name and action == 'STATUS':
            return None
        raise Clarify('配送任务需要确认', '请说明是哪台配送机器人或提供配送任务编号。')

    active = robot.get('currentTaskId')
    last = previous.get('task_id') if previous.get('robot_id') == robot['id'] else None
    if last and active and last != active:
        other = source.task(active)
        if (not context.get('delivery_task') or other.get('robotId') != robot['id']
                or other.get('taskType') not in ('DOOR_OPEN', 'DOOR_CLOSE')):
            raise Clarify('配送任务需要确认', '机器人当前任务已变化，请提供要继续的配送任务编号。')
        active = None
    # A named device explicitly selects its current task. A bare follow-up
    # can only use the delivery task already bound to this conversation.
    task_id = (active or last) if name else last
    if not task_id:
        raise Clarify('配送任务需要确认', '未找到这台机器人可衔接的配送任务，请提供任务编号。')
    task = source.task(task_id)
    if task.get('taskType') != 'DELIVERY' or task.get('robotId') != robot['id']:
        if action == 'STATUS':
            return None
        raise Clarify('配送任务需要确认', '所选机器人当前没有匹配的配送任务，请核对任务编号。')
    op = {'kind': 'task', 'task_id': task_id, 'robot': robot['id']}
    if action == 'STATUS':
        op['fields'] = ['progress', 'failure', 'allowed_actions']
        return {'supported': True, 'mode': 'query', 'operations': [op]}

    allowed = task.get('allowedActions')
    if not isinstance(allowed, list):
        raise RobotError('INVALID_RESPONSE', '任务未返回当前可用控制动作。')
    if not allowed and task.get('status') in ('COMPLETED', 'FAILED', 'DISPATCH_FAILED', 'CANCELLED', 'TIMEOUT'):
        status = robot_reply.TASK_STATUS[task['status']]
        raise Clarify('配送任务已结束', '平台显示原配送任务' + status + '，当前未开放'
                      + ACTION_NAMES[action] + '。本轮没有下发该命令。')
    if action not in allowed:
        if action == 'OPEN_UNLOADING' and 'CONFIRM_UNLOADING' in allowed:
            raise Clarify('配送单已进入取货确认阶段', '本轮没有重复开舱。取走货物后可说“确认取货”。')
        if action == 'CONFIRM_LOADING' and 'OPEN_LOADING' in allowed:
            raise Clarify('配送交接暂不能执行',
                          '已收到您放好货物的说明。平台仍在开舱上货阶段，尚未允许确认上货。'
                          '本轮没有再开舱或下发新配送，请核实原任务的上货状态。')
        next_actions = '、'.join(ACTION_NAMES[item] for item in allowed
                                if item in robot_intent.DELIVERY_CONTROL_ACTIONS)
        message = '当前配送阶段不能' + ACTION_NAMES[action] + '。'
        if next_actions:
            message += '当前可操作：' + next_actions + '。'
        raise Clarify('配送交接暂不能执行', message)
    op.update(kind='control', action=action)
    return {'supported': True, 'mode': 'execute', 'operations': [op]}


def prepare_operations(plan, source, operation_base, folder, context, original=''):
    """Resolve every operation before any write; unsupported batches fall back."""
    result = []
    for index, op in enumerate(plan['operations']):
        kind = op['kind']
        robot = None
        if op.get('robot'):
            robot = resolve_robot(source, op['robot'])
        if kind in ('robot','options','charging','create') and robot is None:
            raise Clarify('机器人操作需要补充信息', '请说明具体哪台机器人。')
        if kind == 'create':
            result.append(_prepare_create(op, robot, source, plan['mode'], operation_base + ':' + str(index), folder))
            continue
        if kind in ('task','command','control'):
            task_id = op.get('task_id')
            if not task_id and robot:
                task_id = robot.get('currentTaskId')
            if not task_id and context.get('last_task'):
                previous = context['last_task']
                if not robot or previous.get('robot_id') == robot['id']:
                    task_id = previous.get('task_id')
            if not task_id:
                raise Clarify('任务操作需要补充信息', '请提供要查询或控制的任务编号，或说明具体机器人。')
            task = source.task(task_id)
            if robot and task.get('robotId') != robot['id']:
                raise Clarify('机器人与任务需要确认', '这个任务编号不属于所指定的机器人，请核对机器人或任务编号。')
            if not robot and isinstance(task.get('robotId'), str):
                robot = resolve_robot(source, task['robotId'])
            if kind == 'control':
                if op.get('action') not in robot_cli.ACTIONS:
                    raise Fallback()
                if (op['action'] == 'RETRY' and plan['mode'] == 'execute'
                        and not re.search(r'(?:已|已经)(?:核对|核实|检查|确认)(?:过)?现场|现场(?:已经|已)(?:核对|核实|检查|确认)', original)):
                    raise Clarify('重试前需要核对现场', '重试会重做原任务。请核实已完成动作、载荷和货物状态，再明确要求重试。')
                argv = ['control','--task-id',task_id,'--action',op['action'],
                        '--operation-id',operation_base + ':' + str(index),'--state-dir',str(folder),
                        '--execute' if plan['mode'] == 'execute' else '--dry-run']
                if op.get('reason'):
                    argv += ['--reason',op['reason']]
                name = (robot or {}).get('name') or '机器人'
                task_name = task.get('name') or (Registry().task_label(task.get('taskType'), (robot or {}).get('type')) + '任务')
                result.append({'op':op,'robot':robot,'task_text':name + ACTION_NAMES[op['action']] + '“' + task_name + '”',
                               'argv':argv,'mutation':True,'task_id':task_id,'previous_task':task})
                continue
            if kind == 'command' and not op.get('command_id'):
                raise Clarify('控制结果查询需要补充信息', '请提供真实的控制命令编号，不能用创建命令编号代替。')
            argv = [kind,'--task-id',task_id]
            if kind == 'command':
                argv += ['--command-id',op['command_id']]
        elif kind in ('list','refresh'):
            argv = ['list' if kind == 'list' else 'refresh-catalog']
            if kind == 'refresh' and robot:
                argv += ['--robot-id',robot['id']]
        elif kind == 'capabilities' and robot is None:
            argv = ['refresh-catalog']
        elif kind in ('robot','capabilities','charging'):
            argv = ['charging' if kind == 'charging' else 'robot','--robot-id',robot['id']]
        elif kind == 'options':
            typ = op.get('task_type')
            action = op.get('action')
            # A device can expose different point catalogues for calling,
            # delivery, lifting, cleaning, etc. A generic point question must
            # read each published branch, rather than guess a cleaning route
            # or hand a well-defined read-only request to another executor.
            if not typ and not action:
                argv = ['refresh-catalog','--robot-id',robot['id']]
                result.append({'op':op,'robot':robot,'argv':argv,'mutation':False})
                continue
            if not typ:
                if action:
                    semantic = action if action in SEMANTIC_ROUTES or action == 'charge' else {
                        'EXECUTE_PROGRAM':'clean','CHARGE':'charge','SUPPLY':'supply','RETURN_HOME':'return_home',
                        'RETURN_TO_POINT':'return_to_point','START_SCHEDULE':'start_schedule'}.get(action)
                    if not semantic:
                        raise Fallback()
                    typ, action = _route(robot, {'action':semantic})
            elif typ == 'CLEANING' and action:
                action = SEMANTIC_ROUTES.get(action, ('', action))[1] or action
                if action == 'charge': action = 'CHARGE'
            supported = robot.get('supportedTaskTypes')
            if not isinstance(supported,list) or any(not isinstance(value,str) for value in supported):
                raise RobotError('INVALID_RESPONSE', '设备未返回有效的支持任务类型列表。')
            if typ not in supported:
                label = Registry().task_label(typ,robot.get('type'))
                raise RobotError('CAPABILITY_NOT_SUPPORTED',
                    (robot.get('name') or '该机器人') + '当前公布的能力不包含' + label + '，未查询不支持的任务目录。')
            if typ != 'CLEANING': action = None
            argv = ['options','--robot-id',robot['id'],'--task-type',typ]
            if action:
                argv += ['--action',action]
        else:
            raise Fallback()
        result.append({'op':op,'robot':robot,'argv':argv,'mutation':False})
    return result


def _temporary_read_error(error):
    return error.code == 'NETWORK_ERROR' or error.context.get('status') in (429, 500, 502, 503, 504)


def _retry_name_answer(name, error):
    status = error.context.get('status')
    reason = '（HTTP ' + str(status) + '）' if status else ''
    return '平台查询暂时不可用' + reason + '\n本轮未下发。请再说一次“' + name + '”以继续刚才的请求。'


def _fallback(text, context):
    summary = {key:context[key] for key in ('pending','current','last_task','uncertain') if context.get(key)}
    if not summary:
        return {'handled':False}
    return {'handled':False,'fallback_request':'当前用户请求（完整原文）：\n' + text +
            '\n本会话机器人上下文（只用于指代，不代表新的执行授权）：\n' + encoded(summary)}


def _final(answer, result_type, **extra):
    return {'handled':True,'answer':answer,'result_type':result_type,
            'final_text':True,'postprocess_by_model':False,**extra}


def _recovery_requested(text):
    return re.fullmatch(r'(?:请)?恢复刚才未确认的提交[。！!]?', text.strip()) is not None


def _executable(entry):
    return (isinstance(entry,dict) and entry.get('mutation') is True
            and isinstance(entry.get('argv'),list) and '--execute' in entry['argv'])


def _operation_id(entry):
    argv = entry.get('argv') or []
    try:
        value = argv[argv.index('--operation-id')+1]
        return value if isinstance(value,str) and value else None
    except (ValueError,IndexError):
        return None


def _recovery_prepared(uncertain):
    """Recover only the complete, durably prepared batch, without re-planning."""
    entry = uncertain.get('prepared_entry')
    if (not _executable(entry)
            or not isinstance(entry.get('op'),dict)
            or entry['op'].get('kind') not in ('create','control')
            or not all(isinstance(value,str) for value in entry['argv'])
            or not isinstance(entry.get('task_text'),str)
            or not isinstance(uncertain.get('operation_id'),str)):
        return None
    argv = entry['argv']
    if '--dry-run' in argv or argv != uncertain.get('argv') or _operation_id(entry) != uncertain['operation_id']:
        return None
    prepared = uncertain.get('prepared', [entry])
    if (not isinstance(prepared,list) or not prepared or entry not in prepared
            or any(not isinstance(item,dict) or not isinstance(item.get('op'),dict)
                   or not isinstance(item.get('argv'),list) or not item['argv']
                   or not all(isinstance(value,str) for value in item['argv'])
                   or type(item.get('mutation')) is not bool
                   or (_executable(item) and (not _operation_id(item) or '--dry-run' in item['argv']))
                   for item in prepared)):
        return None
    return copy.deepcopy(prepared)


def _command_record(folder, operation_id):
    """Read only real command records, including unresolved later batch items."""
    path = Path(folder) / 'commands.sqlite3'
    if not path.exists():
        return None
    if path.is_symlink():
        raise OSError('Command journal cannot be a symbolic link')
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute('SELECT command_id,state FROM commands WHERE operation_id=?',(operation_id,)).fetchall()
    if len(rows)>1:
        raise RobotError('STATE_INVALID','原操作的命令记录不唯一，请核对记录。')
    return dict(rows[0]) if rows else None


def _remember_unfinished(journal, session, turn, context, folder):
    batches = []
    for row in journal.unfinished(session,turn):
        prepared = json.loads(row['prepared'])
        if any(_executable(entry) for entry in prepared):
            batches.append((row['turn'],prepared))
    if not batches:
        return
    uncertain = context.get('uncertain')
    if not uncertain:
        origin, prepared = batches[0]
        entry = next(entry for entry in prepared if _executable(entry))
        operation_id = _operation_id(entry)
        command = _command_record(folder,operation_id) or {}
        uncertain = {'prepared':copy.deepcopy(prepared),'prepared_entry':copy.deepcopy(entry),
            'argv':copy.deepcopy(entry['argv']),'operation_id':operation_id,
            'command_id':command.get('command_id'),'robot_id':(entry.get('robot') or {}).get('id'),
            'task_text':entry.get('task_text'),'origin_turn':origin,'origin_turns':[origin],
            'error':{'code':'ACCEPTANCE_UNKNOWN','message':'上一轮已准备的提交尚无完整结果，可能已有部分任务受理。'}}
        context['uncertain'] = uncertain
    saved = _recovery_prepared(uncertain)
    if saved is not None:
        origins = set(uncertain.get('origin_turns') or [])
        origins.update(origin for origin,prepared in batches if prepared == saved)
        uncertain['origin_turns'] = sorted(origins)
    journal.context(session,context)


def _uncertain_result(context, clock):
    uncertain = context['uncertain']
    entry = uncertain.get('prepared_entry') or {}
    error = copy.deepcopy(uncertain.get('error') or {})
    error.update(acceptance='UNKNOWN',submitted=None,commandId=uncertain.get('command_id'),
                 operationId=uncertain.get('operation_id'))
    error.setdefault('code','ACCEPTANCE_UNKNOWN')
    instruction = ('未重新下发。确需沿用原标识恢复时，请说“恢复刚才未确认的提交”。'
                   if _recovery_prepared(uncertain) else
                   '未重新下发。当前缺少完整的原始提交记录，请先核对本轮记录。')
    error['message'] = (error.get('message') or '刚才提交的受理结果仍未确认。') + instruction
    robot = entry.get('robot') or {}
    answer = robot_reply.render_execution(uncertain.get('task_text') or '机器人原任务提交',
        robot.get('name') or '未确定',error=error,clock=clock,
        control_action=(entry.get('op') or {}).get('action') if (entry.get('op') or {}).get('kind')=='control' else None)
    return _final(answer,'execution',ok=False,error=error,
                  records=[{'ok':False,'submitted':None,'error':error}])


def run_prepared(prepared, source, context, clock, delivery_scope):
    answers, records = [], []
    for entry in prepared:
        op, robot = entry['op'], entry.get('robot') or {}
        args = robot_cli.parser().parse_args(['--json-errors', *entry['argv']])
        try:
            prior = context.get('last_task') or {}
            door_context = {}
            if op.get('action') == 'door_open' and prior.get('robot_id') == robot.get('id'):
                door_context['prior_task_id'] = prior.get('task_id')
            if entry.get('assigned_type'):
                door_context['assigned_type'] = entry['assigned_type']
            result = robot_cli.dispatch(args, source=source, delivery_scope=delivery_scope, **door_context)
        except RobotError as exc:
            error = exc.as_dict()
            if entry['mutation'] and error.get('acceptance') == 'UNKNOWN':
                previous = context.get('uncertain') or {}
                origins = previous.get('origin_turns',[]) if _recovery_prepared(previous)==prepared else []
                context['uncertain'] = {'operation_id':error.get('operationId'),
                    'command_id':error.get('commandId'),'robot_id':robot.get('id'),
                    'task_text':entry['task_text'],'argv':entry['argv'],
                    'prepared_entry':copy.deepcopy(entry),'prepared':copy.deepcopy(prepared),
                    'origin_turns':origins,'error':error}
            if entry['mutation'] and error.get('acceptance') in ('UNKNOWN','REJECTED'):
                answer = robot_reply.render_execution(entry['task_text'],robot.get('name') or '未确定',
                    error=error,clock=clock,control_action=op.get('action') if op['kind']=='control' else None)
            else:
                answer = robot_reply.render_error(entry.get('task_text') or ((robot.get('name') or '机器人') + '查询'),
                    error,details=bool(set(op.get('fields', [])) & {'details','id','english'}))
            records.append({'ok':False,'submitted':exc.context.get('submitted',False),'error':error})
            answers.append(answer)
            if entry['mutation']:
                break
            continue
        records.append(result)
        if entry['mutation']:
            if args.execute:
                result['observedRobot'] = robot
                if op['kind'] == 'create':
                    result['requestedTaskType'] = args.task_type
                observed = None
                task_id = result.get('data',{}).get('platformTaskId')
                if task_id:
                    try:
                        source.cache.pop(('task',task_id),None)
                        observed = source.task(task_id)
                    except RobotError as error:
                        result['followupError'] = error.as_dict()
                    reference = {'task_id':task_id,'robot_id':robot.get('id'),
                                 'robot':robot.get('name'),'task_text':entry['task_text']}
                    context['last_task'] = reference
                    delivery = (op['kind'] == 'create' and op.get('action') == 'delivery'
                                or op['kind'] == 'control'
                                and (entry.get('previous_task') or {}).get('taskType') == 'DELIVERY')
                    if robot.get('type') == 'DELIVERY' and delivery:
                        context['delivery_task'] = reference
                answer = robot_reply.render_execution(entry['task_text'],robot.get('name') or '未确定',
                    submission=result, observed_task=observed, clock=clock,
                    control_action=op.get('action') if op['kind']=='control' else None)
                if task_id and op.get('airport_leg'):
                    answer = observe_baggage_result(
                        source, context, robot, task_id, op['airport_leg'], observed, clock().timestamp(),
                    ) or answer
                elif task_id and result.get('submitted') and op.get('airport_baggage_navigation'):
                    # Any accepted navigation away from the pickup point ends the
                    # waiting session: a later 行李已放好 must not resume a delivery
                    # from wherever the robot was sent.
                    state = context.get('airport_baggage') or {}
                    if state.get('robot_id') == robot.get('id'):
                        context.pop('airport_baggage')
                        answer += '\n' + BAGGAGE_ABANDONED
            else:
                answer = robot_reply.render_preview(entry['task_text'],robot.get('name') or '未确定',result)
        else:
            data = result.get('data')
            if op['kind']=='list' and robot:
                data = [item for item in data if item.get('id') == robot.get('id')]
            answer = robot_reply.render_query(op,robot,data,Registry())
            if answer is None:
                # Structural support was checked before dispatch. Never fall
                # through into an Agent after an earlier operation has run.
                answer = '机器人查询结果\n已取得平台响应，但当前不能可靠整理这项内容，请明确所需详情。'
        answers.append(answer)
    names = {e['robot'].get('name') for e in prepared if e.get('robot') and e['robot'].get('name')}
    if len(names) == 1:
        context['current'] = {'robot':next(iter(names))}
    elif names:
        context['current'] = {'robots':sorted(names)}
    kind = 'execution' if any(e['mutation'] for e in prepared) else 'query'
    if len(records) == 1 and (records[0].get('error') or {}).get('code') == 'DOOR_STATIONARY_UNCONFIRMED':
        kind = 'error'
    return _final('\n\n'.join(answers), kind,
                  records=records, ok=all(r.get('ok') is True for r in records))


def handle_fast_task(task, *, parser=None, source=None, client_config=None, parser_config=None,
                     state_dir=None, clock=None, voice_delivery=None):
    """Process trusted SDK task or decline with the original request intact."""
    started = time.monotonic()
    payload = task.get('payload') or {}
    text = payload.get('request')
    execution = task.get('execution_context')
    session = task.get('session_key')
    if (not isinstance(text,str) or not text.strip()
            or not isinstance(session,str) or not session.strip() or len(session)>512
            or not isinstance(execution,dict)):
        return {'handled':False}
    turn = execution.get('idempotency_key') or execution.get('task_id')
    if not isinstance(turn,str) or not turn.strip() or len(turn)>512:
        return {'handled':False}
    config = client_config if client_config is not None else getattr(getattr(source,'client',None),'config',None)
    if config is None:
        return {'handled':False}
    key = delivery_session_scope(config, session)
    if key is None:
        return {'handled':False}
    turn_key = digest(turn)
    folder = Path(state_dir or os.environ.get('ROBOT_FAST_STATE_DIR') or DEFAULT_STATE)
    journal = None
    current = clock() if callable(clock) else clock
    current = current or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    try:
        journal = Journal(folder)
        with session_guard(folder,key), contextlib.ExitStack() as guards:
            context = journal.context(key)
            _remember_unfinished(journal,key,turn_key,context,folder)
            original = text
            progress_id = None
            airport_request = None
            if execution.get('source_channel') == 'android':
                android = payload.get('_rfos_android_context')
                original = android.get('robot_request_text') if isinstance(android, dict) else None
                if isinstance(android, dict):
                    progress_id = android.get('delivery_progress_task_id')
                    airport_request = android.get('airport_service')
                if not isinstance(original, str) or not original.strip():
                    original = None
            elif execution.get('source_channel') == 'voice':
                airport_request = payload.get('_rfos_airport_service')

            def decline(reason='unsupported'):
                if context.get('uncertain'):
                    return _uncertain_result(context,clock or current)
                fallback = _fallback(original or text,context)
                primary = fallback.get('fallback_request') or ('用户当轮请求：' + (original or text))
                fallback['fallback_request'] = '智云 Worker · robot.query\n' + primary
                if original and original != text:
                    fallback['fallback_request'] += ('\n调度转述（可以消解设备、点位和原单指代。仅以用户原话确认动作，'
                        '原话没有表达开舱、确认或其他新动作时须澄清）：\n' + text)
                fallback['diagnostic'] = {'reason':reason,
                    'elapsed_s':round(time.monotonic()-started,3)}
                # The Agent owns the next context after a handoff. Its later
                # turns must not accidentally resume an older fast-path task.
                journal.context(key,{})
                return fallback
            if max(len(text),len(original or ''))>4000 or task.get('attachments'):
                if progress_id is not None:
                    return _final('配送进度需要确认\n请单独查询本次配送的进度。', 'clarification', ok=True)
                return decline('attachments_or_length')
            platform = None
            airport_action = (airport_request.get('action') or '') if isinstance(airport_request, dict) else ''
            if airport_action == 'delivery_order':
                guards.enter_context(session_guard(folder, delivery_session_scope(config, 'airport-delivery-dispatch')))
            elif airport_action.startswith('baggage_'):
                guards.enter_context(session_guard(folder, delivery_session_scope(config, 'airport-baggage-dispatch')))
            old = journal.turn(key,turn_key)
            if old:
                if old['input_hash'] != digest(text):
                    return _final('机器人请求未重复提交\n同一消息编号收到不同内容，请使用新的消息提交新请求。','error',ok=False)
                if old['result']:
                    return {**json.loads(old['result']),'idempotent_replay':True,
                            'metrics':{'model_calls':0,'elapsed_s':round(time.monotonic()-started,3)}}
                if progress_id is not None:
                    return _final('配送进度待核实\n这条消息已有未完成的处理记录，请重新查询。', 'error', ok=False)
                prepared = json.loads(old['prepared'])
                model_calls, parser_s = 0, 0
            elif _recovery_requested(original or text):
                if not context.get('uncertain'):
                    return _final('机器人提交恢复结果\n本会话没有待恢复的未确认提交，没有下发任务。',
                                  'query',ok=True)
                prepared = _recovery_prepared(context['uncertain'])
                if prepared is None:
                    return _uncertain_result(context,clock or current)
                journal.prepare(key,turn_key,text,prepared)
                model_calls, parser_s = 0, 0
            elif isinstance(airport_request, dict):
                if context.get('uncertain') and airport_action not in ('baggage_status', 'delivery_offer', 'delivery_handoff'):
                    return _uncertain_result(context, clock or current)
                platform = InvocationPlatform(source or Platform(ApiClient(config)))
                try:
                    answer, op = service_plan(airport_request, platform, context, current.timestamp(), folder=folder)
                    if answer:
                        result = _final(answer, 'query', ok=True)
                        journal.prepare(key, turn_key, text, [], result=result)
                        journal.context(key, context)
                        return result
                    prepared = prepare_operations(
                        {'mode':'execute', 'operations':[op]}, platform,
                        'robot-fast:'+key+':'+turn_key, folder, context,
                    )
                except Clarify as question:
                    return _final(question.title+'\n'+question.message, 'clarification', ok=True)
                except RobotError as error:
                    return _final(robot_reply.render_error('机器人请求', error.as_dict()),
                                  'error', ok=False, error=error.as_dict())
                journal.prepare(key, turn_key, text, prepared)
                model_calls, parser_s = 0, 0
            else:
                parse_started = time.monotonic()
                model_calls = 0
                # Native voice drafts are single-use and session-bound outside the
                # durable task journal. Never revive one after an intervening turn.
                voice = voice_delivery is not None
                route = (voice_delivery or {}).get('route')
                previous = (voice_delivery or {}).get('previous')
                if voice and (not previous or context.get('voice_pending_turn') != digest(previous) or route):
                    context.pop('name_correction', None)
                    context.pop('pending', None)
                pending_name = context.pop('name_correction', None)
                saved_point = context.get('pending') or {}
                if 'point_slot' in saved_point:
                    context.pop('pending')
                else:
                    saved_point = {}
                if pending_name or saved_point:
                    journal.context(key, context)
                def noted(answer, kind='clarification', **extra):
                    if voice and (context.get('name_correction') or context.get('pending')):
                        context['voice_pending_turn'] = turn_key
                    result = _final(answer, kind, ok=kind != 'error', **extra)
                    result['metrics'] = {'model_calls': model_calls, 'get_calls': platform.get_calls if platform else 0,
                                         'elapsed_s': round(time.monotonic() - started, 3)}
                    journal.prepare(key, turn_key, text, [], result=result, context=context)
                    return result
                if voice and voice_delivery.get('lookup'):
                    if context.get('uncertain'):
                        return _uncertain_result(context,clock or current)
                    platform = InvocationPlatform(source or Platform(ApiClient(config)))
                    try:
                        prompt, draft = voice_assignment.propose(platform, voice_delivery['lookup'], resolve_robot)
                        return noted(prompt, voice_draft=draft)
                    except voice_assignment.SelectionError as error:
                        return noted(str(error))
                    except Clarify as question:
                        return noted(question.message)
                    except RobotError:
                        return noted('暂时无法核对设备和点位，未下发。', 'error')
                if progress_id is not None:
                    if not isinstance(progress_id, str) or not progress_id.strip() or len(progress_id) > 256:
                        return noted('配送任务需要确认\n请说明要查询的配送任务。')
                    platform = InvocationPlatform(source or Platform(ApiClient(config)))
                    try:
                        answer, active = _delivery_progress(context, folder, platform, key, progress_id)
                    except Clarify as question:
                        return noted(question.title + '\n' + question.message)
                    except RobotError as error:
                        return noted(robot_reply.render_error('配送进度查询', error.as_dict()), 'error',
                                     error=error.as_dict())
                    return noted(answer, 'delivery_progress' if active else 'query')
                # A complete Android utterance beats the planner's paraphrase; preserve
                # planner context for elliptical reads and unlabeled references.
                parse_text = text
                if original and (robot_intent._has_explicit_robot_reference(original) or
                        re.search(r'开[舱仓门]|关[舱仓门]|取货|装货|卸货|抓取', original) or
                        any(check(original) for check in (robot_intent._query_only, robot_intent._preview,
                            robot_intent._negated_operation, robot_intent._future, robot_intent._unsupported_text))):
                    parse_text = original
                if re.fullmatch(r'\s*(?:算了|不|不要了|不用了|先不做了|不送了)[。！!]?\s*', original or ''):
                    context.pop('pending', None)
                    return noted('本轮未下发\n已收到，本轮不执行新的机器人动作。')
                if pending_name and re.fullmatch(r'\s*(?:好|好的|是|是的|对|对的|确认)[。！!]?\s*', original or ''):
                    context['name_correction'] = pending_name
                    return noted('机器人名称需要确认\n请说出要操作的机器人全名和编号。')
                if robot_intent.conflicting_door_turn(original):
                    context.pop('pending', None)
                    return noted('配送交接需要确认\n听到了开舱上货和开舱取货。请说明当前要执行哪一步，以及是否还有其他要求。')
                brief = (original or '').strip().rstrip('。！!')
                if re.fullmatch(r'(?:我|它|机器人)?(?:已经|刚刚|刚)?(?:到|到了|到啦|到站了|到地方了|到达了)[啊呀]?', brief):
                    return noted('请确认要做什么\n是要查询机器人到哪了，还是要开舱取货？本轮未下发任何动作。')
                if (context.get('last_task') and not context.get('pending') and not pending_name and not saved_point
                        and re.fullmatch(r'是|是的|好|好的|对|对的|嗯|嗯嗯|收到', brief)):
                    return noted('已收到\n本轮没有下发新的机器人动作。')
                if re.fullmatch(r'(?:开[仓舱]上报|开上上货|太仓取货)', brief):
                    word = '开舱取货' if brief == '太仓取货' else '开舱上货'
                    return noted('配送交接需要确认\n您是要' + word + '吗？请说“' + word + '”。')
                fragment = re.fullmatch(r'[0-9]{1,5}从([\w#-]{1,45})取(?:东西|货物)?', brief)
                if fragment:
                    return noted('配送请求需要补充信息\n听到从“' + fragment[1] + '”取货。请说明哪台机器人、送到哪里。')
                if brief in ('打开', '打开一下'):
                    target = (context.get('current') or {}).get('robot', '')
                    return noted('开门请求需要确认\n' + ('要打开' + target + '的舱门吗？请说“打开舱门”。'
                                 if target else '请说出要打开哪台设备的舱门。'))
                preview_body = robot_intent.explicit_preview_body(original) if parser is None else None
                door = robot_intent.independent_door(preview_body or original) if parser is None else None
                point_answer = _point_reply(saved_point, original) if saved_point else None
                previous_delivery = context.get('delivery_task') or {}
                if (not route and not point_answer and not context.get('pending') and not pending_name
                        and previous_delivery and previous_delivery == context.get('last_task')
                        and (_option_alias_key(brief) or brief in ('取餐点', '取餐口'))):
                    return noted('点位需要说明用途\n已听到“' + brief + '”。上一笔配送已受理；'
                                 '您要查询原单，还是让机器人执行新的任务？')
                followup = robot_intent.delivery_followup(original) if parser is None else None
                baggage_call = robot_intent.baggage_call(original) if parser is None else None
                contacts = robot_intent.delivery_contacts(original) if parser is None else None
                delivery_plan = robot_intent.direct_delivery_plan(original) if parser is None else None
                if voice and voice_delivery.get('direct'):
                    delivery_plan = voice_delivery['direct']
                    followup = baggage_call = contacts = door = None
                if route:
                    delivery_plan = {'supported': True, 'mode': 'execute', 'operations': [
                        {'kind':'create', 'action':'delivery', **{k:route[k] for k in ('robot','pickup','destination')}}]}
                    followup = baggage_call = contacts = door = None
                corrected_name = robot_intent.bare_delivery_name(original) if parser is None else None
                heard_plan = robot_intent.misheard_delivery(original) if parser is None else None
                if route:
                    corrected_name = heard_plan = None
                if context.get('uncertain') and (delivery_plan and delivery_plan['mode'] == 'execute'
                        or (door and not preview_body) or point_answer or contacts or baggage_call or corrected_name or heard_plan
                        or followup and followup[1] != 'STATUS'):
                    return _uncertain_result(context,clock or current)
                try:
                    direct_plan = delivery_plan
                    if point_answer:
                        if not 0 <= current.timestamp() - saved_point['at'] <= 300:
                            return noted('配送点位需要确认\n上一条待补点位的请求已过期，请重新说明任务。')
                        direct_plan = copy.deepcopy(saved_point['plan'])
                        op = direct_plan['operations'][0]
                        slot = saved_point['point_slot']
                        op['robot'] = saved_point['robot_id']
                        if slot == 'destination' and op.get('target'):
                            op['target'] = point_answer
                        op[slot] = point_answer
                    if door:
                        name, action = door
                        if not name:
                            name = (context.get('current') or {}).get('robot')
                        if not name:
                            return noted('舱门操作需要确认\n请说明要操作哪台配送机器人的舱门。')
                        direct_plan = {'supported': True, 'mode': 'preview' if preview_body else 'execute',
                                       'operations': [{'kind': 'create', 'action': action, 'robot': name}]}
                    if followup or baggage_call or heard_plan or (corrected_name and pending_name):
                        platform = InvocationPlatform(source or Platform(ApiClient(config)))
                    if heard_plan:
                        op = heard_plan['operations'][0]
                        robot = resolve_robot(platform, op['robot'])
                        if robot.get('type') != 'DELIVERY':
                            return noted('机器人名称需要确认\n请说明设备全名和要做的任务。')
                        context.pop('pending', None)
                        context.pop('current', None)
                        context['name_correction'] = {'plan': heard_plan, 'robot_ids': [robot['id']],
                                                      'at': current.timestamp()}
                        return noted('机器人名称需要确认\n如果您指的是' + robot['name'] + '，请说出设备全名以继续原请求。')
                    if corrected_name and pending_name:
                        elapsed = current.timestamp() - pending_name['at']
                        if not _numbered_robot_key(corrected_name):
                            context['name_correction'] = pending_name
                            return noted('机器人名称需要确认\n请说出设备全名和编号。')
                        if not 0 <= elapsed <= 300:
                            return noted('机器人任务需要确认\n上一条设备补答已过期，请重新说明任务。')
                        robot = resolve_robot(platform, corrected_name)
                        required_name = pending_name.get('required_name')
                        matches = (_numbered_robot_key(corrected_name) == _numbered_robot_key(required_name)
                                   if required_name else robot['id'] in pending_name['robot_ids'])
                        if not matches or robot.get('type') != 'DELIVERY':
                            return noted('机器人任务需要确认\n请说出要这台机器人执行的动作和点位。')
                        direct_plan = copy.deepcopy(pending_name['plan'])
                        direct_plan['operations'][0]['robot'] = corrected_name
                    elif corrected_name and not context.get('pending') and robot_intent._query_only(text):
                        parse_text = text
                    elif corrected_name and not context.get('pending'):
                        return noted('机器人操作需要确认\n要查询' + corrected_name + '的状态，还是让它执行任务？')
                    if followup:
                        _restore_delivery_reference(context, folder, platform, key)
                        direct_plan = _delivery_followup_plan(followup, platform, context)
                        if direct_plan is None and followup[1] == 'STATUS' and re.search(r'到(?:达)?了?(?:吗|么|没|[？?])', original or ''):
                            return noted('到达状态需要确认\n请说明要查哪台机器人或哪笔配送任务。')
                    elif baggage_call:
                        name, target = baggage_call
                        robot = resolve_robot(platform, name)
                        if robot.get('type') != 'BAGGAGE_TRANSPORT':
                            raise Clarify('机器人名称需要确认', '请核对要前往该点位的行李机器人。')
                        direct_plan = {'supported': True, 'mode': 'execute', 'operations': [
                            {'kind': 'create', 'robot': robot['id'], 'action': 'call', 'target': target},
                        ]}
                    elif contacts:
                        pending = (context.get('pending') or {}).get('plan') or {}
                        operations = pending.get('operations') or []
                        if (len(operations) != 1 or operations[0].get('kind') != 'create'
                                or operations[0].get('action') != 'delivery'):
                            raise Clarify('配送资料需要确认', '手机号为选填。需要新建配送时，请说明机器人和点位。')
                        direct_plan = {**pending, 'operations': [{**operations[0], **contacts}]}
                except Clarify as question:
                    return noted(question.title+'\n'+question.message)
                except RobotError as error:
                    if pending_name and corrected_name and _temporary_read_error(error):
                        context['name_correction'] = pending_name
                        return noted(_retry_name_answer(corrected_name, error), 'error', error=error.as_dict())
                    return noted(robot_reply.render_error('机器人查询', error.as_dict()), 'error',
                                 error=error.as_dict())
                try:
                    plan = direct_plan or (robot_intent.simple_status_intent(parse_text) if parser is None else None)
                    if plan is None:
                        hints = {}
                        if parser is None and robot_intent._has_explicit_robot_reference(parse_text):
                            platform = platform or InvocationPlatform(source or Platform(ApiClient(config)))
                            hints['device_capabilities'] = _matching_capabilities(platform, parse_text)
                        model_calls = 1
                        plan = (parser or robot_intent.parse_robot_intent)(parse_text,copy.deepcopy(context),
                            current.isoformat(timespec='seconds'),config=parser_config or robot_intent.load_parser_config(),
                            **hints)
                    if direct_plan is None:
                        plan = robot_intent.validate_intent(plan,current_text=parse_text,context=context)
                        if corrected_name and not direct_plan and not context.get('pending') and plan.get('mode') != 'query':
                            return noted('机器人操作需要确认\n请说明要执行的动作。')
                        if (original and original != parse_text and plan.get('mode') == 'execute'
                                and plan.get('supported') and not robot_intent.validate_intent(
                                    plan, current_text=original, context=context).get('supported')):
                            return noted('机器人操作需要确认\n请说明要执行的动作和具体设备或点位。')
                except robot_intent.IntentError as error:
                    return decline(error.code)
                except RobotError as error:
                    return noted(robot_reply.render_error('机器人能力查询', error.as_dict()), 'error',
                                 error=error.as_dict())
                parser_s = time.monotonic()-parse_started
                if not plan['supported']:
                    return decline('unsupported_intent')
                if any(op['kind'] in ('create','control') for op in plan['operations']) and plan['mode']=='query':
                    return decline('query_with_mutation')
                if (context.get('uncertain') and plan['mode']=='execute'
                        and any(op['kind'] in ('create','control') for op in plan['operations'])):
                    return _uncertain_result(context,clock or current)
                if plan['mode'] == 'execute' and robot_intent._query_only(original or text):
                    return decline('readonly_intent_conflict')
                platform = platform or InvocationPlatform(source or Platform(ApiClient(config)))
                try:
                    voice_route = (voice and delivery_plan and delivery_plan['mode'] == 'execute'
                                   and delivery_plan['operations'][0]['action'] == 'delivery')
                    loaded = voice and voice_delivery.get('loaded')
                    automatic = False
                    if delivery_plan or point_answer:
                        op = plan['operations'][0]
                        automatic = (voice and plan['mode'] == 'execute' and (loaded or op['robot'] in ('配送机器人','机器人'))
                                     and op['action'] in ('call','delivery'))
                        if automatic:
                            missing = []
                            def matches(catalog, robot):
                                try:
                                    fields = ('destination',) if loaded else ('pickup','destination')
                                    for field in fields if op['action']=='delivery' else ('target',):
                                        _delivery_point(catalog, op[field], robot, field)
                                    return True
                                except DeliveryPointQuestion as question:
                                    missing.append(question)
                                    return False
                            try:
                                device = voice_assignment.select(platform, op, matches,
                                    approved=(route or {}).get('directories'))
                            except voice_assignment.SelectionError:
                                if missing and voice_route and not loaded and len({q.slot for q in missing}) == 1:
                                    raise missing[0]
                                raise
                            op['robot'] = device['id']
                        else:
                            device = resolve_robot(platform, op['robot'])
                        if route and route.get('robot_ids') and device['id'] not in route['robot_ids']:
                            return noted('设备与刚才的选择不符，请重新说明配送任务。未下发。')
                        if device.get('type') != 'DELIVERY' and not (automatic and (loaded or op['action']=='call')):
                            return noted('机器人类型需要确认\n当前设备类型与所说的配送机器人不一致，请核对设备全名。')
                    prepared = prepare_operations(plan,platform,'robot-fast:'+key+':'+turn_key,folder,context,original or text)
                    if automatic or (route and route.get('assigned_type')):
                        prepared[0]['assigned_type'] = device['type']
                    if route and route.get('directories'):
                        # A disclosed pickup plus a single fresh destination can only
                        # use the exact point IDs available on the preceding turn.
                        directory = route['directories'].get(device['id'], {})
                        argv = prepared[0]['argv']
                        params = json.loads(argv[argv.index('--parameters-json') + 1])
                        if (directory.get(op['pickup']) != [params['pickupPointId']]
                                or directory.get(op['destination']) != [params['destinationPointId']]):
                            return noted('设备或点位已变化，未下发。请重新说明取送点。')
                    elif route:
                        entry = prepared[0]
                        argv = entry['argv']
                        binding = [device['id'], entry['task_text'], argv[argv.index('--parameters-json') + 1]]
                        if not voice_delivery.get('confirm') or route.get('binding') != binding:
                            prompt = entry['task_text'] + '。'
                            if route.get('cargo'):
                                prompt += '物品需人工装入。'
                            prompt += '请说“确认配送”。'
                            return noted(prompt, voice_draft={**op, 'binding':binding, 'prompt':prompt,
                                         'robot_ids':[device['id']], 'cargo':route.get('cargo'),
                                         'assigned_type':entry.get('assigned_type')})
                except voice_assignment.SelectionError as error:
                    return noted(str(error))
                except Fallback:
                    return decline('unsupported_operation_or_fields')
                except DeliveryPointQuestion as question:
                    if len(plan['operations']) != 1:
                        return noted(question.title + '\n' + question.message)
                    if voice_route:
                        role = '取货点' if question.slot == 'pickup' else '送达点'
                        heard = op[question.slot]
                        close = [x for x in question.names if len(x) == len(heard) >= 3
                                 and sum(a != b for a, b in zip(x, heard)) == 1]
                        if len(close) == 1 and heard not in question.names:
                            prompt = f'听到“{heard}”，目录里有“{close[0]}”。请说{role}全名。'
                        elif heard not in question.names and question.names:
                            # Keep the full catalogue for matching, not the spoken list.
                            if automatic:
                                prompt = f'当前可接单的机器人没匹配到“{heard}”。请核对{role}或稍后再试。'
                            else:
                                prompt = f'这台机器人的目录里没有“{heard}”。请说具体的{role}名称。'
                        else:
                            prompt = question.message + ' 请只说正确的' + role + '。'
                        return noted(prompt, voice_draft={**op, 'robot_ids':None if automatic else [question.robot_id],
                                     'choices':question.choices, 'slot':question.slot,
                                     'cargo':(route or {}).get('cargo'), 'prompt':prompt})
                    context['current'] = {'robot': question.robot_name}
                    context['pending'] = {'request': (saved_point.get('request') if point_answer else original) or text,
                        'plan': plan, 'point_slot': question.slot, 'robot_id': question.robot_id,
                        'choices': question.choices, 'at': current.timestamp()}
                    role = {'pickup': '上货点', 'destination': '送达点', 'target': '召唤点'}[question.slot]
                    return noted(question.title + '\n' + question.message + ' 请只说正确的' + role + '。')
                except Clarify as question:
                    # Only a pending, never executed instruction can be resumed
                    # by a short answer such as a point name or a grab quantity.
                    if question.title == '机器人名称需要确认':
                        context.pop('current', None)
                    if question.matching_ids and voice_route:
                        return noted(question.message, voice_draft={**op, 'robot_ids':question.matching_ids,
                                     'need_device':True, 'cargo':(route or {}).get('cargo'), 'prompt':question.message})
                    if question.matching_ids and delivery_plan:
                        context.pop('pending', None)
                        context['name_correction'] = {'plan': plan, 'robot_ids': question.matching_ids,
                                                      'at': current.timestamp()}
                        return noted(question.title+'\n'+question.message)
                    if question.title == '机器人名称需要确认' and delivery_plan:
                        context.pop('pending', None)
                        return noted(question.title+'\n'+question.message)
                    if question.title == '机器人名称需要确认' and original and len(plan['operations']) == 1:
                        op = plan['operations'][0]
                        spoken = op.get('robot') or ''
                        match = re.fullmatch(r'配送[\u4e00-\u9fff]{1,5}?(?P<num>' + robot_intent.ROBOT_NUMBER + r')号?', spoken)
                        if (match and original.count(spoken) == 1 and op.get('kind') == 'create'
                                and not robot_intent._ORDERED_DELIVERY_CONSTRAINT.search(spoken)
                                and not re.search(r'不|别|无|未|等|稍|后|慢|快|条件|提前|如果|待', spoken)
                                and not any(check(original) for check in (robot_intent._negated_operation,
                                            robot_intent._future, robot_intent._query_only))):
                            name = '配送机器人' + match['num']
                            checked = robot_intent.direct_delivery_plan(original.replace(spoken, name, 1))
                            if checked and op.get('action') == checked['operations'][0]['action']:
                                context.pop('pending', None)
                                context['name_correction'] = {'plan': checked, 'required_name': name,
                                                              'at': current.timestamp()}
                                return noted('机器人名称需要确认\n听到“' + spoken + '”。请说出设备全名和编号，以继续刚才的请求。')
                    pending = {'request':original or text,'plan':plan}
                    context['pending'] = pending
                    return noted(question.title+'\n'+question.message)
                except RobotError as error:
                    if pending_name and corrected_name and _temporary_read_error(error):
                        context['name_correction'] = pending_name
                        return noted(_retry_name_answer(corrected_name, error), 'error', error=error.as_dict())
                    return noted(robot_reply.render_error('机器人请求',error.as_dict()), 'error',
                                 error=error.as_dict())
                journal.prepare(key,turn_key,text,prepared)
            platform = platform or InvocationPlatform(source or Platform(ApiClient(config)))
            context.pop('pending',None)
            uncertain = context.get('uncertain')
            recovery_origins = (list(uncertain.get('origin_turns') or [])
                if uncertain and _recovery_prepared(uncertain)==prepared else [])
            recovering = bool(uncertain and _recovery_prepared(uncertain)==prepared)
            result = run_prepared(prepared,platform,context,
                clock or (lambda: dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))),key)
            result['metrics'] = {'model_calls':model_calls,'parser_s':round(parser_s,3),
                'get_calls':platform.get_calls,'elapsed_s':round(time.monotonic()-started,3)}
            if (recovering and not any(record.get('error',{}).get('acceptance')=='UNKNOWN' for record in result['records'])
                    and not any((_command_record(folder,_operation_id(entry)) or {}).get('state')=='UNKNOWN'
                                for entry in prepared if _executable(entry))):
                # Known rejection / local non-submission also resolves UNKNOWN.
                # A later item that was never reached may still be UNKNOWN in
                # its own journal, so records from this attempt alone are insufficient.
                context.pop('uncertain',None)
            if context.get('uncertain') and _recovery_prepared(context['uncertain'])==prepared:
                origins = set(context['uncertain'].get('origin_turns') or [])
                origins.add(turn_key)
                context['uncertain']['origin_turns'] = sorted(origins)
                context['uncertain'].setdefault('origin_turn',turn_key)
            completed_origins = recovery_origins if recovering and not context.get('uncertain') else []
            journal.finish(key,turn_key,result,context=context,related_turns=completed_origins)
            return result
    except (RobotError, sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        if getattr(error,'code',None)=='SESSION_BUSY':
            return _final('机器人请求正在处理\n本会话上一轮操作尚未结束，没有重复提交。','error',
                          ok=False,error={'code':'SESSION_BUSY'})
        # An unreadable journal may hide an earlier accepted delivery of this
        # same turn. Never hand execution to another Agent on state/lock errors.
        return _final('机器人处理结果暂未确认\n请先核对本轮任务结果，避免重复提交新的执行指令。','error',ok=False,
                      error={'code':getattr(error,'code','STATE_ERROR')})
    finally:
        if journal:
            journal.close()
