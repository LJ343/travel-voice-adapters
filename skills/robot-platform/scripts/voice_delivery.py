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
    if old.get('check_intent') and (_ACK.fullmatch(value) or re.fullmatch(
            r'(?:我)?(?:要|需要)|(?:请|让|要|需要)?(?:机器人)?(?:送|配送|送来|送过来|送一下)', value)):
        prompt = '从哪里取，送到哪里？'
        return dict(ask=prompt, draft=dict(robot=old['robot'], cargo='物品', prompt=prompt))
    if old and _ACK.fullmatch(value):
        return dict(ask=old['prompt'], draft=old)
    if _CONFIRM.fullmatch(value):
        if old.get('binding'):
            return dict(route=old, confirm=True)
        return dict(ask='当前没有已核对的配送路线，未下发。', draft=None)
    if old.get('slot') and (point := _point_reply(old, value)):
        return dict(route={**old, old['slot']:point})
    if old.get('need_device') and (number := re.fullmatch(rf'第?({intent.ROBOT_NUMBER})(?:号|台)?', value)):
        return dict(route={**old, 'robot':'配送机器人' + number[1]})
    device = _DEVICE.match(value)
    robot = device['robot'] if device else old.get('robot')
    # A personal wish does not authorize reusing either point or a prior confirmation.
    if (not device and re.fullmatch(r'(?:我|我们)?(?:想要|想|要|想去|打算)?(?:吃|喝)[\u4e00-\u9fff]{1,8}', value)
            and not re.search(r'附近|周边|哪|推荐|多少|价格|怎么样|好不好|不用|不要|不想|餐厅|饭店|地址|路线|怎么|配送|机器人|送到|点餐|外卖|查询', value)):
        if not robot:
            return dict(converse=True)
        prompt = '您是想让机器人配送吗？'
        return dict(ask=prompt, draft=dict(robot=robot, check_intent=True, prompt=prompt))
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
    route = _ROUTE.fullmatch(value) or re.fullmatch(r'(?:从|在|到|去)?' + intent._PICKUP_ROUTE, value)
    if route and not any(intent._ORDERED_DELIVERY_CONSTRAINT.search(x) for x in route.groups()):
        return dict(route=dict(robot=robot, cargo=old['cargo'], **route.groupdict()))
