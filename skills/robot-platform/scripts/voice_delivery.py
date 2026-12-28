"""One short-lived voice draft per session. Only complete, checked routes can execute."""
import re

import robot_intent as intent
from robot_fastpath import _point_reply

_LARGE = r"(?:大件(?:物品|行李|货物)?|行李(?:箱|包)?|拉杆箱|背包|双肩包|旅行箱|旅行包|大箱子|大件包裹)"

_DEVICE = re.compile(rf'(?:请|麻烦)?(?:我要|要|用|让|安排|叫)?(?P<robot>{intent._DELIVERY_NAME})[，,、]?')
_GENERAL = re.compile(r'(?:请|麻烦)?(?:帮我|给我)?(?:让|用|叫|安排|调度|派)?(?:一?[个台])?(?:空闲的?)?机器人[，,、]?')
_CARGO = re.compile(
    r'(?:请)?(?:帮我|给我)?(?:配送|送)(?P<cargo>餐|货|物品|包裹|东西|'
    r'[一二两三四五六七八九十0-9]{0,3}[份个件袋盒箱杯瓶][\u4e00-\u9fffA-Za-z0-9]{1,10}|[一-龥]{2,8})')
_ROUTE = re.compile(r'(?:从|在)?(?P<pickup>[\w#·-]{1,40}?)(?:配送|送)(?:到|往|至|去)(?P<destination>[\w#·-]{1,40})')
_ACK = re.compile(r'嗯+|好[的啊]?|是的?|对的?|确认')
_CONFIRM = re.compile(r'(?:请)?确认(?:开始)?配送')


def advance(text, previous):
    """Return a clarification or a candidate for fresh catalogue resolution, never a POST."""
    if len(text) > 160:
        return
    value = re.sub(r'\s+', '', text).rstrip('。！!')
    if re.fullmatch(r'(?:不用|不要|别|不必)(?:再)?(?:让|叫|安排)(?:配送)?机器人(?:给我|帮我)?(?:送|配送)[一-龥]{1,12}了?', value):
        return dict(ask='好的，本轮不安排新的配送。', draft=None)
    if not value or any(check(value) for check in (
            intent._future, intent._preview, intent._query_only, intent._negated_operation, intent._unsupported_text)):
        return
    if re.search(r'模拟|演示|测试|假设|如果|翻译|复述|举例|[吗么呢？?]$|取消|别送|不要', value):
        return
    old = previous or {}
    if old.get('wish') and re.fullmatch(r'(?:请|我)?(?:需要|要|让|请|用)?(?:配送)?机器人(?:配送|送|送来|送过来)', value):
        return dict(lookup=dict(robot='配送机器人',cargo=old['wish']))
    if old.get('check_intent') and (_ACK.fullmatch(value) or re.fullmatch(
            r'(?:我)?(?:要|需要)|(?:请|让|要|需要)?(?:机器人)?(?:送|配送|送来|送过来|送一下)', value)):
        prompt = '从哪里取，送到哪里？'
        return dict(ask=prompt, draft=dict(robot=old['robot'], cargo='物品', prompt=prompt))
    if old.get('prompt') and _ACK.fullmatch(value):
        return dict(ask=old['prompt'], draft=old)
    if _CONFIRM.fullmatch(value):
        if old.get('delivery_submitted'):
            return dict(ask='上一笔配送已提交，本轮未下发新任务。', draft=None)
        if old.get('offered_destination'):
            return dict(route=dict(robot=old['robot'], cargo=old['cargo'], pickup=old['pickup'],
                                   destination=old['offered_destination'], directories=old['directories']))
        if old.get('binding'):
            return dict(route=old, confirm=True)
        return dict(ask='当前没有已核对的配送路线，未下发。', draft=None)
    if old.get('slot') and (point := _point_reply(old, value)):
        if old.get('directories'):
            names = [name for name in old['choices'] if _point_reply({'choices':[name]}, value)]
            if len(names) != 1:
                return dict(ask=old['prompt'],draft=old)
            point = names[0]
        return dict(route={**old, old['slot']:point})
    if old.get('slot') and old.get('robot') == '配送机器人':
        specified = intent.bare_delivery_name(value)
        if number := re.fullmatch(rf'第?({intent.ROBOT_NUMBER})(?:号|台)?', value):
            specified = '配送机器人' + number[1]
        if specified:
            return dict(ask=old['prompt'], draft={**old, 'robot':specified, 'robot_ids':None})
    if old.get('need_device') and (number := re.fullmatch(rf'第?({intent.ROBOT_NUMBER})(?:号|台)?', value)):
        return dict(route={**old, 'robot':'配送机器人' + number[1]})
    if old.get('shops') and value in old['shops']:
        return dict(lookup=dict(robot=old['robot'], cargo=old['cargo'], specified=value,
                                destination=old.get('requested_destination')))
    if old.get('directories') and old.get('pickup'):
        repeat = _ROUTE.fullmatch(value)
        if repeat and repeat['pickup'] == old['pickup'] and not old.get('offered_destination'):
            value = repeat['destination']
        spoken = re.sub(r'^(?:请)?(?:配送|送)(?:到|至|往)', '', value)
        dest = _point_reply(old, spoken)
        if dest and old.get('offered_destination'):
            return dict(ask=old['prompt'], draft=old)
        if dest:
            labels = [label for label in old['choices'] if _point_reply({'choices':[label]}, spoken)]
            dest = labels[0] if len(labels) == 1 else None
        if dest and not re.search(r'不|取消|改为|别|暂停|确认',spoken):
            return dict(route=dict(robot=old['robot'], cargo=old['cargo'], pickup=old['pickup'],
                                   destination=dest, directories=old['directories']))
    device = _DEVICE.match(value)
    generic = _GENERAL.match(value) if not device else None
    if generic:
        rest = value[generic.end():]
        # A loaded baggage carrier accepts a single target. Never translate
        # a request to collect a bag into an empty CALL or a courier job.
        if re.search(_LARGE, rest) and re.search('运|送|搬|取|拿', rest):
            loaded = re.fullmatch(rf'(?:把|将)已经?装好的{_LARGE}(?:送|运|配送)(?:到|往|至)([\w#·-]{{1,40}})',rest)
            if loaded and not intent._ORDERED_DELIVERY_CONSTRAINT.search(loaded[1]):
                return dict(loaded=True, direct=dict(supported=True, mode='execute', operations=[
                    dict(kind='create', action='delivery', robot='行李机器人', destination=loaded[1])]))
            return dict(ask='这件物品适合行李机器人。已经装好了吗？如果还没装，请说明要让它到哪里。',draft=None)
        if re.fullmatch(r'(?:把|将)?(?:一个|我的|这个)?包(?:送|运|配送)(?:到|往|至)[\w#·-]{1,40}',rest):
            return dict(ask='是背包等行李，还是小件物品？',draft=None)
        pair = re.fullmatch(r'(?:把|将)(?:我的|一个|一部|一份)?(?:手机|餐品?|食品|饭菜|饮料|小件物品|文件)从([\w#·-]{1,40}?)(?:送|配送)(?:到|往|至)([\w#·-]{1,40})',rest)
        if pair and not any(intent._ORDERED_DELIVERY_CONSTRAINT.search(v) for v in pair.groups()):
            return dict(direct=intent.simple_remote_delivery('配送机器人从'+pair[1]+'取件送到'+pair[2]))
        rest = re.sub(r'^(?:把|将)([\w]{1,10}?)送到',r'送\1到', rest)
        delivery = intent.simple_remote_delivery('配送机器人' + rest)
        if delivery and re.match(r'(?:在|从|到|去|前往)', rest) and re.search(r'(?:配送|送)(?:到|往|至|去)', rest):
            return dict(direct=delivery)
        call = intent.delivery_call('配送机器人' + rest)
        if call:
            call['operations'][0]['robot'] = '机器人'
            return dict(direct=call)
        if not _CARGO.fullmatch(re.split(r'(?:送)?(?:至|到|往)',rest,1)[0]):
            return

    robot = device['robot'] if device else ('配送机器人' if generic else old.get('robot'))
    # A personal wish does not authorize reusing either point or a prior confirmation.
    if (not device and re.fullmatch(r'(?:我|我们)?(?:想要|想|要|想去|打算)?(?:吃|喝)[\u4e00-\u9fff]{1,8}', value)
            and not re.search(r'附近|周边|哪|推荐|多少|价格|怎么样|好不好|不用|不要|不想|餐厅|饭店|地址|路线|怎么|配送|机器人|送到|点餐|外卖|查询', value)):
        if not robot:
            return dict(converse=True, draft=dict(wish=re.split('[吃喝]',value,1)[1]))
        prompt = '您是想让机器人配送吗？'
        return dict(ask=prompt, draft=dict(robot=robot, check_intent=True, prompt=prompt))
    if not robot:
        return
    if not generic:
        rest = value[device.end():] if device else value
    if device and not rest:
        if old.get('need_device'):
            return dict(route={**old, 'robot':robot})
        prompt = f'要让{robot}做什么？'
        return dict(ask=prompt, draft=dict(robot=robot, prompt=prompt))
    parts = re.split(r'(?:送)?(?:至|到|往)',rest,1)
    cargo = _CARGO.fullmatch(parts[0])
    if cargo:
        item = cargo['cargo']
        if re.search(_LARGE,item):
            return dict(ask='大件物品适合行李机器人。请核对设备和装载情况。', draft=None)
        if re.search(r'行李|清扫|充电|开舱|关舱|取消|暂停|回去|不送|别送|取货码|任务',item):
            return
        if len(parts) == 2:
            if not re.fullmatch(r'[\w#·-]{1,40}', parts[1]) or intent._ORDERED_DELIVERY_CONSTRAINT.search(parts[1]):
                return
            return dict(lookup=dict(robot=robot,cargo=item,destination=parts[1]))
        if item not in ('餐','货','物品','包裹','东西'):
            return dict(lookup=dict(robot=robot,cargo=item))
        prompt = f'{robot}送{item}，从哪里取，送到哪里？'
        return dict(ask=prompt, draft=dict(robot=robot, cargo=cargo['cargo'], prompt=prompt))
    if device or not old.get('cargo'):
        return
    route = _ROUTE.fullmatch(value) or re.fullmatch(r'(?:从|在|到|去)?' + intent._PICKUP_ROUTE, value)
    if route and not any(intent._ORDERED_DELIVERY_CONSTRAINT.search(x) for x in route.groups()):
        return dict(route=dict(robot=robot, cargo=old['cargo'], **route.groupdict()))
