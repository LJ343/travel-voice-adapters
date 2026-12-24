#!/usr/bin/env python3
"""Bounded MQTT 3.1.1 subscriber. Never publishes business or MQTT messages."""
import argparse
import json
import sys
import time
import uuid
from api_client import ApiClient, Platform, RobotError, DEFAULT_CONFIG, load_config
from mqtt_events import EventFilter, PREFIX, ROBOT_SUFFIXES

HOST, PORT = 'mqtt.example.invalid', 1883

def emit(value): print(json.dumps(value, ensure_ascii=False, allow_nan=False), flush=True)

def mqtt_config(config):
    supplied = config.get('mqtt')
    if not isinstance(supplied, dict): raise RobotError('MISSING_MQTT_CREDENTIALS', '凭证配置缺少独立 mqtt 对象。')
    if supplied.get('host', HOST) != HOST or supplied.get('port', PORT) != PORT:
        raise RobotError('MQTT_ENDPOINT_INVALID', '只允许已配置的 MQTT TCP 地址和端口。')
    for name in ('username', 'password'):
        value = supplied.get(name)
        if not isinstance(value, str) or not value or any(c in value for c in '\r\n\x00'):
            raise RobotError('MISSING_MQTT_CREDENTIALS', 'MQTT 用户名或密码未配置，或格式无效。')
    return supplied

def subscribe(config, duration=30, max_events=100, *, emit=emit, observer=None):
    creds = mqtt_config(config)
    # HTTP discovery is authoritative; MQTT credentials may have broader topic permissions.
    http_config = {**config, 'get_retries': 0, 'timeout_seconds': 5}
    platform = Platform(ApiClient(http_config, observer=observer))
    robots = platform.list_robots()
    authorized = {r['id'] for r in robots if isinstance(r, dict) and isinstance(r.get('id'), str)}
    if not authorized: raise RobotError('NO_AUTHORIZED_ROBOTS', '当前 HTTP 凭证没有可见设备，未连接 MQTT。')
    try: import paho.mqtt.client as mqtt
    except ImportError: raise RobotError('MQTT_DEPENDENCY_MISSING', '需独立虚拟环境中的 paho-mqtt>=2,<3。')
    if not hasattr(mqtt, 'CallbackAPIVersion'):
        raise RobotError('MQTT_DEPENDENCY_VERSION', '此工具需要 paho-mqtt>=2,<3。')
    client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                         client_id='hermes-' + str(uuid.uuid4()), clean_session=True,
                         protocol=mqtt.MQTTv311, transport='tcp')
    client.username_pw_set(creds['username'], creds['password'])
    client.connect_timeout = 5
    events = EventFilter(authorized)
    state = {'connected': False, 'fatal': None, 'connections': 0, 'reconnects': 0,
             'pending': {}, 'confirmed': set()}
    deadline = time.monotonic() + duration

    def on_connect(active, userdata, flags, reason_code, properties):
        if reason_code != 0:
            state['fatal'] = 'MQTT_CONNECT_REJECTED'
            return
        state['connected'] = True
        state['connections'] += 1
        state['pending'].clear()
        state['confirmed'].clear()
        # Four documented robot streams only; no broader unified device stream or publish.
        for suffix in ROBOT_SUFFIXES:
            topic = PREFIX + 'robots/+/' + suffix
            result, mid = active.subscribe(topic, qos=1)
            if result != mqtt.MQTT_ERR_SUCCESS:
                state['fatal'] = 'MQTT_SUBSCRIPTION_FAILED'
                return
            state['pending'][mid] = topic
        emit({'ok': True, 'mode': 'mqtt-subscription', 'dataSource': 'MQTT',
              'connection': state['connections'], 'authorizedRobotCount': len(events.authorized),
              'notice': '已连接并请求订阅变化主题；retain=false，随后补查当前 HTTP 快照。'})
        if time.monotonic() >= deadline: return
        try:
            # One bounded GET per connection, at most initial + three reconnects.
            refreshed = platform.list_robots()
            events.authorized = {r['id'] for r in refreshed if isinstance(r, dict) and isinstance(r.get('id'), str)}
            emit({'ok': True, 'mode': 'mqtt-reconciliation', 'dataSource': 'live_GET', 'data': refreshed,
                  'notice': '当前机器人快照；在途任务须按 platformTaskId 另行 GET 核实。'})
        except RobotError:
            # Failed authorization refresh means we must stop rather than disclose broader events.
            state['fatal'] = 'MQTT_RECONCILIATION_FAILED'

    def on_disconnect(active, userdata, flags, reason_code, properties): state['connected'] = False

    def on_subscribe(active, userdata, mid, reason_codes, properties):
        topic = state['pending'].pop(mid, None)
        if topic is None or len(reason_codes) != 1:
            state['fatal'] = 'MQTT_SUBSCRIPTION_UNCONFIRMED'
        elif any(getattr(code, 'is_failure', False) for code in reason_codes):
            state['fatal'] = 'MQTT_SUBSCRIPTION_REJECTED'
        else:
            state['confirmed'].add(topic)
            if len(state['confirmed']) == len(ROBOT_SUFFIXES):
                emit({'ok': True, 'mode': 'mqtt-subscription-confirmed', 'dataSource': 'MQTT',
                      'confirmedTopicCount': len(state['confirmed']), 'subscriptionVerified': True})

    def on_message(active, userdata, message):
        if events.counts['accepted'] >= max_events: return
        parsed = events.accept(message.topic, message.payload)
        if parsed:
            emit({'ok': True, 'mode': 'mqtt-event', 'dataSource': 'MQTT', **parsed})

    client.on_connect, client.on_disconnect, client.on_message = on_connect, on_disconnect, on_message
    client.on_subscribe = on_subscribe
    try:
        client.connect(HOST, PORT, keepalive=30)
        while time.monotonic() < deadline and events.counts['accepted'] < max_events and not state['fatal']:
            rc = client.loop(timeout=min(1.0, max(0.01, deadline - time.monotonic())))
            if rc != mqtt.MQTT_ERR_SUCCESS:
                if state['reconnects'] >= 3:
                    state['fatal'] = 'MQTT_RECONNECT_LIMIT'
                    break
                state['reconnects'] += 1
                time.sleep(min(2 ** (state['reconnects'] - 1), max(0, deadline - time.monotonic())))
                if time.monotonic() >= deadline: break
                try: client.reconnect()
                except OSError: continue
        if not state['fatal'] and state['connections'] == 0: state['fatal'] = 'MQTT_CONNECT_TIMEOUT'
        if not state['fatal'] and len(state['confirmed']) != len(ROBOT_SUFFIXES): state['fatal'] = 'MQTT_SUBSCRIPTION_UNCONFIRMED'
        if not state['fatal'] and not state['connected']: state['fatal'] = 'MQTT_CONNECTION_LOST'
        if state['fatal']: raise RobotError(state['fatal'], 'MQTT 连接、订阅确认或 HTTP 快照核实失败；订阅已停止。')
        emit({'ok': True, 'mode': 'mqtt-summary', 'dataSource': 'MQTT',
              'counts': events.counts, 'connections': state['connections'],
              'confirmedTopicCount': len(state['confirmed']), 'subscriptionVerified': True,
              'notice': '有界只读订阅已结束，没有发布消息或下发任务。'})
    except OSError: raise RobotError('MQTT_NETWORK_ERROR', 'MQTT 连接失败；未发布业务消息。')
    finally:
        client.disconnect()
        client.loop(timeout=0.1)

def main(argv=None):
    parser = argparse.ArgumentParser(description='有界只读 MQTT 订阅；不发送任务，不发布消息。')
    parser.add_argument('--config', default=str(DEFAULT_CONFIG))
    parser.add_argument('--duration', type=int, default=30, help='订阅秒数，1 至 300')
    parser.add_argument('--max-events', type=int, default=100, help='最多输出事件数，1 至 1000')
    args = parser.parse_args(argv)
    try:
        if not 1 <= args.duration <= 300 or not 1 <= args.max_events <= 1000:
            raise RobotError('PARAMETERS_INVALID', 'duration 应为 1 至 300 秒，max-events 应为 1 至 1000。')
        subscribe(load_config(args.config), args.duration, args.max_events)
        return 0
    except RobotError as error:
        emit({'ok': False, 'submitted': False, 'error': error.as_dict()})
        return 2
    except (ValueError, TypeError, KeyError, AttributeError):
        emit({'ok': False, 'submitted': False, 'error': {'code': 'LOCAL_ERROR', 'message': 'MQTT 本地配置或依赖处理失败。'}})
        return 2

if __name__ == '__main__': sys.exit(main())
