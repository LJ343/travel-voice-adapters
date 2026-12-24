"""Strict JSON Schema subset and catalogue annotations, independent of robot IDs."""
import json
import math
import re
from pathlib import Path
from api_client import RobotError

DEFAULT_SCHEMA = Path(__file__).resolve().parents[1] / 'references' / 'task-schemas.json'
SEMANTIC_ROUTES = {
    'call': ('CALL', None), 'delivery': ('DELIVERY', None),
    'door_open': ('DOOR_OPEN', None), 'door_close': ('DOOR_CLOSE', None),
    'tray_transfer': ('TRAY_TRANSFER', None), 'clean': ('CLEANING', 'EXECUTE_PROGRAM'),
    'supply': ('CLEANING', 'SUPPLY'), 'return_home': ('CLEANING', 'RETURN_HOME'),
    'return_to_point': ('CLEANING', 'RETURN_TO_POINT'),
    'start_schedule': ('CLEANING', 'START_SCHEDULE'),
    'move': ('AGV_JOB', None), 'pickup': ('AGV_JOB', None), 'dropoff': ('AGV_JOB', None),
    'grab': ('AGV_JOB', None), 'grab_transfer': ('AGV_ORDER', None),
}
KEYWORDS = {'type', 'properties', 'required', 'additionalProperties', 'items', 'enum',
            'minimum', 'maximum', 'minLength', 'maxLength', 'minItems', 'maxItems',
            'x-normalize', 'x-nonblank', 'pattern', 'description'}

def text(value, field, maximum=None):
    if not isinstance(value, str) or not value.strip() or (maximum and len(value) > maximum):
        raise RobotError('PARAMETERS_INVALID', field + ' 必须为非空字符串。', field=field)

def normal(value):
    text(value, '枚举')
    return value.strip().upper()

def _check_schema(schema):
    if not isinstance(schema, dict) or set(schema) - KEYWORDS:
        raise RobotError('SCHEMA_INVALID', '参数 schema 含不支持的校验关键字。')
    if schema.get('type') not in ('object', 'array', 'string', 'integer', 'number', 'boolean', 'null'):
        raise RobotError('SCHEMA_INVALID', '参数 schema 的 type 无效。')
    if schema.get('x-normalize') not in (None, 'upper_trim'):
        raise RobotError('SCHEMA_INVALID', 'schema 枚举规范化规则无效。')
    if 'pattern' in schema:
        if schema['type'] != 'string' or not isinstance(schema['pattern'], str):
            raise RobotError('SCHEMA_INVALID', 'pattern 只能用于字符串 schema。')
        try: re.compile(schema['pattern'])
        except re.error: raise RobotError('SCHEMA_INVALID', 'schema 字符串匹配规则无效。') from None
    if schema['type'] == 'object':
        props = schema.get('properties', {})
        if not isinstance(props, dict) or schema.get('additionalProperties') is not False:
            raise RobotError('SCHEMA_INVALID', '对象 schema 必须明确禁止额外参数。')
        required = schema.get('required', [])
        if not isinstance(required, list) or any(k not in props for k in required):
            raise RobotError('SCHEMA_INVALID', 'schema required 必须属于 properties。')
        for child in props.values(): _check_schema(child)
    if schema['type'] == 'array': _check_schema(schema.get('items'))

def validate(value, schema, field='parameters'):
    kind = schema['type']
    valid_type = {'object': isinstance(value, dict), 'array': isinstance(value, list),
                  'string': isinstance(value, str), 'integer': type(value) in (int, float) and math.isfinite(value) and value % 1 == 0,
                  'number': type(value) in (int, float), 'boolean': type(value) is bool,
                  'null': value is None}[kind]
    if not valid_type:
        raise RobotError('PARAMETERS_INVALID', field + ' 的 JSON 类型应为 ' + kind + '。', field=field)
    checked = normal(value) if schema.get('x-normalize') == 'upper_trim' else value
    if 'enum' in schema and checked not in schema['enum']:
        raise RobotError('PARAMETERS_INVALID', field + ' 不属于允许的枚举。', field=field, allowed=schema['enum'])
    if kind == 'string':
        if schema.get('x-nonblank') and not value.strip():
            raise RobotError('PARAMETERS_INVALID', field + ' 不能为空白。', field=field)
        if 'pattern' in schema and re.fullmatch(schema['pattern'], value) is None:
            raise RobotError('PARAMETERS_INVALID', field + ' 格式不符合规定。', field=field)
        for key, compare in [('minLength', lambda n: len(value) < n), ('maxLength', lambda n: len(value) > n)]:
            if key in schema and compare(schema[key]):
                raise RobotError('PARAMETERS_INVALID', field + ' 长度超出 schema 规定。', field=field)
    elif kind in ('integer', 'number'):
        if not math.isfinite(value) or value < schema.get('minimum', -math.inf) or value > schema.get('maximum', math.inf):
            raise RobotError('PARAMETERS_INVALID', field + ' 数值超出 schema 规定。', field=field)
    elif kind == 'object':
        props = schema.get('properties', {})
        if set(value) - set(props) or any(k not in value for k in schema.get('required', [])):
            raise RobotError('PARAMETERS_INVALID', field + ' 缺少必填字段或含额外字段。', field=field,
                             required=schema.get('required', []), allowed=list(props))
        for key, child in value.items(): validate(child, props[key], field + '.' + key)
    elif kind == 'array':
        if len(value) < schema.get('minItems', 0) or len(value) > schema.get('maxItems', math.inf):
            raise RobotError('PARAMETERS_INVALID', field + ' 元素数量不符合 schema。', field=field)
        for index, child in enumerate(value): validate(child, schema['items'], field + '[' + str(index) + ']')

def values_at(value, dotted_path):
    parts = dotted_path.split('.')
    def walk(node, remaining):
        if not remaining: return [node]
        key = remaining[0]
        if key == '*':
            return [v for item in node for v in walk(item, remaining[1:])] if isinstance(node, list) else []
        return walk(node[key], remaining[1:]) if isinstance(node, dict) and key in node else []
    return walk(value, parts)

class Registry:
    def __init__(self, schema_dir=None):
        self.tasks = {}
        paths = [DEFAULT_SCHEMA]
        if schema_dir:
            directory = Path(schema_dir)
            if not directory.is_dir(): raise RobotError('SCHEMA_INVALID', 'schema-dir 不是可读取的目录。')
            paths += sorted(directory.glob('*.json'))
        for path in paths:
            try: data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError): raise RobotError('SCHEMA_INVALID', '不能读取有效参数 schema 文件。')
            if not isinstance(data, dict) or data.get('registryVersion') != 1 or not isinstance(data.get('taskTypes'), dict):
                raise RobotError('SCHEMA_INVALID', '参数注册文件应为 registryVersion=1 和 taskTypes 对象。')
            for task_type, entry in data['taskTypes'].items():
                text(task_type, 'taskType', 64)
                if normal(task_type) != task_type or task_type in self.tasks:
                    raise RobotError('SCHEMA_INVALID', 'taskType 必须大写且不得重复注册。')
                self._check_entry(entry)
                self.tasks[task_type] = entry

    @staticmethod
    def _check_entry(entry):
        if not isinstance(entry, dict): raise RobotError('SCHEMA_INVALID', '任务注册项应为对象。')
        if 'label' in entry and (not isinstance(entry['label'], str) or not entry['label'].strip()):
            raise RobotError('SCHEMA_INVALID', '显示 label 必须为非空字符串。')
        if 'robotLabels' in entry:
            labels = entry['robotLabels']
            if (not isinstance(labels, dict) or any(not isinstance(kind, str) or not kind.isidentifier()
                    or kind != kind.upper() or not isinstance(label, str) or not label.strip()
                    for kind, label in labels.items())):
                raise RobotError('SCHEMA_INVALID', 'robotLabels 必须按机器人类别登记非空中文说明。')
        if 'unregisteredRobotTypes' in entry:
            kinds = entry['unregisteredRobotTypes']
            if not isinstance(kinds, list) or any(not isinstance(kind, str) or not kind.isidentifier()
                    or kind != kind.upper() for kind in kinds):
                raise RobotError('SCHEMA_INVALID', 'unregisteredRobotTypes 必须为机器人类别数组。')
        if 'allowedRobotTypes' in entry:
            kinds = entry['allowedRobotTypes']
            if not isinstance(kinds, list) or any(not isinstance(kind, str) or not kind.isidentifier()
                    or kind != kind.upper() for kind in kinds):
                raise RobotError('SCHEMA_INVALID', 'allowedRobotTypes 必须为已登记机器人类别数组。')
        if 'operationLabels' in entry:
            labels = entry['operationLabels']
            if (not isinstance(labels, dict) or any(not isinstance(code, str) or not code.isidentifier()
                    or code != code.upper() or not isinstance(label, str) or not label.strip()
                    for code, label in labels.items())):
                raise RobotError('SCHEMA_INVALID', '动作显示 label 只能对应 external 字符串码，不能登记 UI 数字别名。')
        if 'robotVariants' in entry:
            variants = entry['robotVariants']
            if (not isinstance(variants, dict) or not variants
                    or any(not isinstance(kind, str) or not kind.isidentifier() or kind != kind.upper()
                           for kind in variants)
                    or any(key in entry for key in ('schema', 'selector', 'variants'))):
                raise RobotError('SCHEMA_INVALID', 'robotVariants 必须按机器人类别登记互斥参数规则。')
            for child in variants.values(): Registry._check_entry(child)
        elif 'selector' in entry:
            selector, variants = entry['selector'], entry.get('variants')
            if (not isinstance(selector, dict) or selector.get('normalize') not in ('upper_trim', 'strict')
                    or not isinstance(selector.get('field'), str) or not isinstance(variants, dict)
                    or selector.get('default') not in variants):
                raise RobotError('SCHEMA_INVALID', '分支 selector/default/variants 无效。')
            for child in variants.values(): Registry._check_entry(child)
        else:
            _check_schema(entry.get('schema'))
            for key in ('optionFields', 'operationFields', 'onsiteFields'):
                paths = entry.get(key, [])
                if not isinstance(paths, list) or any(not isinstance(p, str) or not p for p in paths):
                    raise RobotError('SCHEMA_INVALID', '目录或现场校验路径必须为字符串数组。')

    def _robot_entry(self, task_type, robot_type=None):
        task_type = normal(task_type)
        entry = self.tasks.get(task_type)
        if entry is None:
            raise RobotError('UNSUPPORTED_SCHEMA', '任务类型可查询，但尚无已登记参数规则；先补充正式 schema。', taskType=task_type)
        if robot_type in entry.get('unregisteredRobotTypes', []):
            raise RobotError('UNSUPPORTED_SCHEMA', '该机器人任务的正式参数规则尚未登记，可查询能力和目录，不能套用其他机器人参数。',
                             taskType=task_type, robotType=robot_type)
        if 'allowedRobotTypes' in entry and robot_type not in entry['allowedRobotTypes']:
            raise RobotError('UNSUPPORTED_SCHEMA', '该机器人类别尚未登记本任务的正式参数规则。',
                             taskType=task_type, robotType=robot_type)
        if 'robotVariants' in entry:
            entry = entry['robotVariants'].get(robot_type)
            if entry is None:
                raise RobotError('UNSUPPORTED_SCHEMA', '该任务必须按真实机器人类别选择已登记参数规则。',
                                 taskType=task_type, robotType=robot_type)
        return task_type, entry

    def parameters_registered(self, task_type, robot_type=None):
        try: self._robot_entry(task_type, robot_type)
        except RobotError: return False
        return True

    def validate_unbound(self, task_type, params):
        """Structural check only; never use a matching shape to identify a robot."""
        task_type = normal(task_type)
        entry = self.tasks.get(task_type)
        if entry is not None and 'robotVariants' in entry:
            for kind in entry['robotVariants']:
                try: self.select(task_type, params, robot_type=kind)
                except RobotError: continue
                return task_type
            raise RobotError('PARAMETERS_INVALID', 'parameters 不符合该任务已登记的参数结构。', taskType=task_type)
        if entry is not None and entry.get('allowedRobotTypes'):
            # Only check shape here. create_payload binds to the live robot type.
            self.select(task_type, params, robot_type=entry['allowedRobotTypes'][0])
        else:
            self.select(task_type, params)
        return task_type

    def select(self, task_type, params, robot_type=None):
        task_type, entry = self._robot_entry(task_type, robot_type)
        if not isinstance(params, dict): raise RobotError('PARAMETERS_INVALID', 'parameters 必须为 JSON 对象。')
        action = None
        if 'selector' in entry:
            selector = entry['selector']
            action = params.get(selector['field'], selector['default'])
            if selector['normalize'] == 'upper_trim':
                action = normal(action)
            else:
                text(action, selector['field'])
            entry = entry['variants'].get(action)
            if entry is None:
                if selector['normalize'] == 'strict':
                    raise RobotError('PARAMETERS_INVALID', '任务分支必须使用规定的大写枚举，不做自动修正。',
                                     taskType=task_type, field=selector['field'])
                raise RobotError('UNSUPPORTED_SCHEMA', '该任务动作尚无已登记参数分支。', taskType=task_type, action=action)
        validate(params, entry['schema'])
        return task_type, action, entry

    def summary(self):
        return {key: {'label': value.get('label', key), 'actions': list(value.get('variants', {})),
                      **({'robotLabels': value['robotLabels']} if 'robotLabels' in value else {}),
                      **({'robotTypes': list(value['robotVariants'])} if 'robotVariants' in value else {}),
                      **({'robotTypes': value['allowedRobotTypes']} if 'allowedRobotTypes' in value else {}),
                      **({'unregisteredRobotTypes': value['unregisteredRobotTypes']} if 'unregisteredRobotTypes' in value else {})}
                for key, value in self.tasks.items()}

    def task_label(self, task_type, robot_type=None):
        entry = self.tasks.get(task_type, {})
        return entry.get('robotLabels', {}).get(robot_type, entry.get('label', task_type))

    def action_label(self, task_type, action):
        return self.tasks.get(task_type, {}).get('variants', {}).get(action, {}).get('label', action)

    def operation_label(self, operation):
        # Labels are display metadata for external API string codes, never UI numeric aliases.
        return self.tasks.get('AGV_JOB', {}).get('operationLabels', {}).get(operation, operation)
