"""Select a currently authorized available device by task and live point catalogue.

The model may suggest a business category for a missing pickup. It cannot set
the device, route, execution flag or task type via that hint.
"""
import re


class SelectionError(Exception):
    pass


def available(robot, task, types):
    return (robot.get('type') in types and robot.get('onlineStatus') == 'ONLINE'
            and robot.get('managementStatus') in ('ONLINE', 'ENABLED')
            and (robot.get('workStatus') == 'IDLE'
                 or (robot['type'] == 'DELIVERY' and robot.get('workStatus') == 'CHARGING'))
            and not robot.get('currentTaskId')
            and isinstance(robot.get('supportedTaskTypes'), list)
            and task in robot['supportedTaskTypes'] and bool(robot.get('id'))
            and (robot.get('battery') is None or (
                type(robot['battery']) in (int, float) and 0 < robot['battery'] <= 100)))


def candidates(source, task, types):
    rows = source.list_robots()
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise SelectionError('无法核对授权设备，未下发。')
    eligible = [r for r in rows if available(r, task, types)]
    if not eligible:
        raise SelectionError('暂无可接单的适用机器人，未下发。')

    def rank(r):
        level = r.get('battery')
        return (r['workStatus'] != 'IDLE', -(level or 0), r['id'])

    return sorted(eligible, key=rank)


def select(source, operation, matches, *, approved=None):
    """Check point support before ranking a robot as usable. Never retry a POST."""
    task = 'CALL' if operation['action'] == 'call' else 'DELIVERY'
    types = ('DELIVERY','BAGGAGE_TRANSPORT') if task == 'CALL' and operation['robot'] == '机器人' else ('DELIVERY',)
    if operation['robot'] == '行李机器人':
        types = ('BAGGAGE_TRANSPORT',)
    pool = candidates(source, task, types)
    if types == ('BAGGAGE_TRANSPORT',) and len(pool) != 1:
        raise SelectionError('有多台行李机器人，请指明已经装好物品的那台。')
    picked = None
    for row in pool:
        if approved is not None and row['id'] not in approved:
            continue
        if picked and picked['type'] == row['type']:
            continue
        robot = source.robot(row['id'])
        if robot.get('id') != row['id'] or not available(robot, task, types) or row['type'] != robot['type']:
            continue
        catalogue = source.options(row['id'],task)
        if not matches(catalogue, robot):
            continue
        if picked:
            raise SelectionError('有不同类型的机器人能到这个点，请说明用途或设备类型。')
        picked = robot
        if len(types) == 1:
            break
    if not picked:
        raise SelectionError('没有可接单且支持所选点位的机器人，请核对点位。')
    return picked


def product(cargo):
    return re.sub(r'^[一二两三四五六七八九十0-9]{0,3}[份个件袋盒箱杯瓶]', '', cargo)


def shop_match(name, term):
    # Match a business name from the current directory, never a configured city or shop.
    if len(term) < 2:
        return False
    return bool(re.fullmatch(r'[\w·-]*' + re.escape(term) + r'(?:专卖店|门店|商店|店|铺|吧|馆|屋|柜台|站|区|档口)?', name))


def propose(source, request, resolve):
    """Read-only. Only propose names, never assume inventory or a purchase."""
    cargo, name = request['cargo'], request['robot']
    if name == '配送机器人':
        pool = candidates(source, 'DELIVERY', ('DELIVERY',))
    else:
        chosen = resolve(source, name)
        if not available(chosen,'DELIVERY',('DELIVERY',)):
            raise SelectionError('指定设备当前不可配送，未换机。')
        pool = [chosen]
    term = product(cargo)
    hint = request.get('category', '')
    direct, suggested, points = set(), set(), {}
    for robot in pool:
        rid = robot['id']
        directory = source.options(rid,'DELIVERY')
        for option in directory['options']:
            label = option.get('name') if isinstance(option,dict) else None
            if not label or not option.get('id'):
                continue
            points.setdefault(rid,{}).setdefault(label,[]).append(option['id'])
            if shop_match(label, term):
                direct.add(label)
            elif shop_match(label, hint):
                suggested.add(label)
    names = sorted(direct or suggested)
    if request.get('specified'):
        selected = request['specified']
        if not any(selected in items for items in points.values()):
            raise SelectionError('所选门店已不在当前点位目录，请重新说明取货点。')
        names = [selected]
    draft = dict(robot=name, cargo=cargo)
    destination = request.get('destination')
    if destination:
        draft.update(requested_destination=destination)
    if not names:
        if destination:
            prompt = f'送到{destination}，从哪里取？'
            allowed = {rid:items for rid,items in points.items() if len(items.get(destination, [])) == 1}
            if not allowed:
                raise SelectionError('送达点未能唯一核实，请说具体的送达点。')
            draft.update(slot='pickup',destination=destination, directories=allowed,
                         choices=sorted({label for items in allowed.values() for label in items if label!=destination}))
        else:
            prompt = '从哪里取，送到哪里？'
    elif len(names)>1:
        prompt = '有' + '、'.join(names[:3]) + '，从哪家取？'
        draft.update(shops=names)
    else:
        pickup = names[0]
        allowed = {rid:items for rid,items in points.items()
                   if len(items.get(pickup,[])) == 1}
        if not allowed:
            raise SelectionError('同名取货点不唯一，请说明具体门店。')
        prompt = '从' + pickup + '取，送到哪里？'
        draft.update(pickup=pickup, directories=allowed,
                     choices=sorted({p for items in allowed.values() for p in items if p != pickup}))
        if destination and destination in draft['choices']:
            prompt = f'从{pickup}取，送到{destination}，请说“确认配送”。'
            draft.update(offered_destination=destination)
    return prompt, dict(draft,prompt=prompt)
