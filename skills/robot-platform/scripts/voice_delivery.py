"""One short-lived voice draft per session. Only complete, checked routes can execute."""
import re

import robot_intent as intent
from robot_fastpath import _point_reply

_DEVICE = re.compile(rf'(?:请|麻烦)?(?:我要|要|用|让|安排|叫)?(?P<robot>{intent._DELIVERY_NAME})[，,、]?')
_CARGO = re.compile(
    r'(?:请)?(?:帮我|给我)?(?:配送|送)(?P<cargo>餐|货|物品|包裹|东西|'
    r'[一二两三四五六七八九十0-9]{0,3}[份个件袋盒箱杯瓶][\u4e00-\u9fffA-Za-z0-9]{1,10})')
_ROUTE = re.compile(r'(?:从|在)?(?P<pickup>[\w#·-]{1,40}?)(?:配送|送)(?:到|往|至|去)(?P<destination>[\w#·-]{1,40})')
_ACK = re.compile(r'嗯+|好[的啊]?|是的?|对的?|确认')
_CONFIRM = re.compile(r'(?:请)?确认(?:开始)?配送')


def advance(text, previous):
    """Return a clarification or a candidate for fresh catalogue resolution, never a POST."""
    if len(text) > 160:
        return
    value = re.sub(r'\s+', '', text).rstrip('。！!')
    if not value or any(check(value) for check in (
            intent._future, intent._preview, intent._query_only, intent._negated_operation, intent._unsupported_text)):
        return
    if re.search(r'模拟|演示|测试|假设|如果|翻译|复述|举例|[吗么呢？?]$|取消|别送|不要', value):
        return
    old = previous or {}
    if old and _ACK.fullmatch(value):
        return dict(ask=old['prompt'], draft=old)
    if old.get('binding') and _CONFIRM.fullmatch(value):
        return dict(route=old, confirm=True)
    if old.get('slot') and (point := _point_reply(old, value)):
        return dict(route={**old, old['slot']:point})
    if old.get('need_device') and (number := re.fullmatch(rf'第?({intent.ROBOT_NUMBER})(?:号|台)?', value)):
        return dict(route={**old, 'robot':'配送机器人' + number[1]})
    device = _DEVICE.match(value)
    robot = device['robot'] if device else old.get('robot')
    if not robot:
        return
    rest = value[device.end():] if device else value
    if device and not rest:
        if old.get('need_device'):
            return dict(route={**old, 'robot':robot})
        prompt = f'要让{robot}做什么？'
        return dict(ask=prompt, draft=dict(robot=robot, prompt=prompt))
    cargo = _CARGO.fullmatch(rest)
    if cargo:
        item = cargo['cargo']
        prompt = f'{robot}送{item}，从哪里取，送到哪里？'
        return dict(ask=prompt, draft=dict(robot=robot, cargo=cargo['cargo'], prompt=prompt))
    if device or not old.get('cargo'):
        return
    # A change of item is conversational context only. Never infer a purchase.
    if re.fullmatch(r'我(?:想|要|想要)(?:吃|喝)[\u4e00-\u9fff]{1,8}', value):
        prompt = '需要配送的话，请说取货点和送达点。物品需要有人装入。'
        return dict(ask=prompt, draft=dict(robot=robot, cargo='物品', prompt=prompt))
    route = _ROUTE.fullmatch(value) or re.fullmatch(r'(?:从|在|到|去)?' + intent._PICKUP_ROUTE, value)
    if route and not any(intent._ORDERED_DELIVERY_CONSTRAINT.search(x) for x in route.groups()):
        return dict(route=dict(robot=robot, cargo=old['cargo'], **route.groupdict()))
