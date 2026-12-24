"""MQTT envelope validation and bounded per-session event-ID deduplication."""
import json
from collections import OrderedDict
from datetime import datetime
from api_client import RobotError, MAX_RESPONSE_BYTES

PREFIX = 'robot-platform/external/v1/'
UNIFIED_TOPIC = '/robot-platform/external/v1/events'
ROBOT_SUFFIXES = ('state', 'position', 'tasks', 'alarms')

def timestamp(value, field, nullable=False):
    if value is None and nullable: return
    if not isinstance(value, str): raise RobotError('EVENT_INVALID', field + ' 时间字段格式无效。')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None: raise ValueError()
    except ValueError: raise RobotError('EVENT_INVALID', field + ' 应为含时区的 ISO 8601 时间。')

def parse_event(topic, payload):
    if isinstance(payload, (str, bytes)):
        if len(payload) > MAX_RESPONSE_BYTES: raise RobotError('EVENT_TOO_LARGE', 'MQTT 消息超过客户端大小限制。')
        try: payload = json.loads(payload)
        except (ValueError, UnicodeDecodeError): raise RobotError('EVENT_INVALID', 'MQTT 载荷不是有效 JSON。')
    if not isinstance(payload, dict): raise RobotError('EVENT_INVALID', 'MQTT 信封必须为对象。')
    for field in ('eventId', 'eventType', 'schemaVersion', 'receivedTime', 'traceId'):
        if not isinstance(payload.get(field), str) or not payload[field].strip():
            raise RobotError('EVENT_INVALID', 'MQTT 信封缺少非空 ' + field + '。')
    for field in ('robotId', 'deviceTime'):
        if field not in payload or payload[field] is not None and not isinstance(payload[field], str):
            raise RobotError('EVENT_INVALID', 'MQTT 信封的 ' + field + ' 应为字符串或 null。')
    if not isinstance(payload.get('data'), dict): raise RobotError('EVENT_INVALID', '事件 data 必须为对象。')
    timestamp(payload['receivedTime'], 'receivedTime')
    timestamp(payload['deviceTime'], 'deviceTime', True)
    topic_robot = None
    if topic != UNIFIED_TOPIC:
        if not isinstance(topic, str) or not topic.startswith(PREFIX): raise RobotError('TOPIC_INVALID', '不是允许的 MQTT Topic。')
        parts = topic[len(PREFIX):].split('/')
        if len(parts) == 3 and parts[0] == 'robots' and parts[1] and parts[2] in ROBOT_SUFFIXES:
            topic_robot = parts[1]
            if payload['robotId'] != topic_robot: raise RobotError('EVENT_INVALID', 'Topic 和信封机器人 ID 不匹配。')
        elif len(parts) == 3 and parts[0] == 'tasks' and parts[1] and parts[2] == 'events':
            if payload['data'].get('platformTaskId') != parts[1]: raise RobotError('EVENT_INVALID', 'Topic 和载荷任务 ID 不匹配。')
        else: raise RobotError('TOPIC_INVALID', '不是允许的 MQTT Topic。')
    data_robot = payload['data'].get('robotId')
    if payload['eventType'] == 'ROBOT_STATE_CHANGED' and data_robot is None:
        data_robot = payload['data'].get('id')
    if data_robot is not None and payload['robotId'] is not None and data_robot != payload['robotId']:
        raise RobotError('EVENT_INVALID', '信封和 data 机器人 ID 不匹配。')
    # Unknown event types, versions and new fields remain readable; do not treat them as success.
    return {'topic': topic, 'event': payload, 'requiresHttpConfirmation': True,
            'notice': '变化消息可能延迟或乱序，不能替代关键任务/控制结果的 HTTP 核实。'}

class EventFilter:
    def __init__(self, authorized_robot_ids, capacity=5000):
        self.authorized = set(authorized_robot_ids)
        self.capacity = capacity
        self.seen = OrderedDict()
        self.counts = {'accepted': 0, 'duplicate': 0, 'unauthorized': 0, 'invalid': 0}

    def accept(self, topic, payload):
        try: parsed = parse_event(topic, payload)
        except RobotError:
            self.counts['invalid'] += 1
            return None
        event = parsed['event']
        if event['robotId'] not in self.authorized:
            self.counts['unauthorized'] += 1
            return None
        if event['eventId'] in self.seen:
            self.counts['duplicate'] += 1
            return None
        self.seen[event['eventId']] = True
        if len(self.seen) > self.capacity: self.seen.popitem(last=False)
        self.counts['accepted'] += 1
        return parsed
