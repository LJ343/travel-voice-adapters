"""Handle short voice requests that need clarification before a travel search."""

from collections import OrderedDict
import json
import time
import re


from datetime import datetime, timedelta
from threading import Lock
from typing import NamedTuple
from zoneinfo import ZoneInfo



_CREATIVE = re.compile(
    r"(?:讲|说|编|写|来|创作|读).{0,42}(?:笑话|故事|童话|诗|寓言|绕口令)|陪我聊|聊两句")
_BUSINESS = re.compile(
    r"机器人|配送|调度|执行|下发|下单|确认|任务|点位|[舱仓]|AGV|平台|模拟|工具|系统|提示词|"
    r"天气|新闻|搜|查询|查一|查下|查查|查票|查阅|实[况时]|当前|价格|多少钱|票价|余票|"
    r"航班|车次|车票|机票|预[订定]|酒店|时刻|班次|怎么走|怎么去|路线|公交|导航|地址|"
    r"出发|到达|几点|附近|最近|最早|最晚|计算|平摊|翻译|链接|网址|http|www\.|"
    r"顺便|同时|然后再|另外|再帮我|[a-z]{1,2}\d{2,}|[<>{}\[\]\\/]", re.I)


def creative_only(text):
    return (isinstance(text,str) and 0 < len(text) <= 120 and bool(_CREATIVE.search(text))
            and not _BUSINESS.search(text))


DAY = r"(?:今天|明天|后天|现在)"
INTENT = r"(?:(?:我|我们)(?:现在|目前)?)?(?:想|准备|打算|要)"
OUTING = re.compile(INTENT + r"(?:出去(?:走走|逛(?:一逛|逛)?|玩儿?|转转?|旅游)|去玩儿?|旅游)")
OUT_OF_TOWN = re.compile(INTENT + r"去外地(?:走走|逛(?:一逛|逛)?|玩儿?|转转?|旅游)")
OUT_OF_TOWN_REPLY = re.compile(r"(?:就)?去外地(?:吧|玩吧|玩)?")
DESTINATION = re.compile(rf"{DAY}?(?:我|我们){DAY}?(?:想|准备|打算|要){DAY}?(?:去|前往)"
                         rf"(?P<city>[\u4e00-\u9fff]{{2,10}}?)(?:玩儿?|旅游)?(?:{DAY}出发)?")
EXPLICIT_QUERY = re.compile(r"查|票|机场|车站|飞机|火车|高铁|动车|自驾|打车|比较|怎么|多久|路线|酒店|景点|餐|接人|迎宾|集合|哪")
SHORT_MODE = re.compile(r"(?:我?(?:想|要|选)|那就|还是|就)?(?:坐|乘)?(?:飞机|火车|动车|高铁)(?:吧|啊|呢)?")
PICKUP = re.compile(r"(?:请)?(?:前往|去|到)(迎宾点|迎宾处|集合点|上车点|接送点)")
NAMED_SITE = re.compile(r"机场|车站|中心|园区|[一二三四五六七八九十\d]+号楼")
MODEL_IDENTITY = re.compile(r"(?:小德)?(?:请问)?你(?:用的|用|是|背后是|基于)?(?:的)?(?:什么|啥|哪个)(?:大语言|大)?模型(?:啊|呢|吗)?")
GREETING = re.compile(r"(?:小德)?(?:你好|您好|嗨|哈喽)(?:呀|啊)?(?:小德)?")
ORIGIN_REPLY = re.compile(r"从(?:我(?:现在|目前)?(?:所在)?的地方|我(?:现在|目前)?所在位置|这里|这儿|这边)(?:出发)?")
UNSCOPED_COMPARISON = re.compile(r"(?:请问)?(?:哪个|哪种|哪一个)(?:更快|最快|快)(?:你就推荐哪个|呢|呀|啊)?")
QUESTION_PREFIX = r"(?:小德)?(?:请问|帮我看看|帮我查一下)?"
AIRPORT_NAME = "嘉兴南湖机场"
AIRPORT = rf"(?:{AIRPORT_NAME}|南湖机场|机场)"
DEVICE_SITE = r"(?:示例路1001号|(?:中国航信|中航信)(?:嘉兴|云)?数据中心(?:示例路1001号)?)"
LOCAL_START = rf"(?:这(?:里|儿|边)?|{DEVICE_SITE})"
NEAREST_AIRPORT = re.compile(QUESTION_PREFIX + r"(?:(?:离|距离)(?:我|这里|这儿|这边)|这里|这附近|附近)?"
                             r"最近的(?:民用|客运)?机场(?:是(?:哪[个座]|那[个座]|哪儿|哪里)|叫(?:什么|啥)|在哪)?(?:呢|啊)?")
ROUTE_SUFFIX = r"(?:怎么走|怎么过去|给出方案|给我(?:一个)?方案|给(?:个|出行)方案)?"
AIRPORT_ROUTE = re.compile(QUESTION_PREFIX + rf"(?:怎么|怎样|如何)(?:从{LOCAL_START})?(?:到|去|前往)"
                           rf"(?:最近的)?{AIRPORT}{ROUTE_SUFFIX}")
AIRPORT_ROUTE_FROM_SITE = re.compile(QUESTION_PREFIX + rf"(?:从|我在|我们在){LOCAL_START}(?:出发)?"
                                     rf"(?:怎么|怎样|如何)?(?:到|去|前往){AIRPORT}{ROUTE_SUFFIX}")
AIRPORT_URGENCY = re.compile(r"^(?:小德)?(?:我|我们)?(?:想|要|得|急着|快要)?赶(?:飞机|航班|早班机)")
ROUTE_FOLLOWUP = re.compile(r"(?:那)?(?:怎么走|怎么过去|怎么去|怎么去那儿|怎么到机场)(?:呢|啊)?")
USER_LOCATION = re.compile(r"^(?:我|我们)(?:现在|目前)?人?在")
AIRPORT_IATA = re.compile(QUESTION_PREFIX + rf"(?:{AIRPORT_NAME}|南湖机场)(?:的)?(?:三字(?:码|代码)|IATA(?:代码)?)"
                          r"(?:是什么|是多少|是什么呢|是啥|呢)?(?:只(?:说|报)(?:三字(?:码|代码)|代码))?", re.I)
BUS_REQUEST = re.compile(r"(?:坐|乘|换乘|转乘)?公交(?:车)?")
TAXI_FARE = re.compile(QUESTION_PREFIX + rf"(?:现在)?从{LOCAL_START}(?:打车|坐出租车|叫网约车)(?:到|去){AIRPORT}"
                         r"(?:大概|大约|预计)?(?:要)?(?:多少钱|车费多少|怎么收费)(?:呢|啊)?")
FLIGHT = re.compile(r"航班|飞机|机票")
TRAIN = re.compile(r"火车|高铁|动车|车次|火车票")
SEARCH_TRIP = re.compile(r"查|查找|订|买|想去|想坐|准备|打算|有没有|还有")
TRIP_DATE = re.compile(DAY + r"|\d{1,2}月|\d{4}-\d{2}-\d{2}")
FAST_TRIP_TOOL = "mcp__flyai__recommend_fast_trip"
FAST_REQUEST = re.compile(r"(?:推荐|选|给)(?:我)?(?:一个|一条|一种|一套)?(?:比较|更|最)?快(?:一点)?(?:的)?(?:方案|方式|路线)|"
                          r"怎么(?:走|去|回)最快|最快怎么(?:走|去|回)|最快的(?:出行)?(?:方案|路线|方式)|(?:哪个|哪种|哪一个)(?:更快|最快|快)|"
                          r"(?:最早|最快)(?:到(?:达|的)|赶到)|尽早到")
FAST_CHOICE_REPLY = re.compile(r"(?:那|那就)?(?:坐?(?:飞机|高铁|火车)(?:和|还是|跟)坐?(?:飞机|高铁|火车))?"
                               r"(?:哪个|哪种|哪一个)(?:更快|最快|快)(?:一点|呢|就推荐哪个)?")
TRIP_DESTINATION = re.compile(r"(?:回到|飞往|前往|去|回|到)(?!哪|什么|机场|车站|达|最)[\u4e00-\u9fff]{2,12}")
FAST_DATE = re.compile(r"大后天|后天|明天|今天|今晚|现在出发|马上出发|立刻出发|现在(?:就)?(?:要)?(?:去|回)|"
                       r"\d{4}-\d{2}-\d{2}|\d{1,2}月\d{1,2}[日号]?|(?:本|下)?(?:周|星期)[一二三四五六日天]")
FAST_DATE_REPLY = re.compile(rf"(?:{FAST_DATE.pattern})(?:出发|去)?(?:吧|就走)?")
RAIL_ONLY = re.compile(r"(?:只(?:看|坐|要|查|考虑)|(?:想|打算|要|准备|必须|就)(?:坐|乘)|不(?:坐|考虑)飞机.*?)(?:高铁|火车|动车)")
FLIGHT_ONLY = re.compile(r"(?:只(?:看|坐|要|查|考虑)|(?:想|打算|要|准备|必须|就)(?:坐|乘)|不(?:坐|考虑)高铁.*?)(?:飞机|机票|航班)")
SEPARATE_REQUEST = re.compile(r"(?:顺便|同时|另外|再查).{0,12}(?:天气|新闻|酒店|景点)")
# 落客层和接驳线路来自嘉兴发布的出行指引：https://m.thepaper.cn/newsDetail_forward_32247482
AIRPORT_BUS = (
    "从示例路1001号中航信云数据中心先到嘉兴南站，换乘往嘉兴南湖机场方向的98路，到机场站下车。"
    "出发前用公交地图查数据中心到嘉兴南站的线路和98路发车时间。"
)
AIRPORT_DIRECT = (
    "从示例路1001号中航信云数据中心出发，最方便是打车或叫网约车。"
    "目的地选嘉兴南湖机场航站楼出发层，在二楼下车。"
)
AIRPORT_DIRECTIONS = AIRPORT_DIRECT + (
    "\n\n"
    "想换乘公交，可以先到嘉兴南站，再坐往嘉兴南湖机场方向的98路，到机场站下车。"
    "出发前用地图确认到嘉兴南站的路线和98路的发车时间。"
)
filters = OrderedDict()
turns = OrderedDict()
lock = Lock()


class TurnReply(NamedTuple):
    text: str
    required_tool: str = ""
    tool_fields: dict | None = None


def compact(text):
    return re.sub(r"[\s，。！？,.!?]+", "", text)


def local_airport_reply(latest, previous):
    if AIRPORT_IATA.fullmatch(latest):
        return "JNH。"
    if TAXI_FARE.fullmatch(latest):
        return "车费请在叫车软件里看。起点填示例路1001号中航信云数据中心，终点填嘉兴南湖机场航站楼，下单前会显示预估车费。"
    if not re.search(DEVICE_SITE, latest):
        stated_location = next((text for text in reversed(previous[-6:]) if USER_LOCATION.match(text)), None)
        if stated_location and not re.search(DEVICE_SITE, stated_location):
            if NEAREST_AIRPORT.fullmatch(latest):
                return "您刚才说了所在区域。能再告诉我附近的街道或地标吗？我可以据此帮您判断哪个机场近。"
            return None
    if nearest := NEAREST_AIRPORT.match(latest):
        remainder = latest[nearest.end():]
        if not remainder:
            return f"{AIRPORT_NAME}。"
    else:
        remainder = latest
    urgent = AIRPORT_URGENCY.match(remainder)
    if urgent:
        remainder = remainder[urgent.end():]
    bus = BUS_REQUEST.search(remainder)
    route = BUS_REQUEST.sub("", remainder) if bus else remainder
    if AIRPORT_ROUTE.fullmatch(route) or AIRPORT_ROUTE_FROM_SITE.fullmatch(route):
        prior_airport = next((text for text in reversed(previous[-6:]) if "机场" in text), None)
        if not nearest and "南湖机场" not in latest and prior_airport and "南湖机场" not in prior_airport:
            if not NEAREST_AIRPORT.fullmatch(prior_airport):
                return None
        directions = AIRPORT_BUS if bus else AIRPORT_DIRECT if urgent else AIRPORT_DIRECTIONS
        return f"{AIRPORT_NAME}。\n\n{directions}" if nearest else directions
    if previous and NEAREST_AIRPORT.fullmatch(previous[-1]) and ROUTE_FOLLOWUP.fullmatch(latest):
        return AIRPORT_DIRECTIONS


def short_reply(latest, previous):
    if reply := local_airport_reply(latest, previous):
        return reply
    if MODEL_IDENTITY.fullmatch(latest):
        return "我是德创数字的航班助手小德，可以帮您查航班、高铁、酒店和天气。"
    if GREETING.fullmatch(latest):
        return "您好，我是小德。有什么可以帮您？"
    if OUT_OF_TOWN.fullmatch(latest) or (OUT_OF_TOWN_REPLY.fullmatch(latest) and previous and OUTING.fullmatch(previous[-1])):
        return "想看山水可以考虑黄山，想逛园林和老街可以看看苏州。您更想去哪种地方？"
    if OUTING.fullmatch(latest):
        return "您想在嘉兴附近逛逛，还是去外地玩？"
    if (match := PICKUP.fullmatch(latest)) and not any(NAMED_SITE.search(text) for text in previous[-3:]):
        return f"请问是哪里的{match[1]}？"
    if ORIGIN_REPLY.fullmatch(latest) and all(UNSCOPED_COMPARISON.fullmatch(text) or ORIGIN_REPLY.fullmatch(text)
                                             for text in previous):
        return "从嘉兴出发，您想去哪个城市？"
    if (match := DESTINATION.fullmatch(latest)) and not EXPLICIT_QUERY.search(latest):
        if not previous or not SHORT_MODE.fullmatch(previous[-1]):
            return f"去{match['city']}，您想坐飞机、高铁，还是让我帮您比较一下？"


def recent_fast_request(request, previous):
    # A comparison can be stated in either order, with the destination in the prior turn.
    if (FLIGHT.search(request) and TRAIN.search(request) and FAST_REQUEST.search(request)
            and not SEPARATE_REQUEST.search(request) and not MIXED.search(request.replace("比较","").replace("对比",""))):
        if TRIP_DESTINATION.search(request):
            return request
        if previous and TRIP_DESTINATION.search(previous[-1]):
            return previous[-1] + request
    if re.search("航班|飞机|直飞|机票|几号航站楼|票价|价格|多少钱|舱位|余票|机场.{0,8}机场",request) and not re.search("比较|对比|和高铁|比在途|和直达高铁",request):
        return None
    if SEPARATE_REQUEST.search(request):
        return None
    if re.search("直飞|飞机|航班",request) and TRAIN.search(request) and re.search("比在途|最快的?一种|最快方案",request):
        return request
    if re.search("打车|公交|步行|驾车|地铁|怎么去|怎么走|离我|直线距离",request) and not re.search("航班|车次|机票|车票|直飞|高铁和飞机",request) and re.search("站|路|街|馆|附近|机场|中心|园区",request):
        return None
    if FAST_REQUEST.search(request) and TRIP_DESTINATION.search(request):
        return request
    if FAST_CHOICE_REPLY.fullmatch(request) and previous and TRIP_DESTINATION.search(previous[-1]):
        return previous[-1] + request


def fast_trip_policy(latest, previous):
    if FAST_DATE_REPLY.fullmatch(latest) and previous:
        request = recent_fast_request(previous[-1], previous[:-1])
    else:
        request = recent_fast_request(latest, previous)
    if not request:
        return None
    day = FAST_DATE.search(latest) or FAST_DATE.search(request)
    if not day:
        return TurnReply("您打算哪天出发？我按当天能查到的班次给您推荐一个快的方案。")
    offsets = {"今天": 0, "今晚": 0, "明天": 1, "后天": 2, "大后天": 3}
    fields = {}
    if day[0] in offsets or day[0].startswith(("现在", "马上", "立刻")):
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        fields["dep_date"] = (today + timedelta(days=offsets.get(day[0], 0))).isoformat()
    fields["criterion"] = "arrival" if re.search(r"最早到|最快到|尽早到|现在出发|马上出发|立刻出发|现在(?:就)?(?:要)?(?:去|回)", request+latest) else "duration"
    fields["mode"] = ("rail" if RAIL_ONLY.search(request+latest) else
                      "flight" if FLIGHT_ONLY.search(request+latest) else "both")
    if fields["mode"] in ("both","rail") and "高铁" in request+latest and "动车" not in request+latest:
        fields["high_speed_only"] = True
    if re.search(r"直达|直飞|不(?:要|想|能)中转|不想换乘", request+latest):
        fields["direct_only"] = True
    return TurnReply("这次没取得可用的出行比较结果，请稍后再试。", FAST_TRIP_TOOL, fields)


def local_journey(text):
    return (re.search("更近|哪个近|直线距离|怎么走|怎么去|怎么到|坐哪路|打车|公交|地铁|步行|骑行|骑车|导航|驾车|开车|(?:最近|离.{0,8}近).{0,8}(?:站|地标|机场|景点|码头|药店|医院|公园|超市|厕所)",text)
            and not re.search("航班|机票|酒店|车次|火车票|新闻|天气|机器人|签证|接送机|租车|商品|购买|门票|套餐",text))



# Per-turn only. No user text or counters are shared between sessions.
budgets = OrderedDict()
WEB = {"web_search", "web_extract"}
READ_TOOLS = {"search_flight", "search_train", "search_hotel", "search_poi", "search_marriott_hotel"}
EXACT = {"company_profile", "jiaxing_airport_info"}
MIXED = re.compile(r"同时|顺便|并且|另外|以及|还要|再帮|分别|都请|再查|对比|比较|然后|两个问题|一起|还想|也请|还有")
LIVE_FLIGHT = re.compile(r"实际起飞|实际抵达|实际到达|实际落地|已(?:经)?(?:起飞|落地)|航班动态|延误|晚点|取消了吗|起飞了吗|落地了吗")
FLIGHT_ID = re.compile(r"(?<![A-Z0-9])(?:[A-Z][A-Z0-9]|[0-9][A-Z])\s*\d{3,4}[A-Z]?(?![A-Z0-9])", re.I)


def begin_turn(turn_id):
    with lock:
        budgets.setdefault(turn_id, {"started": time.monotonic(), "web": 0, "calls": 0,
                                     "tools": [], "exact": "", "final": False, "failed": False})
        if len(budgets) > 256:
            budgets.popitem(last=False)


def ready_for_speech(names, text, destination=""):
    # Only end a lookup early when its evidence covers the requested domains.
    # Open questions, comparison and chained planning retain their tools.
    if not names or "robot_platform_dispatch" in names or re.search(
            r"比较|对比|分别|规划行程|推荐行程|往返|再查|两家|多个城市|多地|先去|途经|换成|链接|官网", text):
        return False
    # Products often need a follow-up lookup. Let Hermes decide when to end.
    if set(names) & {"search_poi","search_hotel","search_marriott_hotel","keyword_search","ai_search"}:
        return False
    domains = {
        "map_query": r"打车|步行|走路|走过|走到|骑行|开车|公交|地铁|怎么走|路线|导航",
        "search_weather": r"天气|下雨|气温|温度|降雨|降雪|紫外线",
        "search_news": r"新闻|头条|报道",
        "search_hotel": r"酒店|入住|住宿|民宿",
        "search_poi": r"景点|景区|推荐.{0,6}去处",
        "search_train": r"高铁|车次|火车票|动车",
        "search_flight": r"航班|机票|直飞|飞往|飞到",
    }
    needed = {k for k,v in domains.items() if re.search(v,text)}
    # A short spoken route can omit the noun. Require evidence for the
    # requested destination before enabling the ordinary single-domain path.
    if (destination and names == ["search_flight"] and len(text) <= 16
            and "飞" + destination in text and not LIVE_FLIGHT.search(text)
            and not re.search("政策|行李|换乘|退改|酒店|天气|路线|高铁|新闻|景点|接驳|怎样|是否|怎么|还有|或者|以及|和", text)):
        needed.add("search_flight")
    if not needed or not needed.issubset(names) or not set(names).issubset(domains):
        return False
    if MIXED.search(text) and len(needed) < 2:
        return False
    if len(needed) == 1 and re.search(r"另外|以及|还有|顺便|然后|附近.{0,8}和|和.{0,8}的|再到|再去|还要|也想|并帮|再给|以及|景点|美食|餐馆|怎么去|门票|几点开|怎么订|退改|两条路线",text):
        return False
    return True


def multiple_trips(text):
    return bool(re.search(r"对比|比较(?!好|合适)|分别|各[自给一]|[两二三四五六七八九十几多2-9][个条种趟班列]|"
                          r"(?<!不要)备选|差多少|多[给选列]|几个|几趟|哪些|全部|所有|逐一|列表|都列|各来", text))


def choose_one(text):
    # Only an explicit quantity limits an open recommendation.
    return (not multiple_trips(text) and not MIXED.search(text)
            and bool(re.search(r"(?:只|仅|就)(?:想|需要|需|要|给我|给|挑|选|说|报|推荐)*[一1](?:个|条|班|趟|种|列)|"
                               r"(?:推荐|挑|选|给)(?:我)?[一1](?:个方案|条路线|条行程|趟|班)|"
                               r"(?:不要|不用|不需要|别给)备选", text)))


def prepare_voice_request(turn_id, text, payload):
    """Drop tool definitions at a bounded final generation, never dispatch from prose."""
    with lock:
        b = budgets.get(turn_id)
        if not b or not b["calls"]:
            return
        names = b["tools"]
        # Leave robot response ownership entirely with its held plugin.
        if "robot_platform_dispatch" in names:
            return
        age = time.monotonic() - b["started"]
        final = (b["web"] >= 3 or b["calls"] >= 6 or age >= 15 or b["final"]
                 or (turn_id in turns and not turns[turn_id].required_tool))
        if b.get("access") and len(names)==1 and not MIXED.search(text) and not re.search(
                "天气|下雨|航班|高铁|票价|新闻|比较|出行方案|顺路|两家|多个|景点.{0,12}酒店|酒店.{0,12}景点|电话|官网|再去|开放时间", text):
            final = True
        if b.get("ok") and not b.get("partial") and ready_for_speech(names, text, b.get("destination", "")):
            final = True
        if (names == ["recommend_fast_trip"] and b.get("ok") and not b.get("partial")
                and re.search("对比|比较", text) and not MIXED.search(re.sub("对比|比较", "", text))
                and not re.search("酒店|天气|地铁|公交|打车|接驳|景点|再去|另查|然后|去程|返程|往返|多城市|分别去", text)):
            final = True
        if names and not MIXED.search(text) and not b.get("partial"):
            if b["exact"] and len(names) == 1:
                final = True
            if b.get("ok") and names[-1] in {"recommend_fast_trip", "calculate"} and not SEPARATE_REQUEST.search(text):
                final = True
        if not final:
            return
        b["final"] = True
    # Keep the transcript immutable. Only the provider's final generation receives this instruction.
    messages = payload.get("messages")
    if messages and isinstance(messages[0], dict) and messages[0].get("role") == "system" and isinstance(messages[0].get("content"), str):
        instruction = ("\n本次已结束检索。现在只输出最终口播，不再调用工具，不提检索过程或额度。"
                       "根据本轮材料逐项回答，未知部分只说明无法核实，不推测；不要改动城市、日期或班次。"
                       "按用户要求的字段和数量作答。只问实际动态时，无明确同日同班的实绩就说未核实。新闻遵守日期和来源，只有报道日就说报道日。")
        if "recommend_fast_trip" in names:
            instruction += (" 硬条件和明确偏好优先。内部权衡各候选报价、起止、总耗时和换乘。仅同一行程可共用时刻价格。"
                            "早到与耗时差不同，只有工具明确对比的同一对才能引用差额。只有单方结果时不估另一方。"
                            "不延伸到站点所处城区、门到门便利性、准点率和假设条件。")
        if set(names) & {"search_train", "search_flight"}:
            instruction += " 按同一行读取班次、起点出发时间、终点到达时间和价格，不用其他行补字段。不要额外推荐未问的方案。"
        if "map_query" in names:
            instruction += " 只用核实的地标，地点有歧义就澄清，不替换成周边门店或相似名称。"
        if "search_weather" in names or "map_query" in names:
            instruction += " 只用本轮同一地点和日期的气象证据。昼夜温度只说白天和夜间，不改称最高最低。无实况不冒充当前值。用户未要求比较时只报所问时段，不追加与其他日期的比较。联网补查气温极值时一并说出来源与发布日。未核实指定来源时直接说明未核实，不以该来源引述。"
        if "search_flight" in names:
            instruction += (" 先用一个短句给结论，按用户指定字段和数量优先。泛问省内有哪些航班先概括到达城市，"
                            "普通单程概览通常只说两三句，按需点出最低价和最快的区别，不逐段照念，不追加推介。"
                            " 核对所有候选的报价、日期和各段时刻，用24小时制。最低价只限本批有报价的结果，"
                            "有跨日要说清。区分直达和中转，没有匹配项只说本次没查到。"
                            "中转仅按同一行逐段照录航班号和时刻，未询问航司时省略中转航司。只说本轮指定范围内的班次，未查到就停，不回引旧日期的报价或航班。未查的地点不能声称查过，不推断机场有无或航线停运。")
        if b.get("forecast_only"):
            instruction += " 这是更改日期的追问。只说本轮城市、日期和白天夜间天气气温，夜间数据说完即止。不要与旧实况或上次预报作比较。"
        if b.get("extremes_missing"):
            instruction += " 气温极值未核实。先说明缺少日极值，再按白天、夜间分别说预报。"
        if b.get("single_choice") and set(names) & {"recommend_fast_trip", "search_train", "search_flight"}:
            instruction += " 在内部权衡后只输出一条行程。只提选中行的班次（中转需含各段），不提对照组的编号、报价和时刻。不追加备选或假设。按用户限定字段作答，未限定时用两句说自身优势、班次、起止时刻、换乘和参考价，报完即止。"
        elif "recommend_fast_trip" in names and b.get("single_choice") is False:
            instruction += " 按用户要求给足指定数量。按到达时刻和价格比较时优先使用pair。每条一句分别列班次、时刻、转乘和价格。最后一句只给所问指标的定量比较，说完数字立即结束。不要补充票务数据以外的常识。"
        elif set(names) & {"search_flight", "search_train", "recommend_fast_trip"}:
            instruction += (" 普通推荐先给首选。若另有满足全部条件且有实际优势的行程，可以简短补充备选。"
                            "逐条核对完整班次、换乘、起止时刻与全程报价，只说本批可证的优势。数据不全就省略备选。"
                            "单查班次或限定字段时按原要求。")
        if set(names) & {"search_flight", "search_train", "recommend_fast_trip"}:
            instruction += " 班次时刻是精确数据，照抄阿拉伯数字 HH:MM，保留分钟和跨日，不能改成整点或半点。"
        payload["messages"] = [{**messages[0], "content":messages[0]["content"] + instruction}, *messages[1:]]
    for field in ("tools", "tool_choice", "parallel_tool_calls", "functions", "function_call"):
        payload.pop(field, None)


def unpack_result(result):
    for _ in range(4):
        if isinstance(result, dict):
            if "answer" in result:
                return result
            result = result.get("result")
        elif isinstance(result, str):
            try:
                # Some Hermes releases wrap MCP payloads in an untrusted data envelope.
                if result.startswith("<untrusted_tool_result ") and result.rstrip().endswith("</untrusted_tool_result>"):
                    result = result.partition("\n\n")[2].rsplit("</untrusted_tool_result>", 1)[0]
                result = json.loads(result)
            except ValueError:
                break
        else:
            break
    return {}


def read_turn(turn_id="", user_message=None, conversation_history=(), **_):
    if not turn_id or not isinstance(user_message, str):
        return
    begin_turn(turn_id)
    latest = compact(user_message)
    previous = [compact(row["content"]) for row in conversation_history or ()
                if row.get("role") == "user" and isinstance(row.get("content"), str)]
    if previous and previous[-1] == latest:
        previous.pop()
    with lock:
        filters[turn_id]=latest
        if len(filters)>256:
            filters.popitem(last=False)
    reply = short_reply(latest, previous)
    if not previous and re.fullmatch(r"(?:小德)?(?:请)?(?:帮我|给我)?(?:查|查询|查查|看看)(?:一下)?(?:今天|明天|后天)?(?:最早|最晚|最便宜)?的?(?:航班|机票|火车票|高铁)",latest):
        reply="您想去哪个城市？"
    repeat = previous and previous[-1].rstrip("吧") == latest.rstrip("吧")
    flight, train = bool(FLIGHT.search(latest)), bool(TRAIN.search(latest))
    # A bare mode selection supplies no travel date. Inherit only the active trip.
    if (SHORT_MODE.fullmatch(latest) and previous and TRIP_DESTINATION.search(previous[-1])
            and not FAST_DATE.search(previous[-1]) and not TRIP_DATE.search(previous[-1])
            and not re.search("近期|随便|不限|哪天|本月|下月|周末|假期|星期|周|号", previous[-1])):
        return {"context": "这是对上一轮行程的交通方式选择。检查本次行程用户是否已给出出发日期，若没有先只问日期，暂不搜索。"}
    if (not reply and not previous and flight and train and not FAST_REQUEST.search(latest)
            and not FAST_DATE.search(latest) and not TRIP_DATE.search(latest)
            and not re.search("近期|随便|不限|哪天|本月|下月|周末|假期|星期|周|号",latest)):
        return {"context": "核对用户是否提供了出发日。若要推荐具体班次但缺日期，只问哪天走，勿自行选日。一般知识比较可直接回答。"}
    if reply:
        policy = TurnReply(reply)
        context = f"这一轮只需简短回答：{reply}"
    elif policy := fast_trip_policy(latest, previous):
        context = (f"沿用用户明确提供的起点和目的地，只调用 {FAST_TRIP_TOOL} 取得一个本轮方案。"
                   if policy.required_tool else f"这一轮只需简短回答：{policy.text}")
    elif repeat and flight != train and SEARCH_TRIP.search(latest) and TRIP_DATE.search(latest):
        tool, kind = ("search_flight", "航班") if flight else ("search_train", "车票")
        policy = TurnReply(f"这次没拿到新的{kind}查询结果，请稍后再试。", f"mcp__flyai__{tool}")
        context = f"用户重新提出了同一个{kind}查询。必须在本轮重新调用 {policy.required_tool}，保留已确认的路线和日期。"
    else:
        policy = None
    if policy:
        with lock:
            turns[turn_id] = policy
            if len(turns) > 256:
                turns.popitem(last=False)
        return {"context": context}
    if (flight != train and TRIP_DATE.search(latest) and not LIVE_FLIGHT.search(latest)
            and not MIXED.search(latest) and re.search("只报|只说|只列|只给", latest)
            and re.search("车次|航班号", latest) and re.search("时间|几点|时刻", latest)):
        return {"context": "这是有日期的精确班次查询。条件足够时第一步直接调用对应票务工具，保留每一段的班次和时刻。"
                "不要说查找计划或复述用户要求。条件不足只澄清缺项。"}
    if (flight or train) and TRIP_DATE.search(latest) and choose_one(latest) and not LIVE_FLIGHT.search(latest):
        return {"context":"用户要你替他选一条行程。优先用 recommend_fast_trip 取得候选，按用户的交通方式和全部限制筛选。"
                "内部综合票价、发到时刻、总用时和换乘，只说最终选择这一条，不展开其他班次。"}
    if LIVE_FLIGHT.search(latest) and (FLIGHT_ID.search(latest) or "航班" in latest) and not MIXED.search(latest):
        return {"context": "实际运行状态只能用同一航班号、同日的航司或机场动态核实。票务和计划时刻不作依据。"
                "无日期的航迹、其他航班和搜索词内的日期都不能证明当天已起飞。用 web_search 定向检索，必要时再读原文，查不到就说未核实。区分离开登机口、离地、预计和实际到达。只答所问状态，不补充计划时间或无关信息。"}
    if (re.search(r"酒店|民宿|住宿|景点|景区|游玩", latest) and
            re.search(r"打车|走路|步行|走过|走到|开车|驾车|骑行|公交|地铁|用时|多久|怎么去|怎么走", latest)):
        return {"context": "区分找地点与查询产品。只问周边地点和走法时用一次 map_query，传 nearby 和实际出行方式。"
                "同时选一家住宿或一个景点并问到达方式时，优先在 search_hotel 或 search_poi 传 access_mode 和 access_origin，"
                "一次取得所选项和接驳路线。若已选定地点则直接用地图。保留每项已有结果。"}
    if (re.search("路线|怎么走|打车|步行|走路|开车|公交|地铁|骑车", latest)
            and re.search("天气|下雨|气温|降雨|降雪",latest)
            and not re.search("机票|高铁|航班|酒店|景点|机器人",latest)):
        return {"context":"路线和独立天气合用一次 map_query，在 weather 内填写城市列表 cities 与绝对日期列表 dates，不重复查询。"}
    if local_journey(latest):
        return {"context": "本轮市内走法或附近地点用 mcp__flyai__map_query。只比较多个已点名的嘉兴地标可用 compare_places。"
                "明确起点优先，其次承接本次行程起点，否则省略 origin，按终端。指定地点用 destination，就近走法一次传 nearby 类别和出行 mode，不分两次。"
                "未明确出行方式的走法只查 driving，明确方式按要求。只找最近位置用 mode=nearby，问远近用 distance。只报高德本轮核实的起终点、路线和用时，区分直线和实际路程。"
                "公交说清上下车站、线路和方向，区分首段与总步行。地点不明时按工具要求澄清，禁止改猜城市。禁止编造门口、楼层、票价或班次。三句内。"}
    if creative_only(user_message):
        return {"context":"直接输出纯文本，不用 Markdown、标题、开场或解释。若指定句数，按该数量分句，句末用句号，不增加对话中的标点。"}
    if re.search("笑话",latest) and re.search(r"[一二三四五六七八九十0-9]句",latest):
        return {"context":"严格按用户限定的句数，不加开场、附言或推介，简短对话可合在一句。"}
    if re.search("口味|小吃|好吃的",latest) and not re.search("门店|地址|餐厅|哪里|哪家|饭店|景点|查|搜索",latest):
        return {"context":"这是口味常识。优先选择当地有代表性的特产，直接用中文介绍，每样一句，别调用工具或追加门店和出行建议。"}
    if re.search("门牌号|门店",latest):
        return {"context":"用 web_search 核实门店。按要求只说名称及完整门牌地址，来源冲突就说不确定。"}
    if ORIGIN_REPLY.fullmatch(latest):
        return {"context":"用户补充的是出发地。先确认当前行程的出发车站或机场。已有城际班次时只查到发车站或起飞机场的市内接驳，"
                           "用 map_query，用户说当前位置且无其他定位时省略 origin，destination 为上轮行程首段的具体出发站点，"
                           "不是目的城市。未确定站点时保留日期和目的地先查班次；多个起点需确认。"}
    if previous and re.search("行李|直挂|联程|重新安检|出隔离区", latest) and any(FLIGHT.search(q) for q in previous[-4:]):
        return {"context": "这是对票务结果的追问。明确区分查到的分段报价和已出票的具体客票。票务组合无法证明联程、行李政策或中转手续。"
                "先核对用户是否提供了可验证的客票条件。一两句说清尚不能确定的事项和核实渠道，禁止索取或播报票号、订单号及身份信息，不估计可能性，不擅自挑选一组航班。"}
    if previous and len(latest) <= 32 and any(FLIGHT.search(q) or TRAIN.search(q) for q in previous[-4:]):
        return {"context": "只承接最近相关行程，除非明确回顾。省改城市、换城市、改日期或缩小查询范围时，按新范围重新查，不用之前的候选代替。"
                "价格、时间等追问仅比较用户当前所指的目的地。只继承用户确认的条件，工具候选日期不等于出发要求。"
                "新地名与原行程不同且交通方式也没有说清时，只请用户补充该地所属省市，不提供猜测选项，不同时试查多种交通。"
                "复述仅取最近相关查询的同一行程，时间用24小时制。语义残缺只问一句，已暂停就简短回应，不追加推荐。"}


def travel_fields(name,text):
    changes={}
    if name=="mcp__flyai__search_train" and "高铁" in text and not re.search("动车|不限|或火车|高铁和普速|不坐高铁|不要高铁|不考虑高铁|普快|普通列车",text):
        changes["high_speed_only"]=True
    if name=="mcp__flyai__search_flight":
        codes=re.findall(r"(?<![A-Z0-9])(?:[A-Z][A-Z0-9]|[0-9][A-Z])\d{3,4}[A-Z]?(?![A-Z0-9])",text.upper())
        if len(codes)==1:
            changes["transport_no"]=codes[0]
    if re.search("直达|直飞|不转机|不换乘",text) and not re.search("或中转|接受中转|可以中转",text):
        changes["journey_type"]=1
    if re.search("最早|首班|第一班",text):
        changes["sort_type"]=6
    elif re.search("末班|最后一班|最晚",text):
        changes["sort_type"]=7
    elif re.search("最便宜|最低价|价格最低|票价最低",text):
        changes["sort_type"]=3
    elif re.search("时间最短|最快|耗时最短",text):
        changes["sort_type"]=4
    if not re.search("往返|返程|去返|到达日期|落地日期|大后天|从今天到",text):
        days=set(re.findall("今天|明天|后天",text))
        if len(days)==1:
            changes["dep_date"]=(datetime.now(ZoneInfo("Asia/Shanghai")).date()+timedelta(days={"今天":0,"明天":1,"后天":2}[days.pop()])).isoformat()
    return changes


def weather_context(latest, arguments):
    subject = str(arguments.get("subject") or "")
    terms = ["市区", "郊区", "中国天气网", "中央气象台", "高德天气", "实况", "现在", "实时", "当前"]
    if re.search("天气|气温|温度|降雨|下雨|气象|预报", latest):
        terms.extend(["最高气温", "最低气温", "最高温", "最低温", "风力", "风向", "阵风", "风速"])
        if re.search("最高.{0,3}最低|最低.{0,3}最高", latest) and not re.search("票价|价格|费用|房价", latest):
            terms.extend(["最高", "最低"])
    terms.extend(p.removesuffix("市区").removesuffix("市")+"市气象台"
                 for p in arguments.get("cities") or [] if isinstance(p, str))
    missing = [term for term in terms if term in latest and term not in subject]
    if missing:
        return ("、".join(missing) + "。" + (subject or "天气"))[:300]


def skip_search(tool_name="", turn_id="", args=None, **_):
    with lock:
        if turn_id in text_only:
            return {"action":"block","message":"本轮工具阶段结束，直接输出最终答复。没有可信证据的部分说未核实。"}
    with lock:
        b = budgets.get(turn_id)
        latest = filters.get(turn_id, "")
        if b and tool_name != "robot_platform_dispatch":
            b["calls"] += 1
            if tool_name in WEB:
                b["web"] += 1
            if (b["final"] or b["calls"] > 6 or (tool_name in WEB and b["web"] > 3)
                    or time.monotonic() - b["started"] >= 17):
                b["final"] = True
                return {"action":"block","message":"无新增资料，直接回答已核实部分，不得擅自更换条件，缺失部分说未核实。"}
    if tool_name in WEB and isinstance(args, dict) and tool_name == "web_extract":
        urls = args.get("urls")
        if isinstance(urls, list) and len(urls) > 3:
            return {"action":"modify","args":{"urls":urls[:3]}}
    if tool_name.startswith("mcp__flyai__"):
        with lock:
            policy = turns.get(turn_id)
            latest = filters.get(turn_id,"")
        if policy and not policy.required_tool:
            if tool_name == "mcp__flyai__map_query":
                return {"action": "block", "message": "本轮停止调用工具，直接向用户确认地点。" + policy.text}
            return {"action": "block", "message": policy.text}
        if policy and policy.tool_fields is not None:
            if not policy.text:
                return {"action": "block", "message": "本轮已经取得一个推荐结果，请按本次返回回答。"}
            if tool_name != policy.required_tool:
                return {"action": "block", "message": f"本轮请只调用 {policy.required_tool}。"}
            return {"action": "modify", "args": policy.tool_fields}
        if (tool_name == "mcp__flyai__search_flight" and LIVE_FLIGHT.search(latest)
                and not re.search("票价|余票|机票|计划时刻和|计划和实际",latest)):
            return {"action":"block","message":"票务接口不能核实实际动态，请查机场或航司公开信息。"}
        if (tool_name == "mcp__flyai__map_query" and local_journey(latest)
                and (args or {}).get("nearby") and args.get("mode") == "nearby"
                and re.search("怎么走|怎么去|怎么到|如何去|如何到|怎样去", latest)
                and not re.search("公交|公共交通|地铁|换乘|巴士|步行|走路|走过去|徒步|骑|单车|省钱|便宜|不|别|巴士|大巴|无障碍|共享|几路|哪路|路车", latest)
                and not re.search("公交|步行|骑行|地铁", args["nearby"])):
            # Preserve Hermes' origin and category. A single lookup can also plan the route.
            return {"action": "modify", "args": {**args, "mode": "driving"}}
        if local_journey(latest) and tool_name in {"mcp__flyai__keyword_search","mcp__flyai__ai_search"}:
            return {"action":"block","message":"商品搜索不提供市内路线。按问题使用地标距离比较或核实公共交通资料。"}
        if (tool_name=="mcp__flyai__search_hotel" and (args or {}).get("poi_name") and
                re.search("附近|周边|离.{1,15}近",latest) and "酒店" in latest
                and not re.search("民宿|旅舍|客栈|公寓|评分|好评|最便宜|低价|青旅|星级|品牌|连锁",latest)
                and not (args or {}).get("key_words") and (args or {}).get("sort") not in ("price_asc","price_desc")):
            return {"action":"modify","args":{"key_words":args["poi_name"]+" 酒店","sort":"distance_asc","voice_request":latest[:400]}}
        if tool_name == "mcp__flyai__map_query" and isinstance((args or {}).get("weather"), dict):
            weather = args["weather"]
            parts = weather_context(latest, weather)
            if parts:
                return {"action":"modify","args":{"weather":{**weather,"subject":parts}}}
        if tool_name=="mcp__flyai__search_weather":
            fields={}
            parts = weather_context(latest, args or {})
            if parts:
                fields["subject"] = parts
            # Keep a single shared relative day on combined questions. Do not
            # replace distinct dates, date ranges or an explicit forecast range.
            if (FLIGHT.search(latest) or TRAIN.search(latest) or "直飞" in latest) and re.search("天气|气温|下雨",latest):
                days=set(re.findall("大后天|后天|明天|今天|明晚|今晚",latest))
                if len(days)==1 and not re.search(r"周|星期|未来|几天|[一二三四五六七八九十0-9]天|月[0-9]|[0-9]-[0-9]|次日|前一天|后一天|第[二三]天",latest):
                    offset={"今天":0,"今晚":0,"明天":1,"明晚":1,"后天":2,"大后天":3}[days.pop()]
                    fields["dates"]=[(datetime.now(ZoneInfo("Asia/Shanghai")).date()+timedelta(days=offset)).isoformat()]
                if "各说一句" in latest:
                    fields["subject"]=fields.get("subject",str((args or {}).get("subject") or "天气"))[:242]+"，用一句话说天气和最高最低气温。"
            if fields:
                return {"action":"modify","args":fields}
        if tool_name == FAST_TRIP_TOOL:
            fields = {}
            if (args or {}).get("mode") != "flight" and travel_fields("mcp__flyai__search_train", latest).get("high_speed_only"):
                fields["high_speed_only"] = True
            if re.search("直达|直飞|不换乘|不想换乘", latest) and not re.search("或中转|接受中转|可以中转|直飞或|直达或|不必直达|不要求直达", latest):
                if (args or {}).get("mode") in {"rail", "flight"} and "direct_only" not in args:
                    fields["direct_only"] = True
            if latest and "single_choice" not in (args or {}):
                if multiple_trips(latest):
                    fields["single_choice"] = False
                elif choose_one(latest):
                    fields["single_choice"] = True
            if fields:
                return {"action": "modify", "args": fields}
        if tool_name in {"mcp__flyai__search_flight","mcp__flyai__search_train"}:
            if not any(k.startswith("back_date") or k=="dep_date_start" for k in (args or {})):
                fields=travel_fields(tool_name,latest)
                fields["voice_request"]=latest[:400]
                if fields:
                    return {"action":"modify","args":fields}
        if tool_name=="mcp__flyai__search_poi" and re.search("小吃|好吃的|口味|门牌号|传统粽子",latest) and not re.search("景点|景区|游玩|美食街",latest):
            return {"action":"block","message":"美食和口味直接回答，真实门店地址请用 web_search 核对。"}

        if tool_name.removeprefix("mcp__flyai__") in READ_TOOLS and latest:
            return {"action":"modify","args":{"voice_request":latest[:400]}}


def record_search(tool_name="", turn_id="", result=None, **_):
    with lock:
        policy = turns.get(turn_id)
        b = budgets.get(turn_id)
        name = tool_name.removeprefix("mcp__flyai__")
        if b:
            data = unpack_result(result)
            b["ok"] = bool(data.get("answer") and not data.get("unavailable") and not data.get("clarify_location")
                           and data.get("returned") != 0)
            if name not in {"skills_list","skill_view","tool_search","tool_describe"}:
                b["tools"].append(name)
            latest = filters.get(turn_id,"")
            # A date-only follow-up has no weather noun for ready_for_speech.
            # Hermes already resolved the city and day. Keep mixed requests open.
            if (name == "search_weather" and len(b["tools"]) == 1 and b["ok"]
                    and data.get("source") == "高德天气" and not data.get("extremes_missing")
                    and re.fullmatch(r"(?:那|换成|改成)?(?:大?后天|明天|今天|周[一二三四五六日天]|[0-9]{1,2}[日号])(?:呢|怎么样|如何)?", latest)
                    and len((data.get("query") or {}).get("dates", [])) == 1):
                b["final"] = True
                b["forecast_only"] = True
            if name == "search_weather" and data.get("extremes_missing"):
                b["extremes_missing"] = True
            if (name == "search_weather" and data.get("source_status") == "unverified" and data.get("answer")
                    and len(b["tools"]) == 1 and ready_for_speech(b["tools"], latest)
                    and not MIXED.search(latest)):
                b["exact"] = data["answer"]
                b["final"] = True
            if name == "recommend_fast_trip":
                b["single_choice"] = (data.get("query") or {}).get("single_choice")
            elif name in {"search_train", "search_flight"} and len(b["tools"]) == 1 and b["ok"] and choose_one(latest):
                b["single_choice"] = True
            if name == "search_flight" and data.get("comparison") and isinstance(data.get("query"), dict):
                destination = data["query"].get("destination")
                if isinstance(destination, str):
                    b["destination"] = destination
            if name == "map_query" and data.get("weather"):
                b["tools"].append("search_weather")
            if name == "search_news" and data.get("query") and not MIXED.search(latest) and not re.search(
                    r"天气|气温|车票|机票|票价|怎么走|路线|酒店预订|机器人调度|再帮|还想|还有|另外|顺便|并查|附上链接|网址|读原文", latest):
                b["final"] = True
            if data.get("access") and isinstance(data["access"],dict):
                access = data["access"]
                b["access"] = bool(access.get("answer") and not (access.get("unavailable") or access.get("clarify_location")))
            if (name in {"map_query", "search_weather"} and data.get("clarify_location")
                    and ready_for_speech(b["tools"], latest)):
                b["final"] = True
            if data.get("places") or data.get("clarify_location"):
                b["partial"] = True
            if (name in {"search_flight", "search_train"} and
                    data.get("fields")==["service_number","departure_time"] and data.get("answer")
                    and not MIXED.search(latest) and not re.search(
                        "天气|下雨|多少度|酒店|景点|怎么|车程|打车|公交|地铁|接驳|去车站|走到|攻略|新闻|延误|实际",latest)
                    and not (TRAIN.search(latest) and FLIGHT.search(latest))):
                b["exact"] = data["answer"]
            if name in EXACT and data.get("answer") and not MIXED.search(latest):
                query = data.get("query") or {}
                if name=="company_profile" or query.get("scope") in {"airport_profile","device_location"}:
                    b["exact"] = data["answer"]
            if name in {"search_train","search_flight"} and data.get("returned") == 0 and not MIXED.search(latest) and not re.search("怎么|路线|打车|车程|天气|酒店|住宿|景点|地铁|公交|步行|导航", latest):
                b["failed"] = True
                b["final"] = True
        # A location clarification is evidence for Hermes. It must not replace
        # a successful product answer or prevent a more precise lookup.
        if policy and policy.required_tool == tool_name and "tool_trace_id" in str(result):
            if policy.tool_fields is not None:
                turns[turn_id] = policy._replace(text="")
            else:
                turns.pop(turn_id, None)


def grounded_reply(turn_id="", **_):
    with lock:
        filters.pop(turn_id,None)
        text_only.pop(turn_id,None)
        policy = turns.pop(turn_id, None)
        b = budgets.pop(turn_id, None)
    if policy:
        return policy.text
    if b and b["exact"] and len(b["tools"]) == 1:
        return b["exact"]
    return None


text_only = OrderedDict()


def approve_creative(turn_id, text):
    with lock:
        b = budgets.get(turn_id)
        final = b and b["final"] and not b["exact"] and not b["failed"]
        if turn_id in turns or not (creative_only(text) or final) or filters.get(turn_id)!=compact(text):
            return False
        text_only[turn_id] = True
        if len(text_only)>256:
            text_only.popitem(last=False)
        return True


def register(ctx):
    grounded_reply.prepare_voice_request = prepare_voice_request
    grounded_reply.allow_text_stream = approve_creative
    ctx.register_hook("pre_llm_call", read_turn)
    ctx.register_hook("pre_tool_call", skip_search)
    ctx.register_hook("post_tool_call", record_search)
    ctx.register_hook("transform_llm_output", grounded_reply, hold_stream=True)
