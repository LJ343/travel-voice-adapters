"""User-only query conditions. Assistant suggestions are never user consent.

The ledger covers explicit incremental constraints; unfamiliar phrasing still
goes to the model. It never extracts prices or URLs from assistant messages.
"""
import re
from datetime import date, timedelta
from functools import cached_property
from typing import NamedTuple

from .grounding import USER_LOCATION, airport_facts, deployment_search_hint

NUMBERS = {c: i for i, c in enumerate("零一二三四五六七八九")}
NUMBERS.update({"两": 2, "十": 10})
TRANSPORT = {"search_flight", "search_train"}
HOTELS = {"search_hotel", "search_marriott_hotel"}
DEFAULT_DEPARTURE_CITY = "嘉兴"
DEFAULT_FLIGHT_ORIGIN = "嘉兴南湖机场"
MODE_TO_TOOL = {"飞机": "search_flight", "火车": "search_train", "高铁": "search_train", "动车": "search_train"}
MODE_QUESTIONS = {
    "search_flight": "您想坐飞机去哪里？未指定出发地时，我会按嘉兴查询。",
    "search_train": "您想坐火车去哪里？未指定出发地时，我会按嘉兴查询。",
}
INTERCITY_DESTINATION_QUESTION = "您想去哪个城市？也可以一起告诉我出发日期。"
DEFAULT_SITE_PROMPT = "您要去哪里？"
DEVICE_ORIGIN = (
    r"(?:这里|这儿|这边|(?:你|您)(?:们)?(?:现在|目前)?(?:所在(?:的)?地方|所在地|在的地方|这(?:里|儿|边))"
    r"|(?:浙江省)?(?:嘉兴市?)?南湖区|(?:嘉兴市?)?(?:中国航信|中航信)(?:嘉兴)?云数据中心(?:示例路1001号)?|示例路1001号)"
)
DEVICE_ORIGIN_REPLY = re.compile(rf"从{DEVICE_ORIGIN}(?:出发)?[。！？!?\s]*")
PERSONAL_ORIGIN = r"(?:我|我们)(?:现在|目前)?(?:所在(?:的地方)?|在的地方)"
PERSONAL_ORIGIN_REPLY = re.compile(rf"从{PERSONAL_ORIGIN}(?:出发)?[。！？!?\s]*")
ORIGIN_BEFORE_ROUTE = r"(?=(?:出发)?(?:去|到|前往))"
ORIGIN_PROMPT = re.compile(r"(?:从哪.{0,10}出发|出发地.{0,8}(?:哪|哪里))")
UNSPECIFIED_TRIP = re.compile(
    r"(?:(?:我|我们|咱们)(?:现在)?(?:想|要|准备|打算)?|想|要)(?:出去|出门)(?:玩|旅游|旅行)(?:一下)?[。！!吧呀啊\s]*"
)
MODE_CHOICE_PROMPT = re.compile(r"(?:飞机还是(?:火车|高铁)|(?:火车|高铁)还是飞机)(?:呢|呀)?[？?。！!\s]*$")
ROUTE_FRAGMENT = r"不是|是不是|没有|有没有|难道|能否|能不能|不去|不坐|别去|(?:吗|么)$"
ARRIVAL_COMPARISON = r"(?:谁|哪个|哪种)(?:会|能)?(?:最早|更早|最快|先|更快)(?:能)?到(?:达)?|(?:最快|更早|最早)到(?:达)?"
COMPARE_TRANSPORT = "compare_transport"
COMPARE_DESTINATION_QUESTION = "您想比较哪两个方案？如果是出行，告诉我目的地就可以。"
COMPARE_DESTINATION_WITH_DEFAULT = COMPARE_DESTINATION_QUESTION + "没指定日期，我按现在出发比较飞机和火车。"
COMPARE_DESTINATION_RETRY = "您要去哪个城市？没指定日期，我按现在出发比较飞机和火车。"
CITY_NAMES = (
    r"北京|上海|西安|嘉兴|杭州|广州|深圳|厦门|成都|重庆|南京|苏州|宁波|武汉|天津|合肥|"
    r"郑州|青岛|济南|长沙|昆明|贵阳|福州|南昌|海口|三亚|乌鲁木齐|兰州|沈阳|大连|哈尔滨|"
    r"长春|太原|石家庄|珠海|温州|台州|金华|无锡|常州|南通|徐州|南宁|桂林|西宁|银川|呼和浩特|"
    r"香港|澳门|台北"
)
CITY_NAME = re.compile(rf"(?:{CITY_NAMES}|[\u4e00-\u9fff]{{2,8}}市)(?:市)?")
DINING = r"美食|小吃|餐厅|餐馆|饭店|面馆|烧烤|堂食|吃饭|吃午饭|吃晚饭|好吃的|家常菜|本地菜|杭帮菜|菜馆|粽子|酱鸭|泡馍|肉夹馍"
GROUND = r"怎么走|怎么去|如何去|如何前往|出行方式|出行方案|交通方案|交通方式|导航|公交|地铁路线|打车|网约车|自驾"
OTHER_SEARCH = r"航班|机票|飞机票|火车(?!站)|高铁(?!站)|车票|酒店|宾馆|民宿|住宿|景点|门票|游玩|攻略|行程|演出|套餐|团购|优惠券|接送机|租车|包车|营业公告|露营|营地"
TRAVEL_SEARCH = (
    OTHER_SEARCH + "|" + DINING + "|" + GROUND
    + r"|旅行|旅游|出游|出差|出行|航站楼|值机|退改签|机场(?:信息|代码|叫什么|位置|在哪里|在哪)"
      r"|怎么玩|哪里好玩|免票|开放|营业|景区|音乐喷泉|上网卡|邮轮|签证|保险"
)
FORECAST_TRAVEL = OTHER_SEARCH + "|" + DINING + "|" + GROUND + r"|签证|上网卡|保险|邮轮"
WEATHER_FOLLOWUP = re.compile(
    rf"(?:那|改成|换成|看|查)?(?:今天|明天|后天|大后天|今晚|明晚|下周)(?:呢|的呢|的|吧)?[。？?\s]*"
    rf"|(?:那)?{CITY_NAME.pattern}(?:呢|的呢|怎么样)[。？?\s]*"
)
WEATHER_DATE_RANGE = re.compile(r"星期|周[一二三四五六日末天]|(?:本|这|下)周|未来|接下来|连续|明后天|明日|下个?月|\d+天后|[日至号]至|到\d")
DEFAULT_WEATHER_WORDS = re.compile(
    r"(?:请问|请|给我|帮我|查一下|查查|查|看看|看下|看|想知道|告诉我|一下|现在|目前|此刻|"
    r"我所在的地方|我所在地|我这里|我这儿|我这边|本地|当地|这里|这儿|这边|这|"
    r"天气|预报|实况|气温|风力|空气质量|情况|怎么样|怎样|如何|好不好|咋样|好|多少(?:度)?|"
    r"会不会|有没有雨|下雨|下雪|会|的|吗|呢|呀|啊|吧|[，。！？,.!?\s])+"
)
DATE_EXPRESSION = (
    r"\d{4}年\d{1,2}月\d{1,2}[日号]?|\d{4}[-/]\d{1,2}[-/]\d{1,2}"
    r"|\d{1,2}月\d{1,2}[日号]?|大后天|后天|明天|今天|明晚|今晚"
)
IMMEDIATE_DEPARTURE = re.compile(
    r"(?<!不)(?<!不是)(?<!别)(?<!不要)(?:现在|马上|立刻|这会儿)\s*(?:就|要|准备)?\s*"
    r"(?:出发|动身|启程|去|前往|飞往|飞到|从[\u4e00-\u9fffA-Za-z]{2,18}?(?:出发|去|到|前往))"
)
IMMEDIATE_REPLY = re.compile(r"(?:就)?(?:现在|马上|立刻|这会儿)(?:\s*(?:就)?(?:出发|走))?[。！？!?呀啊吧\s]*")
TRANSPORT_RECOMMENDATION = re.compile(
    r"(?:那就|那|请)?(?:你|给我|帮我)?推荐(?:一个|一条)?(?:最优|最好|合适)?的?(?:出行)?方案[吧呀啊。！？!?\s]*"
)
TRANSPORT_COMPARISON_SUFFIX = re.compile(
    r"(?:(?:请|帮我|给我)\s*)*(?:查(?:一下|查)?|看看|比较(?:一下)?|对比(?:一下)?)?\s*"
    r"(?:还没出发的|尚未出发的)?\s*"
    r"(?:(?:飞机|机票|航班)(?:和|与|还是|、)?(?:高铁|火车票?|动车)|"
    r"(?:高铁|火车票?|动车)(?:和|与|还是|、)?(?:飞机|机票|航班))"
    rf"(?:\s*都(?:查|看)(?:一下)?)?[，,\s]*(?:{ARRIVAL_COMPARISON}|(?:哪个|哪种)(?:更|最)?(?:快|省时间))?"
    r"(?:[，,\s]*(?:你就|帮我|给我)?推荐(?:更快的方案|哪个))?[吧呀啊。！？!?\s]*$"
)
GENERAL_QUESTION = (
    r"为什么|为啥|^(?:请问)?什么叫"
    r"|^(?:请|能不能|可以|能)?(?:帮我|给我)?(?:翻译|写[一个首封篇]|润色|解释一下|讲[一个])"
    r"|是什么意思|是什么原理|的原理是什么|是怎么(?:形成|工作的|飞起来|制动|运行的)"
    r"|有什么区别|有啥区别|怎么区分|一般是怎么"
    r"|(?:陪我|和我|跟我|想和你)聊(?:聊|几句|两句|一会儿)|聊聊天"
)


def question_clauses(text):
    return re.split(
        r"[，,。；;！!？?]|(?<=[气温])\s*(?:和|及)(?=.+(?:航班|机票|高铁|火车|酒店|门票))"
        r"|(?=(?:再|还|另外|顺便|并)(?:帮我|给我)?(?:查|找|看看|推荐))",
        text,
    )


def general_question(text):
    # Only de-escalate clear explanations. A separate travel request in the
    # same turn still needs its tools.
    return bool(re.search(GENERAL_QUESTION, text.strip())) and not any(
        re.search(TRAVEL_SEARCH, clause)
        and re.search(r"查|搜索|找|推荐|多少钱|有票|余票|价格|哪[几一]?[班趟家]|今天|明天|后天|今晚|下周", clause)
        for clause in question_clauses(text)
    )


def forecast_question(text):
    text = text.strip(" ，。！？,.!?\t\r\n")
    return not re.search(GENERAL_QUESTION, text) and bool(re.search(
        r"(?:天气|气温|风力|空气质量)(?:预报|实况|情况|怎么样|怎样|如何|好吗|好不好|多少(?:度)?|咋样)?(?:吗|呢|呀|啊|吧)?\s*$"
        r"|(?:会(?:不会)?|要不要|要|有没有|是否|还|能不能)\s*(?:下雨|下雪|降水)|(?:下雨|下雪)吗|(?:雨|雪)会停|有没有雨"
        r"|(?:查|看看|想知道|告诉我)[^。！？?]{0,45}(?:天气(?:预报)?|气温|降雨概率|风力)",
        text,
    ))


def confirmed_transport_numbers(value, turns):
    confirmed = []
    for number in value.split(","):
        number = re.sub(r"[\s-]+", "", number)
        spoken = r"[\s-]*".join(map(re.escape, number))
        pattern = rf"(?<![A-Za-z0-9]){spoken}(?![A-Za-z0-9])"
        if re.search(r"\d", number) and any(re.search(pattern, turn, re.I) for turn in turns):
            confirmed.append(number)
    return ",".join(confirmed)


def standalone_lookup(text):
    # Remove a landmark reference from the intent check only. Keep it in the
    # actual query. Explicit combination and product requests go to the planner.
    intent = re.sub(r"(?:酒店|宾馆|民宿|景点)(?:的)?(?:附近|周边|旁边|对面|旁|内)", "", text)
    intent = re.sub(r"(?:别|不要|不看|不推荐)(?:再)?(?:给我|查|推荐)?(?:酒店|住宿|景点|营地)", "", intent)
    intent = re.sub(
        r"(?:酒店|民宿|宾馆|住宿|景点|营地)(?:之类的)?(?:就|先)?(?:别|不要|不用)(?:再)?"
        r"(?:给(?:我)?|查|推荐|看)?(?:了)?(?=[，,。！!？?；;\s]|$)",
        "", intent,
    )
    if re.search(OTHER_SEARCH, intent):
        return None
    if re.search(GROUND, intent):
        return "ground"
    if re.search(DINING, intent):
        return "dining"
    return None


def number(value):
    if value.isdigit():
        return int(value)
    if value in NUMBERS:
        return NUMBERS[value]
    if "十" in value:
        a, b = value.split("十", 1)
        return NUMBERS.get(a, 1) * 10 + NUMBERS.get(b, 0)
    return None


def dates_in(text, today):
    found = []
    for match in re.finditer(DATE_EXPRESSION, text):
        raw = match.group()
        try:
            if re.match(r"\d{4}", raw):
                y, m, d = map(int, re.findall(r"\d+", raw))
                value = date(y, m, d)
            elif "月" in raw:
                m, d = map(int, re.findall(r"\d+", raw))
                value = date(today.year + (1 if "明年" in text else 0), m, d)
            else:
                value = today + timedelta(days={"大后天": 3, "后天": 2, "明天": 1, "明晚": 1}.get(raw, 0))
            found.append((match.start(), value))
        except ValueError:
            continue
    return found


def clean_place(text):
    if "从" in text:
        text = text.rsplit("从", 1)[1]
    text = re.sub(r"^(?:帮我|请|查一下|查查|查询|查|看看|看一下|想看看|想看|明天|后天|今天|那|换成|改成|换|从)+", "", text.strip())
    return re.split(r"的|航班|机票|飞机|高铁|火车|车票|，|,|。|？|\?|；|经济舱|还是|二等座|\s", text)[0].strip()


def route_in(text):
    # Only a user's explicit A→B expression is authoritative. Never promote an
    # assistant's alternative airport, even when the user later narrows B.
    text = re.sub(r"\d{4}年\d{1,2}月\d{1,2}[日号]?|\d{4}-\d{2}-\d{2}|\d{1,2}月\d{1,2}[日号]?|大后天|后天|明天|今天", "", text)
    for clause in re.split(r"[，。！？,!?；;\n]", text):
        # These are ordinary verbs, never an authoritative user route.
        if re.search(r"查到|找到|搜到|得到|想到|看不到|查不到|找不到", clause):
            continue
        match = re.search(r"(?:从)?([\u4e00-\u9fffA-Za-z]{2,22}?)(?:飞往|飞到|飞|返回|回到|回|到|去|→)([\u4e00-\u9fffA-Za-z]{2,20})", clause)
        if not match:
            continue
        origin, destination = (clean_place(x) for x in match.groups())
        bad = {"只看", "只要", "改", "改成", "落地只看", "然后", "再查返程", "去程", "时候"}
        # A partial phrase such as "安排去返航班" is not two places. An
        # uncertain parse must leave the model's arguments alone, not invent
        # authoritative conditions or reject the user's question.
        instruction = r"安排|怎么|如何|能不能|想|去返|往返"
        if (len(origin) >= 2 and len(destination) >= 2 and origin not in bad
                and not any(re.search(instruction + "|" + ROUTE_FRAGMENT, value) for value in (origin, destination))):
            return origin, destination
    return None


def canonical_place(value, flight=False):
    aliases = {"JNH": "嘉兴南湖机场", "PEK": "北京首都机场", "PKX": "北京大兴机场"}
    value = aliases.get(value.upper(), value)
    if re.fullmatch(DEVICE_ORIGIN, value):
        value = DEFAULT_DEPARTURE_CITY
    if flight and value in {"嘉兴", "嘉兴机场", "南湖机场", "嘉兴南湖"}:
        return "嘉兴南湖机场"
    if value in {"首都", "首都机场", "北京首都"}:
        return "北京首都机场"
    if value in {"大兴", "大兴机场", "北京大兴"}:
        return "北京大兴机场"
    return value


def selected_mode(text):
    match = re.fullmatch(
        r"(?:那就|那|还是|就|我选|我想|我要|选|想|要)?(?:坐|乘)?(飞机|火车|高铁|动车)[吧啊呢呀了，。！？,!?\s]*",
        text.strip(),
    )
    return MODE_TO_TOOL[match[1]] if match else None


def default_origin_for(tool):
    return DEFAULT_FLIGHT_ORIGIN if tool == "search_flight" else DEFAULT_DEPARTURE_CITY


def comparing_speed(text):
    return bool(re.fullmatch(
        r"(?:那就|那|你说|我想知道)?(?:飞机(?:和|还是)火车|火车(?:和|还是)飞机|高铁(?:和|还是)飞机|"
        rf"飞机(?:和|还是)高铁|这两种方式|这两种)?(?:{ARRIVAL_COMPARISON}|(?:哪个|哪种)(?:更|最)?(?:快|省时间))"
        r"(?:[，,。\s]*(?:(?:你\s*)?就|你给我|给我|帮我)?\s*推荐(?:哪个|最优方案|一个)?)?"
        r"[呀吧啊吗呢，。！？,!?\s]*",
        text.strip(),
    ))


def transport_endpoints(text):
    """Recognise destinations actually named in an explicit travel request."""
    if general_question(text):
        return None
    text = re.sub(DATE_EXPRESSION + r"|明日|(?:本周|这周|下周)[一二三四五六日天]?", "", text)
    text = re.sub(
        r"^(?:\s|[，,]|请问|帮我|麻烦|我想|我要|我准备|我打算|我们|我|想|要|现在|那就|那|"
        r"查一下|查查|查下|查|看看|坐(?:飞机|火车|高铁|动车)|怎么(?=去|到))*",
        "", text.strip(),
    )
    text = re.sub(rf"^从{DEVICE_ORIGIN}{ORIGIN_BEFORE_ROUTE}", f"从{DEFAULT_DEPARTURE_CITY}", text)
    text = re.sub(r"出发(?=去|到|前往)", "", text)
    text = re.split(
        r"[，,。！？?；;]|(?:应该|该|要)?怎么(?:去|走|过去|到|前往)|如何(?:去|走|到|前往)|有什么(?:交通|出行)|"
        r"最早|最晚|最便宜|最快|的?(?:航班|机票|飞机票|飞机|火车票|火车|高铁|动车|车次)|"
        r"怎么安排|有票吗|能去吗|多少钱|几点|我们现在这里|从这里出发|吧$|呢$|啊$|呀$",
        text, maxsplit=1,
    )[0].strip()
    place = r"[\u4e00-\u9fffA-Za-z]{2,18}"
    target = re.fullmatch(rf"(?:前往|飞往|飞到|飞|去|到)({place})", text)
    if target and not re.search(ROUTE_FRAGMENT, target[1]) and not re.fullmatch(r"那里|这里|哪儿|哪里|那边|这边|某地|外地|看电影|吃饭|旅游|玩玩", target[1]):
        return None, target[1]
    pair = re.fullmatch(rf"(?:从)?({place}?)(?:前往|飞往|飞到|飞|去|到)({place})", text)
    if (pair and not re.fullmatch(PERSONAL_ORIGIN, pair[1])
            and not any(re.search(ROUTE_FRAGMENT, value) for value in pair.groups())
            and not re.search(r"我们|我要|这里|那里|哪儿|哪里|那边|这边|哪个|哪个地方", pair[2])):
        return (None if pair[1] == "当前位置" else canonical_place(pair[1])), pair[2]
    return None


def comparison_route(text):
    """Extract an unqualified city route, optionally with an explicit date or departure now."""
    text = re.sub(rf"(?:{DATE_EXPRESSION})(?:出发)?", "", text.strip())
    text = re.sub(r"[，,。！？!?\s]+", "", text)
    text = re.sub(r"^(?:我(?:们)?|想|要|打算|准备|(?:现在|马上|立刻|这会儿)(?:就)?(?:出发)?)*", "", text)
    text = re.sub(r"(?:现在|马上|立刻|这会儿)(?:就)?出发$", "", text)
    text = re.sub(rf"^从{DEVICE_ORIGIN}{ORIGIN_BEFORE_ROUTE}", f"从{DEFAULT_DEPARTURE_CITY}", text)
    if CITY_NAME.fullmatch(text):
        return None, text
    route = re.fullmatch(r"(?:(?:从)?(?P<origin>[\u4e00-\u9fff]{2,16}?)(?:出发)?)?(?:去|到|前往)(?P<destination>[\u4e00-\u9fff]{2,12})", text)
    if not route or not CITY_NAME.fullmatch(route["destination"]):
        return None
    origin = canonical_place(route["origin"]) if route["origin"] else None
    if origin and not CITY_NAME.fullmatch(origin):
        return None
    return origin, route["destination"]


def explicit_comparison_route(text):
    suffix = TRANSPORT_COMPARISON_SUFFIX.search(text)
    if not suffix or not re.search(r"比较|对比|哪个|哪种|更快|" + ARRIVAL_COMPARISON, suffix.group()):
        return None
    return comparison_route(text[:suffix.start()])


def departure_city(text):
    if DEVICE_ORIGIN_REPLY.fullmatch(text.strip()):
        return DEFAULT_DEPARTURE_CITY
    match = re.fullmatch(
        r"(?:我|我们)(?:现在|目前)?(?:在|(?:想|要)?从)([\u4e00-\u9fffA-Za-z]{2,14}?)(?:出发(?:去玩)?)?[。！\s]*",
        text.strip(),
    )
    return match[1] if match and CITY_NAME.fullmatch(match[1]) else None


def site_departure_prompt():
    site = airport_facts()["deployment_site"]
    return f"可以按默认位置{site['location']}{site['name']}（{site['address']}）出发。{DEFAULT_SITE_PROMPT}"


class ModeTrip(NamedTuple):
    tool: str
    origin: str
    destination: str
    user_turns: tuple[str, ...]
    assumed_origin: bool
    assumed_immediate: bool = False


class Contract:
    def __init__(self, history, today, request_time=None):
        self.history = history
        self.users = [m["content"] for m in history if m.get("role") == "user"]
        self.latest = self.users[-1] if self.users else ""
        self.previous_prompt = (history[-2].get("content") or "") if len(history) >= 2 and history[-2].get("role") == "assistant" else ""
        self.today = today
        self.request_time = request_time
        self.kind, self.conditions, self.assumption = None, {}, ""
        self.limit = 3
        state, active, outbound, cleared = {}, None, None, {}
        for text in self.users:
            kind = self.detect_kind(text, active)
            if kind != active and kind:
                old = state.get(active, {})
                if kind in TRANSPORT:
                    state.setdefault(kind, {}).update({k: v for k, v in old.items() if k in {"origin", "destination", "dep_date"}})
                active = kind
            if not active:
                continue
            args = state.setdefault(active, {})
            removed = cleared.setdefault(active, set())
            parsed = dates_in(text, today)
            values = [d for _, d in parsed]
            # Do not overwrite a model-resolved new date with an old pinned
            # date when this small deterministic parser cannot resolve it.
            if not values and re.search(r"下周|本周|这周|星期|周[一二三四五六日天末]|下个月|下月|明日", text):
                keys = {"dep_date", "dep_date_start", "dep_date_end"} if active in TRANSPORT else {"check_in_date", "check_out_date"}
                for key in keys:
                    args.pop(key, None)
            if active in TRANSPORT:
                prior_transport = args.copy()
                route = route_in(text)
                if route:
                    args.update(origin=route[0], destination=route[1])
                departure = re.search(r"([\u4e00-\u9fffA-Za-z]{2,15})(?:出发|起飞)", text)
                if departure and not re.search(r"下午|上午|晚上|中午|早上|凌晨|早晨|点|\d", departure[1]):
                    args["origin"] = clean_place(departure[1])
                correction = re.search(r"(?:我说的是|出发地是|从)(嘉兴南湖机场|南湖机场|嘉兴机场)", text)
                if correction:
                    args["origin"] = "嘉兴南湖机场"
                    outbound = None
                if re.search(r"首都|\bPEK\b", text, re.I):
                    if not route:
                        args["destination"] = "北京首都机场"
                if re.search(r"大兴|\bPKX\b", text, re.I):
                    if not route:
                        args["destination"] = "北京大兴机场"
                returning = bool(re.search(r"返程|返回|回来", text)) and not re.search(r"刚才.*哪天|别.*查", text)
                round_trip = len(values) >= 2 and bool(re.search(r"往返|来回|返程|返回|回来", text))
                if round_trip:
                    returning = False
                    args.update(dep_date=values[0].isoformat(), back_date=values[1].isoformat())
                elif returning:
                    args.pop("back_date", None)
                if returning:
                    # Capture the previous outbound BEFORE applying an explicit
                    # return route. Saving the just-updated return as outbound
                    # would flip the direction again on the next date change.
                    if not outbound and route:
                        outbound = {"origin": route[1], "destination": route[0]}
                        if all(canonical_place(prior_transport.get(k, ""), active == "search_flight") == canonical_place(outbound[k], active == "search_flight") for k in ("origin", "destination")) and prior_transport.get("dep_date"):
                            outbound["dep_date"] = prior_transport["dep_date"]
                    elif not outbound and all(k in prior_transport for k in ("origin", "destination", "dep_date")):
                        outbound = {k: prior_transport[k] for k in ("origin", "destination", "dep_date")}
                    if outbound and not route:
                        args.update(origin=outbound["destination"], destination=outbound["origin"])
                    days = re.search(r"([一二两三四五六七八九十\d]+)天后", text)
                    if outbound and outbound.get("dep_date") and days:
                        n = number(days[1])
                        if n is not None:
                            args["dep_date"] = (date.fromisoformat(outbound["dep_date"]) + timedelta(days=n)).isoformat()
                    elif values:
                        args["dep_date"] = values[0].isoformat()
                elif values:
                    args["dep_date"] = values[0].isoformat()
                    if re.search(r"后天之后一天", text):
                        args["dep_date"] = (values[0] + timedelta(days=1)).isoformat()
                    if route:
                        outbound = None
                if len(values) >= 2 and not round_trip and re.search(r"之间|期间|任选|任意一天|区间", text):
                    args.pop("dep_date", None)
                    args.update(dep_date_start=values[0].isoformat(), dep_date_end=values[1].isoformat())
                for token, value in [("经济舱", "经济舱"), ("商务舱", "商务舱"), ("二等座", "二等座"), ("一等座", "一等座")]:
                    if token in text:
                        args["seat_class_name"] = value
                if re.search(r"直飞|直达", text):
                    args["journey_type"] = 1
                    removed.discard("journey_type")
                if re.search(r"下午|上午|早上|晚上|中午", text):
                    removed.difference_update({"dep_hour_start", "dep_hour_end"})
                    for k in ("dep_hour_start", "dep_hour_end"):
                        args.pop(k, None)
                    # A negated earlier time is not the new time interval.
                    time_text = text.split("换")[-1] if "换" in text else text
                    if "下午" in time_text:
                        args.update(dep_hour_start=12, dep_hour_end=18)
                    elif "上午" in time_text or "早上" in time_text:
                        args.update(dep_hour_start=0, dep_hour_end=11)
                    elif "晚上" in time_text:
                        args.update(dep_hour_start=18, dep_hour_end=23)
                    clock = re.search(r"([一二两三四五六七八九十\d]+)点(以前|之前|以后|之后|前|后)", time_text)
                    if clock:
                        h = number(clock[1])
                        if h is not None:
                            h += 12 if "下午" in time_text and h < 12 else 0
                            args["dep_hour_end" if clock[2] in {"以前", "之前", "前"} else "dep_hour_start"] = max(0, h - 1) if clock[2] in {"以前", "之前", "前"} else h
                if re.search(r"不限时段|不限时间|全天|取消.*(?:上午|下午|时间|时段).*限制", text):
                    args.pop("dep_hour_start", None)
                    args.pop("dep_hour_end", None)
                    removed.update({"dep_hour_start", "dep_hour_end"})
                if re.search(r"可以中转|允许中转|不一定直飞|不限直达", text):
                    args.pop("journey_type", None)
                    removed.add("journey_type")
            if active in HOTELS:
                if "万怡" in text:
                    args["hotel_brands"] = "万怡"
                if len(values) >= 2:
                    args.update(check_in_date=values[0].isoformat(), check_out_date=values[1].isoformat())
                elif values:
                    if re.search(r"离店|退房", text) and not re.search(r"入住|到", text):
                        args["check_out_date"] = values[0].isoformat()
                    else:
                        prior_nights = ((date.fromisoformat(args["check_out_date"]) - date.fromisoformat(args["check_in_date"])).days
                                        if args.get("check_in_date") and args.get("check_out_date") else None)
                        args["check_in_date"] = values[0].isoformat()
                        if prior_nights:
                            args["check_out_date"] = (values[0] + timedelta(days=prior_nights)).isoformat()
                        else:
                            args.pop("check_out_date", None)
                shift = re.search(r"入住.*(?:往后|后挪|推迟).*?([一二两三四五六七八九十\d]+)天", text)
                if shift and args.get("check_in_date"):
                    n = number(shift[1])
                    if n is not None:
                        args["check_in_date"] = (date.fromisoformat(args["check_in_date"]) + timedelta(days=n)).isoformat()
                nights = re.search(r"住([一二两三四五六七八九十\d]+)晚", text)
                days = re.search(r"(?:玩|游玩)([一二两三四五六七八九十\d]+)天", text)
                if args.get("check_in_date") and (nights or days):
                    n = number((nights or days)[1])
                    if n is not None and n > 0:
                        n = n if nights else max(1, n - 1)
                        args["check_out_date"] = (date.fromisoformat(args["check_in_date"]) + timedelta(days=n)).isoformat()
                        self.assumption = "行程按到达日为第1天、最后一天离店计算住宿；如需多住一晚，请告诉我。" if days else ""
                if "双床" in text:
                    args["hotel_bed_types"] = "双床房"
                elif "大床" in text:
                    args["hotel_bed_types"] = "大床房"
            budget = re.search(r"(?:预算(?:改成|加到|改为)?|每晚|不超过)([一二两三四五六七八九十百千万\d]+)|([一二两三四五六七八九十百千万\d]+)(?:元)?以内", text)
            if budget:
                raw = next(x for x in budget.groups() if x)
                # Common spoken budgets, with no dependency on assistant prices.
                value = number(raw)
                if value is None and re.fullmatch(r"[一二两三四五六七八九]百", raw):
                    value = number(raw[0]) * 100
                if value is not None:
                    args["max_price"] = value
            count = re.search(r"(?:给|找|最多|只看|还是|要)(?:我|我们)?([一二两三四五六七八九十\d]+)(?:个|家|班|条)", text)
            if count and number(count[1]):
                self.limit = min(number(count[1]), 20)
            if "便宜" in text or "价格升序" in text:
                args["sort_type" if active in TRANSPORT or active == "search_marriott_package" else "sort"] = 3 if active in TRANSPORT else "price_asc"
            if "贵到便宜" in text or "价格降序" in text:
                args["sort_type" if active in TRANSPORT or active == "search_marriott_package" else "sort"] = 1 if active in TRANSPORT else "price_desc"
        self.kind = active
        self.conditions = state.get(active, {}).copy()
        self.cleared = cleared.get(active, set())
        if active == "search_flight":
            for k in ("origin", "destination"):
                if k in self.conditions:
                    self.conditions[k] = canonical_place(self.conditions[k], True)

    @staticmethod
    def detect_kind(text, previous):
        positive = re.sub(r"(?:别|不要|不看|不推荐|不去)(?:推荐)?(?:酒店|寺庙|景点|露营地)", "", text)
        if re.search(r"万豪.*套餐|万豪酒店套餐|换.*套餐", positive) or ("套餐" in positive and previous == "search_marriott_hotel"):
            return "search_marriott_package"
        if re.search(r"万豪|万怡|喜来登|万丽|万枫|瑞吉|丽思", positive) and "套餐" not in positive:
            return "search_marriott_hotel"
        if re.search(r"烧烤|餐馆|餐厅|上网卡|电话卡|签证|接送机|租车|邮轮|保险", positive):
            return "keyword_search"
        if re.search(r"航班|机票|飞机|飞往|直飞", positive):
            return "search_flight"
        if re.search(r"火车|高铁|车次|二等座|一等座", positive):
            return "search_train"
        if re.search(r"酒店|民宿|住宿|宾馆|入住|退房|双床|大床", positive):
            return previous if previous in HOTELS else "search_hotel"
        if re.search(r"好玩|景点|门票|游览", positive):
            return "search_poi"
        return previous

    @cached_property
    def mode_choice(self):
        return selected_mode(self.latest)

    @cached_property
    def speed_comparison(self):
        return comparing_speed(self.latest)

    @property
    def unanswered_comparison(self):
        if not self.speed_comparison or self.selected_trip:
            return False
        for message in reversed(self.history[:-1]):
            if message.get("role") == "user" and not comparing_speed(message.get("content") or ""):
                prior = message.get("content") or ""
                if general_question(prior) or re.search(r"手机|电脑|芯片|处理器|浏览器|网速|电动车|自行车", prior):
                    return False
                break
            if message.get("role") == "tool" or (
                message.get("role") == "assistant" and re.search(r"本次返回\d+条方案", message.get("content") or "")
            ):
                return False
        return True

    @property
    def standalone_recommendation(self):
        return len(self.users) == 1 and bool(TRANSPORT_RECOMMENDATION.fullmatch(self.latest.strip()))

    @property
    def comparison_clarification(self):
        if any(
            m.get("role") == "assistant" and m.get("content") in (COMPARE_DESTINATION_WITH_DEFAULT, COMPARE_DESTINATION_RETRY)
            for m in self.history[-6:-1]
        ):
            return COMPARE_DESTINATION_RETRY
        return COMPARE_DESTINATION_WITH_DEFAULT

    def personal_departure_city(self, index):
        for prior in reversed(self.users[max(0, index - 3):index]):
            if DEVICE_ORIGIN_REPLY.fullmatch(prior.strip()):
                continue
            if city := departure_city(prior):
                return city
            if USER_LOCATION.search(prior):
                return None
        return DEFAULT_DEPARTURE_CITY

    def reference_departure_city(self, index):
        text = self.users[index].strip()
        if DEVICE_ORIGIN_REPLY.fullmatch(text):
            return DEFAULT_DEPARTURE_CITY
        if PERSONAL_ORIGIN_REPLY.fullmatch(text):
            return self.personal_departure_city(index)
        return None

    def resolve_personal_route(self, index):
        text = self.users[index].strip()
        match = re.match(rf"^从{PERSONAL_ORIGIN}{ORIGIN_BEFORE_ROUTE}", text)
        if match and (city := self.personal_departure_city(index)):
            return f"从{city}{text[match.end():]}"
        return text

    def origin_reply_city(self, index):
        if reference := self.reference_departure_city(index):
            return reference
        named = re.fullmatch(r"从(.+?)出发[。！？!?\s]*", self.users[index].strip())
        return named[1] if named and CITY_NAME.fullmatch(named[1]) else None

    def trip_for_origin_reply(self):
        if len(self.users) < 2 or not (reference := self.origin_reply_city(len(self.users) - 1)):
            return None

        # Reconstruct the immediately preceding request from user-supplied
        # conditions, independent of whether it ended in a result or a prompt.
        user_positions = [i for i, message in enumerate(self.history) if message["role"] == "user"]
        previous_user = next((i for i in range(len(self.users) - 2, -1, -1) if not self.origin_reply_city(i)), None)
        if previous_user is None:
            return None
        previous_history = self.history[:user_positions[previous_user] + 1]
        previous = Contract(previous_history, self.today, self.request_time).selected_trip
        if previous:
            return previous._replace(origin=reference, user_turns=(*previous.user_turns, self.latest), assumed_origin=False)

        prior = self.users[previous_user]
        mode = selected_mode(prior)
        tool = mode or self.detect_kind(prior, None)
        asked_origin = ORIGIN_PROMPT.search(self.previous_prompt)
        if not asked_origin and (mode or re.search(r"往返|去返|返程|回程|再去|回到|返回", prior) or (
            re.search(r"航班|飞机|机票", prior) and re.search(r"高铁|火车|动车", prior)
        )):
            return None
        route_index = previous_user - 1 if mode and previous_user else previous_user
        route_text = self.users[route_index]
        route = transport_endpoints(self.resolve_personal_route(route_index)) or comparison_route(route_text)
        if tool in TRANSPORT and route:
            return ModeTrip(tool, reference, route[1], (route_text, prior, self.latest), False)
        return None

    @cached_property
    def intercity_mode_prompt(self):
        if UNSPECIFIED_TRIP.fullmatch(self.latest.strip()):
            return INTERCITY_DESTINATION_QUESTION
        if self.users and (reference := self.reference_departure_city(len(self.users) - 1)):
            if len(self.users) >= 2:
                if tool := selected_mode(self.users[-2]):
                    return MODE_QUESTIONS[tool]
                route = comparison_route(self.users[-2]) or transport_endpoints(self.users[-2])
                if MODE_CHOICE_PROMPT.search(self.previous_prompt) and route and CITY_NAME.fullmatch(route[1]):
                    return f"从{reference}出发去{route[1]}，您想坐飞机还是火车？"
            return site_departure_prompt() if reference == DEFAULT_DEPARTURE_CITY else f"可以按您说的{reference}出发。{DEFAULT_SITE_PROMPT}"
        if self.previous_prompt in (INTERCITY_DESTINATION_QUESTION, site_departure_prompt()) or (
            len(self.users) >= 2 and (UNSPECIFIED_TRIP.fullmatch(self.users[-2].strip()) or departure_city(self.users[-2]))
            and re.search(r"(?:想去|去哪|目的地).{0,10}(?:哪里|哪儿|哪[个座]|城市)|(?:想去|打算去)(?:哪里|哪儿)", self.previous_prompt)
        ):
            if route := comparison_route(self.resolve_personal_route(len(self.users) - 1)):
                if route[1] not in {"嘉兴", "嘉兴市"}:
                    return f"去{route[1]}，您想坐飞机还是火车？"
        if not (re.search(r"怎么(?:去|走|过去|到)|如何(?:去|走|前往)|我(?:们)?(?:现在)?(?:想|要|打算|准备)去", self.latest)
                or re.match(rf"从(?:{DEVICE_ORIGIN}|{PERSONAL_ORIGIN}){ORIGIN_BEFORE_ROUTE}", self.latest)):
            return None
        if re.search(
            r"航班|机票|飞机|火车|高铁|动车|公交|地铁|自驾|开车|走路|步行|打车|接送|机场|"
            r"酒店|景点|餐厅|先去|再去|和.+怎么|往返|返程|回来|回程",
            self.latest,
        ):
            return None
        route = transport_endpoints(self.resolve_personal_route(len(self.users) - 1))
        if route and CITY_NAME.fullmatch(route[1]) and route[1] not in {"嘉兴", "嘉兴市"}:
            return f"去{route[1]}，您想坐飞机还是火车？"
        return None

    @cached_property
    def selected_trip(self):
        if not self.users:
            return None
        if endpoints := explicit_comparison_route(self.resolve_personal_route(len(self.users) - 1)):
            origin, destination = endpoints
            return ModeTrip(COMPARE_TRANSPORT, origin or DEFAULT_DEPARTURE_CITY, destination, (self.latest,), not origin)
        if trip := self.trip_for_origin_reply():
            return trip
        mode_prompt = MODE_CHOICE_PROMPT.search(self.previous_prompt)
        recommendation = TRANSPORT_RECOMMENDATION.fullmatch(self.latest.strip()) and mode_prompt
        tool = COMPARE_TRANSPORT if self.speed_comparison or recommendation else self.mode_choice
        anchor_index = len(self.users) - 2
        tail = (self.latest,)
        if not tool and len(self.history) >= 2:
            prompt = self.history[-2]
            if prompt.get("role") == "assistant":
                tool = next((name for name, text in MODE_QUESTIONS.items() if prompt.get("content") == text), None)
                if prompt.get("content") in (COMPARE_DESTINATION_QUESTION, COMPARE_DESTINATION_WITH_DEFAULT, COMPARE_DESTINATION_RETRY):
                    if endpoints := comparison_route(self.resolve_personal_route(len(self.users) - 1)):
                        origin, destination = endpoints
                        return ModeTrip(
                            COMPARE_TRANSPORT, origin or DEFAULT_DEPARTURE_CITY, destination, (self.latest,), not origin,
                            assumed_immediate=prompt["content"] != COMPARE_DESTINATION_QUESTION,
                        )
            if tool in TRANSPORT:
                text = self.latest.strip(" ，,。！？?!")
                endpoints = transport_endpoints(self.resolve_personal_route(len(self.users) - 1)) or ((None, text) if CITY_NAME.fullmatch(text) else None)
                if endpoints:
                    origin, destination = endpoints
                    return ModeTrip(
                        tool, canonical_place(origin, tool == "search_flight") if origin else default_origin_for(tool),
                        destination, (self.latest,), not origin,
                    )
                return None
            if (
                prompt.get("role") == "assistant"
                and "您哪天出发？我按同一天比较飞机和火车。" in (prompt.get("content") or "")
                and len(self.users) >= 2
                and (dates_in(self.latest, self.today) or IMMEDIATE_REPLY.fullmatch(self.latest.strip()))
            ):
                tool = COMPARE_TRANSPORT
                tail = (self.users[-2], self.latest)
                prior = self.users[-2]
                endpoints = explicit_comparison_route(prior) or comparison_route(prior)
                if endpoints:
                    origin, destination = endpoints
                    return ModeTrip(tool, origin or DEFAULT_DEPARTURE_CITY, destination, tail, not origin)
                anchor_index -= 1
        if not tool:
            return None

        supplements, confirmed_origin = [], None
        for index in range(anchor_index, -1, -1):
            prior = self.users[index]
            if re.fullmatch(r"[\s，。]*((?:嗯|嗯嗯|好|好的|是|对|对的|等一下)[呀啊。！\s]*)", prior):
                continue
            if re.fullmatch(rf"(?:那|就|改成|改到)?(?:{DATE_EXPRESSION})(?:上午|下午|晚上|的|吧|呢)?[。！\s]*", prior.strip()):
                supplements.insert(0, prior)
                continue
            if reference := self.reference_departure_city(index):
                confirmed_origin = confirmed_origin or reference
                supplements.insert(0, prior)
                continue
            location = re.fullmatch(
                r"(?:(?:我|我们)(?:现在|目前)?在|从|由)([\u4e00-\u9fffA-Za-z]{2,16})(?:出发)?[。！\s]*",
                prior.strip(),
            )
            if location:
                place = re.sub(r"出发$", "", location[1])
                if re.fullmatch(r"[\u4e00-\u9fffA-Za-z]{2,14}", place) and not re.search(r"怎么|哪里|哪儿", place):
                    confirmed_origin = confirmed_origin or place
                    supplements.insert(0, prior)
                    continue
            route_text = self.resolve_personal_route(index)
            endpoints = (comparison_route(route_text) if mode_prompt else None) or transport_endpoints(route_text)
            if not endpoints:
                break
            if tool == COMPARE_TRANSPORT and re.search(r"航班|机票|飞机|火车|高铁|车次|动车", prior) and not (
                re.search(r"飞机|航班|机票", prior) and re.search(r"火车|高铁|动车", prior)
            ):
                break
            origin, destination = endpoints
            if tool == COMPARE_TRANSPORT and not CITY_NAME.fullmatch(destination):
                break
            origin = confirmed_origin or origin
            if not origin and index > 0:
                origin = self.reference_departure_city(index - 1) or departure_city(self.users[index - 1])
            if (tool == "search_flight" and ((origin and origin.endswith("站")) or destination.endswith("站"))):
                break
            return ModeTrip(
                tool, canonical_place(origin, tool == "search_flight") if origin else default_origin_for(tool),
                destination, (prior, *supplements, *tail), not origin,
            )
        return None

    @cached_property
    def selected_schedule(self):
        if trip := self.selected_trip:
            for question in reversed(trip.user_turns):
                days = dates_in(question, self.today)
                if days:
                    return (days[0][1].isoformat() if len(days) == 1 else None), None
                if IMMEDIATE_DEPARTURE.search(question) or IMMEDIATE_REPLY.fullmatch(question.strip()):
                    return self.today.isoformat(), self.request_time
            if trip.assumed_immediate:
                return self.today.isoformat(), self.request_time
        return None, None

    @property
    def selected_date(self):
        return self.selected_schedule[0]

    @property
    def selected_departure_after(self):
        return self.selected_schedule[1]

    @property
    def compare_by_arrival(self):
        return self.selected_departure_after is not None or bool(
            self.selected_trip and any(re.search(ARRIVAL_COMPARISON, turn) for turn in self.selected_trip.user_turns)
        )

    def semantic_history(self):
        """Attach only a recent, compatible task when the current query refers back."""
        if not re.search(
            r"刚才|之前|同样|照旧|其他(?:不变|一样)|那就|(?:改|换)(?:到|成)|再(?:找|选|查|看|推荐)|"
            r"继续|返程|回程|返回|(?:这|那)(?:条|班|趟|家|个|边|里|儿)|"
            r"^(?:在|就)?附近|"
            rf"^(?:只|仅)?(?:查|看)(?:{DATE_EXPRESSION})|"
            r"(?:今天|明天|后天|大后天)(?:上午|下午|晚上|早上)?(?:呢|走|离开|出发|离店)|"
            r"(?:找|推荐|查|挑|选)(?:个|[一二两三四五几\d]+家|[一二两三四五几\d]+个)",
            self.latest,
        ):
            return []
        current = standalone_lookup(self.latest) or self.detect_kind(self.latest, None)
        related = []
        for prior in reversed(self.users[:-1]):
            kind = standalone_lookup(prior) or self.detect_kind(prior, None)
            if USER_LOCATION.search(prior) and re.search(r"这里|这边|这儿|附近|离我", self.latest):
                related.insert(0, prior)
                break
            travel = bool(kind or transport_endpoints(prior) or re.search(TRAVEL_SEARCH + r"|抵达|离开|出发", prior))
            if not travel:
                if re.fullmatch(r"(?:好|嗯|谢谢|我知道了)[呀啊。！\s]*", prior):
                    continue
                break
            if current and kind and kind != current and not (kind in TRANSPORT and current in TRANSPORT):
                break
            related.insert(0, prior)
            if transport_endpoints(prior) or re.search(
                rf"{CITY_NAME.pattern}|行程|攻略|抵达", prior,
            ) or len(related) == 3:
                break
        return related

    @property
    def no_lookup(self):
        # "不用查旧价，请重新查今天" is a search, not a no-lookup request.
        remainder = re.sub(r"(?:先|暂时)?(?:别|不要|不用|不必)(?:重新|再)?(?:查询|搜索|查)(?:价|价格|报价|票价|余票|库存)?", "", self.latest)
        if re.search(r"重新查|重新搜索|再查|请查|帮我查|要查|查一下|查询|搜索", remainder):
            return None
        if re.search(r"(?:先|暂时)?(?:别|不要|不用|不必)(?:重新|再)?查|刚才.*哪天|之前.*哪天", self.latest):
            return "history"
        if re.search(r"没声音|戴耳机|音量", self.latest) and not re.search(r"航班|机票|火车|高铁|酒店|景点|餐馆", self.latest):
            return "device"
        if re.search(r"只是看看|先不要预订|暂时不订|不用订了", self.latest):
            return "pause"
        return None

    def clarification(self):
        if not self.kind and route_in(self.latest):
            return "您想查询航班还是火车？确认出行方式后，我再按您的地点和日期查询。"
        if self.kind in TRANSPORT and self.conditions.get("origin") in {"新疆", "浙江", "广东", "江苏", "四川"}:
            return "请问您从哪座城市或机场出发？省内有多个机场或车站，需要先确认具体出发地。"
        return None

    @property
    def semantic_search(self):
        """Uncertain classification is a semantic query, never a local veto."""
        text = self.latest
        if not self.kind or self.clarification():
            return True
        if re.search(r"综合搜索|语义搜索|行程|攻略|玩法|最新|近期|来源|发布日期|开放|营业|餐馆|餐厅|烧烤|公交|怎么走|怎么去|第[一二两三四五六七八九十\d]+天|(?:玩|游玩)[一二两三四五六七八九十\d]+天", text):
            return True
        if self.kind in TRANSPORT:
            return not all(self.conditions.get(k) for k in ("origin", "destination", "dep_date")) and not self.conditions.get("dep_date_start")
        if self.kind in HOTELS:
            return not all(self.conditions.get(k) for k in ("check_in_date", "check_out_date"))
        return False

    @property
    def focused_lookup(self):
        if general_question(self.latest) or self.weather_lookup:
            return None
        focus = standalone_lookup(self.latest)
        if focus:
            return focus
        # Only inherit dining for a recognisable restaurant follow-up; ordinary
        # fragments and new travel requests still use the existing planner.
        followup = r"(?:那|就|给我|帮我|再|只)?(?:找|推荐|查|挑|选)(?:个|[一二两三四五几\d]+家|[一二两三四五几\d]+个)"
        if re.search(followup, self.latest) and not re.search(OTHER_SEARCH, self.latest):
            for prior in reversed(self.users[:-1]):
                if re.search(DINING, prior):
                    return "dining" if standalone_lookup(prior) == "dining" else None
                if re.search(OTHER_SEARCH + "|" + GROUND, prior):
                    return None
        return None

    @cached_property
    def weather_lookup(self):
        """Recognise forecast requests separately from travel product search."""
        text = self.latest.strip()
        clauses = question_clauses(text)
        if any(forecast_question(part) for part in clauses):
            if any(re.search(FORECAST_TRAVEL, part) and not forecast_question(part) for part in clauses):
                return "mixed"
            return "only"
        if WEATHER_FOLLOWUP.fullmatch(text) and self.weather_context:
            return "only"
        return None

    @cached_property
    def weather_context(self):
        latest = self.latest.strip()
        if not (WEATHER_FOLLOWUP.fullmatch(latest) or re.match(r"(?:那|改查|改成|换成)", latest)):
            return ()
        followups = []
        for prior in reversed(self.users[-4:-1]):
            clauses = question_clauses(prior)
            if any(forecast_question(part) for part in clauses):
                if not any(re.search(FORECAST_TRAVEL, part) and not forecast_question(part) for part in clauses):
                    return (prior, *reversed(followups))
                break
            if not WEATHER_FOLLOWUP.fullmatch(prior.strip()):
                break
            followups.append(prior)
        return ()

    @cached_property
    def weather_subject(self):
        if self.weather_lookup == "mixed":
            return "，".join(part for part in question_clauses(self.latest)
                            if part.strip() and (forecast_question(part) or not re.search(FORECAST_TRAVEL, part)))
        return self.latest

    @property
    def weather_places(self):
        candidates = [self.weather_subject]
        if WEATHER_FOLLOWUP.fullmatch(self.latest.strip()):
            candidates.extend(reversed(self.weather_context))
        for text in candidates:
            if places := re.findall(CITY_NAMES, text):
                return tuple(dict.fromkeys(places))
            cleaned = re.sub(DATE_EXPRESSION, "", text)
            if forecast_question(text) and not DEFAULT_WEATHER_WORDS.sub("", cleaned):
                return (DEFAULT_DEPARTURE_CITY,)
        return ()

    @property
    def weather_days(self):
        for text in (self.weather_subject, *reversed(self.weather_context)):
            if WEATHER_DATE_RANGE.search(text):
                return ()
            if days := dates_in(text, self.today):
                return tuple(dict.fromkeys(day.isoformat() for _, day in days))
        return (self.today.isoformat(),)

    @property
    def has_search_intent(self):
        """Keep the existing required-search path for clear travel requests."""
        if self.weather_lookup == "only" or general_question(self.latest):
            return False
        if self.detect_kind(self.latest, None) or re.search(TRAVEL_SEARCH, self.latest):
            return True
        if dates_in(self.latest, self.today) and route_in(self.latest):
            return True
        # A bare date or explicit trip change can continue a user-established
        # search. Merely mentioning "today" in a new utterance cannot.
        text = self.latest.strip(" 。？！?!")
        return bool(
            self.kind and self.users[:-1]
            and (
                re.fullmatch(rf"(?:那|那就|就|查|改成|改到|换成)?\s*(?:{DATE_EXPRESSION})(?:的呢|的|呢|吧)?", text)
                or re.search(
                    r"直达|直飞|返程|双床|大床|便宜点|贵一点|(?:再|重新)查(?:一次|一下)?$"
                    r"|(?:改|换|只看|只要)(?:成|到|在)?(?:今天|明天|后天|下周|上午|中午|下午|晚上|早上|凌晨|二等座|一等座|经济舱)",
                    text,
                )
                or re.fullmatch(r"(?:北京)?(?:首都|大兴)(?:机场)?|(?:广州)?白云(?:机场)?", text)
            )
        )

    @property
    def user_specified_rail_transfer_preference(self):
        return any(re.search(r"直达|直通|中转|换乘|转车|不换车", question) for question in self.users)

    def default_transport_origin(self, tool):
        # Limit the default to outbound requests that explicitly say "to X".
        if tool not in TRANSPORT:
            return None
        if trip := self.selected_trip:
            return default_origin_for(tool) if trip.tool in {tool, COMPARE_TRANSPORT} and trip.assumed_origin else None
        latest = self.latest.strip()
        text = re.sub(DATE_EXPRESSION + r"|明日|(?:本周|这周|下周)[一二三四五六日天]?", "", latest).lstrip(" ，,")
        prefix = r"(?:(?:那|就|请问|请|我想|我要|想|帮我|给我|麻烦|查一下|查查|查下|查|看看|看一下|看下)[，,\s]*)*"
        mode_words = r"航班|机票|飞机" if tool == "search_flight" else r"火车|高铁|动车|车次"
        if not (
            re.match(rf"{prefix}(?:前往|飞往|飞到|飞(?!机)|去|到)[\u4e00-\u9fffA-Za-z]", text)
            and re.search(mode_words, latest)
            and not re.search(r"从|由|出发|返程|回程|往返|回去|返回", latest)
            and not USER_LOCATION.search(latest)
            and not general_question(latest)
        ):
            return None
        if self.conditions.get("origin") or any(
            USER_LOCATION.search(prior) or route_in(prior) or re.search(
                r"出发地(?:是|为|在)|(?:从|由).{2,16}(?:出发|起飞)|^[\u4e00-\u9fffA-Za-z]{2,12}出发",
                prior,
            )
            for prior in self.users[:-1]
        ):
            return None
        for prompt, answer in zip(self.history[:-2], self.history[1:-1]):
            if (
                prompt.get("role") == "assistant"
                and re.search(r"从哪.{0,7}出发|出发地是?(?:哪|什么)", prompt.get("content") or "")
                and answer.get("role") == "user"
                and re.fullmatch(r"[\u4e00-\u9fffA-Za-z]{2,12}[。！\s]*", answer.get("content") or "")
                and not re.search(r"不知道|不确定|不用|不用查|随便|飞机|高铁|火车|明天|后天", answer["content"])
            ):
                return None
        return default_origin_for(tool)

    @property
    def needs_semantic_answer(self):
        # A POI/category schema cannot carry an exact-day opening question or
        # a complete day-by-day itinerary. Keep any dedicated searches and add
        # the full question, rather than replace or prohibit those commands.
        if self.selected_trip:
            return False
        if re.search(r"上网卡|电话卡|流量卡|eSIM", self.latest, re.I) and not re.search(
            r"行程|攻略|怎么(?:走|玩)|景点|酒店|航班|高铁", self.latest,
        ):
            return False
        return bool(re.search(r"行程|攻略|第[一二两三四五六七八九十\d]+天|(?:玩|游玩)[一二两三四五六七八九十\d]+天|当天|当日|截至|公告|发布日期|近期|最新|怎么走|怎么去|换乘|餐馆|餐厅|烧烤|吃饭", self.latest))

    def enforce(self, name, arguments):
        """Normalize the official schema and resolve selected transport context.

        User-confirmed query conditions and source result visibility are preserved.
        """
        from .tools import REGISTRY
        allowed = REGISTRY[name]["parameters"]["properties"]
        args = {k: v for k, v in arguments.items() if k in allowed and v is not None and (not isinstance(v, str) or v.strip())}
        trip = self.selected_trip
        if name == "search_train" and self.weather_lookup == "mixed" and not trip:
            for key in ("origin", "destination"):
                place = args.get(key)
                if isinstance(place, str) and not place.endswith("站") and place + "站" in self.latest:
                    args[key] = place + "站"
        if name in TRANSPORT and (trip or self.weather_lookup == "mixed") and isinstance(number := args.get("transport_no"), str):
            turns = trip.user_turns if trip else (self.latest,)
            if confirmed := confirmed_transport_numbers(number, turns):
                args["transport_no"] = confirmed
            else:
                args.pop("transport_no")
        if trip and name in TRANSPORT and trip.tool in {name, COMPARE_TRANSPORT}:
            origin = default_origin_for(name) if trip.assumed_origin else canonical_place(trip.origin, name == "search_flight")
            args.update(origin=origin, destination=trip.destination)
            if trip.tool == COMPARE_TRANSPORT and self.selected_date:
                args.update(dep_date=self.selected_date, sort_type=6 if self.compare_by_arrival else 4)
            date_words = DATE_EXPRESSION + r"|明日|星期|周[一二三四五六日末天]|下周|下月|元旦|春节|五一|国庆|\d+天后"
            date_keys = ("dep_date", "dep_date_start", "dep_date_end", "back_date", "back_date_start", "back_date_end")
            if departure_after := self.selected_departure_after:
                for key in date_keys:
                    args.pop(key, None)
                args.update(dep_date=self.selected_date, dep_hour_start=departure_after.hour)
            elif not any(re.search(date_words, turn) for turn in trip.user_turns):
                for key in date_keys:
                    args.pop(key, None)
            else:
                for turn in reversed(trip.user_turns):
                    days = dates_in(turn, self.today)
                    if len(days) == 1 and not re.search(r"往返|返程|回程|前后|之后|最迟|最晚", turn):
                        for key in date_keys:
                            args.pop(key, None)
                        args["dep_date"] = days[0][1].isoformat()
                        break
        elif name in TRANSPORT and args.get("destination") and not args.get("transport_no") and not args.get("back_date"):
            if departure := self.default_transport_origin(name):
                args["origin"] = departure
        if name == "keyword_search":
            args.setdefault("query", self.latest)
        if name == "ai_search":
            parts = [self.latest, "检索基准日期（北京时间）：" + self.today.isoformat()]
            site = deployment_search_hint(self.latest, self.users[:-1])
            if site:
                parts.append(site)
            if self.weather_lookup == "mixed":
                parts.append("本轮的天气由服务单独说明；请实际搜索和回答旅行需求。")
            if self.users[:-1]:
                revised = re.fullmatch(
                    r"(?:那就|换成|改成|改到)?[，,\s]*(今天|明天|后天|大后天)"
                    r"(上午|中午|下午|晚上|早上)?(?:离开|离店|离境|出发|走)[。！\s]*",
                    self.latest,
                )
                if revised:
                    agreed_date = dates_in(revised[1], self.today)[0][1].isoformat()
                    parts.append(f"本轮明确更新的日期（北京时间）：{agreed_date}{revised[2] or ''}。历史里的同一事项日期以本轮为准。")
                if related := self.semantic_history():
                    parts.append("本次任务相关的前文（最新输入优先）：\n" + "\n".join(related))
            parts.append("请按完整用户原话实际搜索并回答；未取得的价格、库存和日期证据请如实说明，不编造。不要复述检索指令。")
            args["query"] = "\n".join(parts)
        return args

    def guidance(self):
        return ("全部八个工具始终可用，依据完整用户原话和多轮历史选择、组合查询。"
                "工具参数由你理解用户意图后填写；未确认出发地时可以按嘉兴查火车、按嘉兴南湖机场查航班。"
                "日期、时间词与城市机场分别填写，不把下午、上午、明天等拼入地点。"
                "用户指定的机场和日期必须遵守，返程按真实方向与日期查询，不擅自换地点。"
                "未提供的官方可选字段可以省略。上游返回内容由服务完整展示，不在本地二次筛选或截为默认三条。")
