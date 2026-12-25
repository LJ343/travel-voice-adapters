"""Read-only AMap evidence for the Hermes travel server. No client-provided URLs or coordinates."""
import asyncio
import logging
import math
import os
from pathlib import Path
import re
import time

from dotenv import dotenv_values
import httpx
from local_places import CATALOG, distance

MODES = {"walking": "步行", "driving": "驾车", "bicycling": "骑行", "transit": "公交地铁"}
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["mode"],
    "oneOf": [{"required": ["destination"]}, {"required": ["nearby"]}],
    "properties": {
        k: {"type": "string", "minLength": 1, "maxLength": 80, "description": v}
        for k, v in {
            "city": "明确的起点城市或单独查地址所在城市，如上海。未指定可省略。",
            "origin": "起点地标全称。这里/当前位置/终端、省略均表示设备。查地址无需起点。",
            "destination": "指定终点或要查地址的地点全名。与 nearby 二选一。",
            "destination_city": "终点与起点城市不同时填写终点城市。",
            "nearby": "找最近的类别，如火车站、公交站、公园、药店。不要加最近、附近或地名。",
        }.items()
    }
}
SCHEMA["properties"]["mode"] = {"enum": [*MODES, "distance", "address", "nearby"],
    "description": "公交地铁 transit，步行 walking，骑行 bicycling，开车打车或未指定走法 driving，仅问直线远近 distance，查地点地址 address，查附近哪家最近 nearby。"}
TYPES = {"火车站": "150200", "铁路车站": "150200", "火车站点": "150200",
         "公交站": "150700", "公交车站": "150700", "地铁站": "150500"}
DEVICE = next(x for x in CATALOG["places"] if "设备" in x[4])
HERE = {"", "这里", "这儿", "我", "我的位置", "当前位置", "终端位置", "当前终端", *DEVICE[5], DEVICE[0]}
CLOSED = re.compile("停运|暂停营业|暂停开放|建设中|已关闭|在建|未开放|货运站")
BASE = "https://restapi.amap.com/v5/"


class Unclear(Exception):
    pass


class Ambiguous(Unclear):
    pass


def point(p):
    lon, lat = map(float, p["location"].split(","))
    if not (70 < lon < 140 and 0 < lat < 56):
        raise ValueError()
    return p["name"], lat, lon


def meters(a, b):
    return round(distance(point(a), point(b)) * 1000)


def length(n):
    return f"{n}米" if n < 1000 else f"{n / 1000:.1f}公里"


def usable(p):
    return p.get("location") and p.get("name") and not CLOSED.search(p["name"])


def pick(rows, name, city):
    generic = name in ("人民广场", "火车站", "汽车站", "市中心", "市政府", "机场", "高铁站", "城站")
    if not name or name.removesuffix("市") == city.removesuffix("市") or (not city and generic):
        raise Ambiguous("请确认所在城市和具体地标全名。")
    ps = [p for p in rows if usable(p) and (not city or not p.get("cityname")
          or city.removesuffix("市") == str(p["cityname"]).removesuffix("市"))]
    def short(s):
        s = re.sub(r"[\s()（）]", "", s)
        if city:
            prefix = city.removesuffix("市")
            s = s.removeprefix(prefix + "市" if s.startswith(prefix + "市") else prefix)
        return s
    if re.search(r".+(?:火车站|高铁站)$", name):
        station = re.sub(r"(?:火车|高铁)站$", "站", short(name))
        rail = [p for p in ps if p.get("typecode") == TYPES["火车站"] and
                re.sub(r"(?:火车|高铁)站$", "站", short(p["name"])) == station]
        if rail:
            ps = rail
            name = rail[0]["name"]
        else:
            ps = [p for p in ps if not p.get("typecode") or p.get("typecode") == TYPES["火车站"]]
    # An address hit, branch name or gate is not the requested landmark.
    # Treat a parent scenic area's named POI separately from its facilities.
    def scenic(p):
        return str(p.get("typecode", "")).startswith("11")

    key = short(name)
    if not key:
        raise Ambiguous("请确认所在城市和具体地标全名。")
    exact = [p for p in ps if short(p["name"]) == key]
    if generic and not exact:
        raise Ambiguous("请确认所在城市和具体地标全名。")
    matches = exact
    if matches and any(scenic(p) for p in matches):
        # A district label can duplicate a named attraction at a different centroid.
        matches = [p for p in matches if not str(p.get("typecode", "")).startswith("19")]
        # Prefer a specific attraction over a generic scenic label only within one district.
        typed = [p for p in matches if scenic(p) and p.get("typecode") != "110000"]
        if (typed and all(scenic(p) for p in matches) and matches[0].get("adcode")
                and len({p.get("adcode") for p in matches}) == 1):
            matches = typed
    if not matches and len(key) >= 2:
        matches = [p for p in ps if scenic(p) and
                   re.sub(r"(?:博物院|博物馆|风景名胜区|风景区|景区)$", "", short(p["name"])) == key]
    if not matches:
        children = []
        for p in ps:
            if not scenic(p):
                continue
            parent, sep, child = short(p["name"]).rpartition("-")
            # Without a city argument, only strip the candidate's own city prefix.
            # Keep all matching cities in contention for the distance check below.
            if not city and isinstance(p.get("cityname"), str):
                region = p["cityname"].removesuffix("市")
                if region and not key.startswith(region):
                    parent = parent.removeprefix(region + "市" if parent.startswith(region+"市") else region)
            if not sep or not child or re.search("入口|出口|停车场|售票处|游客中心|码头|出入口", child):
                continue
            area = re.sub(r"(?:风景名胜区|旅游风景区|风景区|旅游区|景区)$", "", parent)
            if key == child or (area and key.startswith(area) and len(key) >= len(area)+2
                                and child.startswith(key[len(area):])):
                children.append(p)
        matches = children
    if not matches and len(key) >= 2:
        # Accept only qualified aliases. Never match arbitrary substrings of addresses.
        matches = [p for p in ps if short(p["name"]).replace("-", "") == key.replace("-", "")]
    if not matches:
        if ps:
            raise Ambiguous("检索结果与指定地点名称不完全一致，请补充地标全名或所在区县。")
        raise Unclear("没有核实到指定地点，请补充城市和地标全名。")
    p = matches[0]
    if any(meters(p, other) > 500 for other in matches[1:]):
        raise Ambiguous("有多个同名或相似地点，请补充所在城市、区县或门店名。")
    return p


def first_near(rows, origin, kind, radius):
    code = TYPES.get(kind)
    ps = [p for p in rows if usable(p) and
          (not code or str(p.get("typecode")) == code) and meters(origin, p) <= radius]
    if kind == "酒店":
        ps = [p for p in ps if re.search("酒店|宾馆|饭店",p["name"]) and not re.search(
            "民宿|公寓|青旅|旅舍|客栈|餐饮|停车场|入口|出口|宴会厅",p["name"])
              and (not p.get("typecode") or str(p["typecode"]).startswith("1001"))]
    if not ps:
        raise Unclear("在本次搜索范围内没有核实到符合条件的地点，请提供具体名称。")
    return min(ps, key=lambda p: meters(origin, p))


def transit_steps(path):
    parts = []
    for segment in path["segments"]:
        walk = int((segment.get("walking") or {}).get("distance") or 0)
        if walk:
            parts.append(f"步行约{length(walk)}")
        lines = (segment.get("bus") or {}).get("buslines") or []
        if lines:
            line = lines[0]
            parts.append(f"在{line['departure_stop']['name']}乘{line['name']}，到{line['arrival_stop']['name']}下车")
        elif any(segment.get(k) for k in ("railway", "taxi", "busline")):
            raise Unclear("涉及其他交通方式，未能核实完整公交换乘方案。")
    if not any("乘" in s for s in parts):
        raise Unclear("没有查到可核实的公交或地铁线路。")
    return "，".join(parts)


def route_text(route, mode):
    transit = mode == "transit"
    paths = route.get("transits" if transit else "paths")
    if not paths:
        raise Unclear("未查到指定方式的可用路线，请换一种方式。")
    p = paths[0]
    sec = int((p.get("cost") or {}).get("duration") or p.get("duration") or 0)
    dist = int(p.get("distance") or 0)
    if not sec or not dist:
        raise Unclear("没有取得完整的路线距离和用时。")
    text = f"{MODES[mode]}路线约{length(dist)}，预计{math.ceil(sec / 60)}分钟。"
    if transit:
        first_walk = int((p["segments"][0].get("walking") or {}).get("distance") or 0)
        total_walk = int(p.get("walking_distance") or 0)
        if not total_walk:
            total_walk = sum(int((v.get("walking") or {}).get("distance") or 0) for v in p["segments"])
        if total_walk > first_walk:
            text += f"共步行约{length(total_walk)}。"
        return text + transit_steps(p) + "。班次以站牌为准。"
    # Provide landmarks for a route overview, never turn an exit into a turn-by-turn instruction.
    roads = list(dict.fromkeys(s["road_name"] for s in p.get("steps", [])
                               if s.get("road_name") and not re.search(r"出口|入口|匝道|出入口", s["road_name"])))
    if roads:
        text += "途经" + "、".join(roads[:4]) + "等路段。"
    return text


def no_key_logs(record):
    # httpx includes GET query strings in INFO records.
    return "restapi.amap.com" not in record.getMessage()


logging.getLogger("httpx").addFilter(no_key_logs)


def product_point(product):
    try:
        x,y = float(product["longitude"]),float(product["latitude"])
        if 70 < x < 140 and 0 < y < 56:
            return {"name":product.get("name",""), "address":str(product.get("address","")), "location":f"{x:.6f},{y:.6f}"}
    except (KeyError,TypeError,ValueError,OverflowError):
        pass
    return None


def same_place(rows, name, city, location):
    # Do not equate proximity with identity. A branch must also share a
    # distinctive name and be unambiguous inside the requested city.
    def compact(value):
        value = re.sub(r"[\s·()（）—-]", "", value)
        return value.replace(city.removesuffix("市"), "") if city else value
    key = compact(name)
    matches = []
    for row in rows:
        if not usable(row) or (city and row.get("cityname") and city.removesuffix("市") not in row["cityname"]):
            continue
        dist = meters(location,row)
        if dist > 400:
            continue
        label = compact(row["name"])
        if not label or re.search("停车场|入口|出口|售票处",label) and label != key:
            continue
        exact = key == label
        if not exact:
            # Only permit a hotel alias if a distinctive brand and branch match.
            if "酒店" not in key or "酒店" not in label or "民宿" in label:
                continue
            # Shared railway station or shopping-centre names do not identify a shop.
            # Require the same distinctive characters next to the property type
            # as well as a matching branch token or a street number.
            brands = set(re.findall(r"([一-龥A-Za-z0-9]{3})酒店", key))
            if not any(brand+"酒店" in label for brand in brands):
                continue
            def branch(v):
                for brand in brands:
                    v = v.replace(brand+"酒店"," ")
                return set(v[i:i+3] for i in range(len(v)-2) if " " not in v[i:i+3])
            common_numbers = set(re.findall(r"[0-9]+",location.get("address",""))) & set(re.findall(r"[0-9]+",str(row.get("address",""))))
            if not (branch(key) & branch(label) or common_numbers):
                continue
        matches.append((not exact,dist,row))
    if matches:
        best=min(matches,key=lambda item:item[:2])
        if not any(alias==best[0] and meters(row,best[2])>80 for alias,_,row in matches):
            return best[2]


class Maps:
    def __init__(self, client):
        self.client = client
        self.calls = []
        path = Path(os.getenv("XIAODE_AMAP_CONFIG", Path.home()/".config/xiaode/amap.env"))
        if path.is_symlink() or path.stat().st_mode & 0o077:
            raise OSError()
        self.key = dotenv_values(path, interpolate=False).get("AMAP_WEBSERVICE_KEY")
        if not self.key or not re.fullmatch("[a-fA-F0-9]{32}", self.key):
            raise ValueError()

    async def get(self, endpoint, **params):
        self.calls.append(endpoint)
        r = await self.client.get(BASE + endpoint, params=dict(key=self.key, **params), timeout=3.5)
        data = r.json()
        if r.status_code != 200 or data.get("status") != "1":
            raise Unclear("高德地图暂时无法查询，请稍后再试。")
        return data

    async def weather_get(self, endpoint, **params):
        # Only server-selected endpoints. Do not persist query strings containing the key.
        self.calls.append(endpoint)
        response = await self.client.get("https://restapi.amap.com/v3/" + endpoint,
                                         params=dict(key=self.key, **params), timeout=2.5)
        data = response.json()
        if response.status_code != 200 or data.get("status") != "1":
            raise Unclear("天气接口暂不可用。")
        return data

    async def weather(self, place, days, now, live=False, *, need_wind=False):
        from datetime import datetime, timedelta
        district = await self.weather_get("config/district", keywords=place, subdistrict=0)
        options = {}
        for row in district.get("districts", []):
            name, code = row.get("name", ""), row.get("adcode", "")
            if (row.get("level") in ("city", "district", "province") and re.fullmatch(r"[0-9]{6}", code)
                    and (name == place or name[-1:] in ("市", "区", "县") and name[:-1] == place)):
                options[code] = name
        if len(options) > 1:
            raise Ambiguous("有多个同名地区，请补充省市和区县。")
        if not options:
            raise Unclear("未确认天气区域。")
        code, city = next(iter(options.items()))
        data = await self.weather_get("weather/weatherInfo", city=code, extensions="base" if live else "all")
        records = [r for r in data.get("lives" if live else "forecasts", []) if r.get("adcode") == code]
        if len(records) != 1 or records[0].get("city") != city:
            raise Unclear("天气区域不匹配。")
        info = records[0]
        issued = datetime.strptime(info["reporttime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=now.tzinfo)
        if not timedelta(0) <= now-issued <= timedelta(hours=2 if live else 18):
            raise Unclear("天气数据不够新。")

        def temperature(value):
            if not re.fullmatch(r"-?\d{1,2}(?:\.\d+)?", str(value)) or not -90 <= float(value) <= 65:
                raise Unclear("气温数据缺失。")
            return f"{value}℃"

        def condition(value):
            if not re.fullmatch(r"[一-龥转到~\-]{1,18}", str(value)):
                raise Unclear("天气现象缺失。")
            return value

        def wind(row, prefix):
            if not need_wind:
                return ""
            direction = row.get(prefix + "wind" if prefix else "winddirection")
            strength = str(row.get(prefix + "power" if prefix else "windpower", "")).strip()
            if (not isinstance(direction, str) or not re.fullmatch(r"(?:[东西南北]{1,3}风?|无持续风向|旋转不定)", direction)
                    or not re.fullmatch(r"(?:[<>≤≥]?\d{1,2}|\d{1,2}[-~至]\d{1,2})级?", strength)):
                raise Unclear("缺少风向或风力资料。")
            if direction[-1] in "东西南北":
                direction += "风"
            return f"，{direction}{strength.removesuffix('级')}级"

        lines = []
        if live:
            if issued.date() != now.date() or days != [now.date().isoformat()]:
                raise Unclear("非当日实况。")
            humidity = int(info["humidity"])
            if not 0 <= humidity <= 100:
                raise Unclear("湿度无效。")
            lines.append(f"{city} {issued:%Y-%m-%d %H:%M} 实况，{condition(info['weather'])}，"
                         f"气温{temperature(info['temperature'])}，相对湿度{humidity}%{wind(info, '')}。")
        else:
            for day in days:
                matches = [c for c in info.get("casts", []) if c.get("date") == day]
                if len(matches) != 1:
                    raise Unclear("缺少指定日期预报。")
                c = matches[0]
                lines.append(f"{city} {day} 预报，白天{condition(c['dayweather'])}，{temperature(c['daytemp'])}{wind(c, 'day')}，"
                             f"夜间{condition(c['nightweather'])}，{temperature(c['nighttemp'])}{wind(c, 'night')}。")
        return dict(city=city, adcode=code, issued=info["reporttime"], lines=lines)

    async def resolve(self, name, city):
        args = dict(region=city, city_limit="true") if city else {}
        rows = (await self.get("place/text", keywords=name, page_size=12, **args))["pois"]
        return pick(rows, name, city)

    async def resolve_product(self, product, city):
        # The travel result supplies the hint. Never use model coordinates as route endpoints.
        name = str(product["name"]).strip()
        region = dict(region=city,city_limit="true") if city else {}
        rows = (await self.get("place/text", keywords=name, page_size=15, **region))["pois"]
        location = product_point(product)
        if not location:
            return pick(rows, name, city)
        match = same_place(rows, name, city, location)
        if match:
            return match
        nearby = (await self.get("place/around", location=location["location"],
                    radius=450, page_size=25, sortrule="distance", keywords="酒店" if "酒店" in name else name))["pois"]
        match = same_place(nearby, name, city, location)
        if not match:
            raise Ambiguous("请确认具体门店或地标地址。")
        return match

    async def search(self, args, reference=None):
        mode, city = args["mode"], args.get("city", "").strip()
        if "市" in city and not city.endswith("市"):
            city = city.split("市")[0] + "市"
        kind = re.sub(r"^(?:离我|最近的?|附近的?)+", "", args.get("nearby", "").strip())
        name = args.get("origin", "").strip()
        dest = None

        async def destination():
            region = args.get("destination_city", city)
            if reference:
                return await self.resolve_product(reference, region)
            return await self.resolve(args["destination"].strip(), region)

        if name in HERE and (mode != "address" or kind):
            if city and city.removesuffix("市") != "嘉兴":
                raise Ambiguous("请提供您在该城市的具体出发地点。")
            origin = dict(name=DEVICE[0], location=f"{DEVICE[2]},{DEVICE[1]}", adcode="330402", cityname="嘉兴市")
        elif kind:
            origin = await self.resolve(name, city)
        elif mode != "address" and "destination" in args:
            # Both names are known. Await both tasks within the shared map deadline.
            origin, dest = await asyncio.gather(self.resolve(name, city), destination(), return_exceptions=True)
            for point_result in (origin, dest):
                if isinstance(point_result, BaseException):
                    raise point_result
        if "nearby" in args and not kind:
            raise Unclear("请说明要找哪一类地点。")
        if kind:
            if kind in ("高铁站", "动车站"):
                raise Unclear("地图不能单独确认高铁停靠，请提供车票上的站名或查询具体车次。")
            radius = 25000 if kind in ("火车站", "铁路车站", "机场") else 10000
            terms = dict(types=TYPES[kind]) if kind in TYPES else dict(keywords=kind)
            if kind == "酒店":
                terms = {"types":"100100"}
            rows = (await self.get("place/around", location=origin["location"], sortrule="distance",
                                   radius=radius, page_size=25, **terms))["pois"]
            dest = first_near(rows, origin, kind, radius)
        elif dest is None:
            dest = await destination()
        if mode in ("address", "nearby"):
            address = "".join(str(dest.get(k) or "") for k in ("cityname","adname","address"))
            label = f"{dest['name']}，{address}。" if dest.get("address") else f"{dest['name']}，未核实到详细地址。"
            if kind:
                return (f"从{origin['name']}出发，高德周边结果中直线最近的是{label}"
                        f"直线距离约{length(meters(origin, dest))}。")
            return label
        straight = meters(origin, dest)
        start = f"从{origin['name']}出发，"
        if kind:
            start += f"高德周边结果中直线最近的是{dest['name']}，约{length(straight)}。"
        else:
            start += f"到{dest['name']}，"
        if mode == "distance" or straight < 10:
            return start if kind else start + f"直线约{length(straight)}。"
        opts = dict(origin=origin["location"], destination=dest["location"], show_fields="cost")
        if mode == "transit":
            opts.update(city1=origin["adcode"], city2=dest["adcode"])
        path = "direction/" + ("transit/integrated" if mode == "transit" else mode)
        data = await self.get(path, **opts)
        return start + route_text(data["route"], mode)


async def query(client, args, *, reference=None):
    start = time.monotonic()
    maps = None
    result = {"role": "evidence", "query": args}
    try:
        async with asyncio.timeout(7):
            maps = Maps(client)
            result.update(answer=await maps.search(args, reference) if reference else await maps.search(args), source="高德地图")
    except Ambiguous as exc:
        result.update(answer=str(exc), clarify_location=True)
    except Unclear as exc:
        result.update(answer=str(exc), unavailable=True)
    except (TimeoutError, httpx.HTTPError, OSError, ValueError, TypeError, AttributeError, KeyError, IndexError):
        result.update(answer="暂时无法核实地图信息，请稍后再试。", unavailable=True)
    # Operational counts only. Never record the request URL, API key or raw response.
    result.update(api_calls=maps.calls if maps else [], elapsed_ms=round((time.monotonic() - start) * 1000))
    return result
