"""Dated, reviewed local facts and narrow tool routing for known unsupported tasks."""
import json
import re
from functools import lru_cache
from pathlib import Path


LOCAL_REPLIES = {
    "greeting": "你好，我是德创数字的航班助手小德，可以帮您查航班、火车票和各类交通出行方式。",
    "identity": "我是德创数字的航班助手小德，可以帮您查航班、火车票，比较交通出行方式，也能查询酒店、景点和旅游产品。",
    "hotel_dates": "请问您哪天入住、哪天离店？我再按日期查询酒店。",
    "farewell": "好的，有需要再叫我。",
    "pause_conversation": "好，有需要再告诉我。",
    "repeat_query": "这句我没听清，能再说一遍吗？",
}

AIRPORT = r"(?:嘉兴)?南湖机场|JNH"
SOUTH_STATION = r"嘉兴南站"
DATA_CENTER = r"(?:嘉兴)?(?:中国航信|中航信)(?:(?:嘉兴|云)?数据中心)?"
USER_LOCATION = re.compile(r"(?:我|我们)(?:现在|目前|人)?在[^哪]")


@lru_cache(maxsize=1)
def airport_facts():
    return json.loads((Path(__file__).parent / "knowledge" / "jiaxing-airport.json").read_text())


def deployment_search_hint(latest, prior_questions):
    if not re.search(r"你(?:们)?这(?:里|儿|边)?附近|这(?:里|儿|边)附近|咱们这附近", latest):
        return ""
    if any(USER_LOCATION.search(prior) for prior in (*prior_questions, latest)):
        return ""
    return "本轮检索范围：浙江省嘉兴市南湖区示例路周边。"


def model_location_text(text):
    """Use the public street area when prior service text is sent to a model."""
    site = airport_facts()["deployment_site"]
    return (
        text.replace(site["name"], "示例路周边")
        .replace("中国航信嘉兴数据中心", "示例路周边")
        .replace(site["address"], "示例路周边")
    )


def ground_reply_issue(text):
    # FlyAI has no dedicated navigation endpoint. Product/nearby distances are
    # not evidence for a route's distance, fare or duration, even as estimates.
    numeric = r"(?:\d+(?:\.\d+)?\s*(?:[—–\-~～至到]\s*\d+(?:\.\d+)?)?|[一二三四五六七八九十百]+)\s*(?:公里|千米|km|分钟|小时|元|块钱)|[¥￥]\s*\d"
    if re.search(numeric, text, re.I):
        return "unverified_route_numbers"
    if re.search(r"(?:没有|暂无|无).{0,12}直达|(?:需要|必须|(?<!无)需)换乘|并非.{0,12}直接到达", text):
        return "unverified_no_direct_transit"
    return None


def grounded_transport_reply(history, searched, max_tokens=4096):
    """Safe fallback to dated verified facts when a route draft overclaims."""
    if max_tokens < 512:
        return "可选择打车或网约车；送机到二楼出发层，接机在一楼按现场指引。公交可核对98路等机场接驳。尚未取得可靠的具体换乘、耗时或车费，请以实时地图为准。"
    recent = "\n".join(m.get("content", "") for m in history[-8:] if m.get("role") == "user")
    facts = airport_facts()
    guide = facts["sources"]["airport-transport-guide"]
    address = ""
    if re.search(r"中国航信|中航信|1001", recent):
        address = "您提到的中国航信，如指嘉兴数据中心，地图登记地址为南湖区示例路1001号，可用该地址与嘉兴南湖机场作为导航起终点。\n\n"
    checked = "本次补充搜索仍未取得" if searched else "目前未取得"
    return (
        address
        + "可选择打车或网约车；机场送机到二楼出发层，接机在一楼按出租车、网约车上客区指引。\n\n"
        + "已公布的机场公交接驳包括98路（嘉兴南站）、61路（秀洲区行政中心公交枢纽）、快3路（运河新区公交枢纽）及古镇旅游专线G2。"
        + f"这是[{guide['date']}发布的交通指南]({guide['url']})中的接驳信息，具体站点、班次及是否适合您的起终点，请以公交运营方或实时地图为准。\n\n"
        + checked + "可核实的具体换乘路线、距离、耗时和车费，出发前请使用实时地图核对。"
    )


def verified_data_center_route(question):
    """Directions available from the reviewed airport guide and verified address."""
    airport = r"(?:嘉兴)?南湖机场|JNH"
    center = r"(?:嘉兴)?(?:中国航信|中航信)(?:嘉兴|云)?数据中心"
    boundary = r"(?=$|[\s，。！？、的]|怎么|如何|路线|出行|交通|公交|打车)"
    outbound = re.search(rf"(?:{airport})\s*(?:到|前往|去)\s*{center}{boundary}", question, re.I)
    inbound = re.search(rf"{center}\s*(?:到|前往|去)\s*(?:{airport})", question, re.I)
    if bool(outbound) == bool(inbound):
        return None
    guide = airport_facts()["sources"]
    address = f"[中国航信嘉兴数据中心]({guide['travelsky-map']['url']})在嘉兴市南湖区示例路1001号。"
    if outbound:
        simple = "落地后可从航站楼一楼到达层按指引乘出租车或网约车直达。"
    else:
        simple = "从数据中心可乘出租车或网约车到机场航站楼二楼出发层。"
    return (
        address + simple + "\n\n"
        "想坐公交，可从机场与嘉兴南站之间的98路接驳查起，另外规划嘉兴南站与数据中心之间的一段。"
        "请出发前用地图核对班次、换乘和车费。"
        f"[机场接驳和上客指引]({guide['airport-transport-guide']['url']})"
    )


def simple_ground_route(question, origin, destination):
    """Match a pair of endpoints and a route request without extra conditions."""
    prefix = r"(?:那[，,\s]*)?(?:(?:请问|麻烦|帮我查一下|你说)[，,\s]*)?(?:我想|我们想)?(?:从)?"
    verb = r"\s*(?:(?:怎么|如何)(?:坐车|坐公交)?去|到|前往|去)\s*"
    suffix = (
        r"[，,\s]*(?:的)?(?:要|该)?(?:怎么(?:走|去|过去|坐车|坐公交)|如何(?:乘车|过去)|"
        r"坐(?:什么|哪路)公交(?:车)?|坐什么车|(?:公交|公交车)怎么坐|"
        r"有(?:没有)?(?:直达)?公交(?:车)?(?:吗|不|可以坐)?|想坐公交(?:车)?|公交(?:线路|路线|车)?)?"
        r"(?:最方便|比较方便|方便一点|最合适)?(?:啊|呀|吗|呢)?"
        r"(?:[，,。\s]*想坐公交(?:车)?)?[。！？?\s]*"
    )
    return re.fullmatch(rf"{prefix}(?:{origin}){verb}(?:{destination}){suffix}", question.strip(), re.I)


def verified_station_shuttle(question):
    outbound = simple_ground_route(question, AIRPORT, SOUTH_STATION)
    inbound = simple_ground_route(question, SOUTH_STATION, AIRPORT)
    if not (outbound or inbound):
        return None
    origin, destination = ("嘉兴南湖机场", "嘉兴南站") if outbound else ("嘉兴南站", "嘉兴南湖机场")
    guide = airport_facts()["sources"]["airport-transport-guide"]
    return (
        f"从{origin}到{destination}，可以查 **98路公交**。"
        f"机场在 {guide['date']} 发布的交通指南中列出了这条接驳线路。"
        "具体上车点、发车间隔和首末班，请出发前用实时公交或地图确认。\n\n"
        f"[机场交通指南]({guide['url']})"
    )


def data_center_station_route(question, prior_questions):
    site_names = DATA_CENTER
    if not any(USER_LOCATION.search(prior) for prior in prior_questions):
        site_names += r"|这里|这儿|这边"
    outbound = simple_ground_route(question, site_names, SOUTH_STATION)
    inbound = simple_ground_route(question, SOUTH_STATION, site_names)
    if not (outbound or inbound):
        return None
    facts = airport_facts()
    site = facts["deployment_site"]
    origin, destination = ("中国航信云数据中心", "嘉兴南站") if outbound else ("嘉兴南站", "中国航信云数据中心")
    return (
        f"从{origin}到{destination}，可在地图里设置这两个地点规划公交，也可叫车直达。"
        f"数据中心在{site['location']}{site['address']}。"
        "我没有核实这段路的具体公交车次、耗时或车费，请以地图当时的结果为准。\n\n"
        f"[数据中心地图位置]({facts['sources']['travelsky-map']['url']})"
    )


def request_context(history):
    users = [m["content"] for m in history if m.get("role") == "user"]
    latest = users[-1] if users else ""
    compact = re.sub(r"[\s，。！？,.!?～~]+", "", latest)
    if re.fullmatch(r"(?:你好|您好|嗨|哈喽)(?:呀|啊)?(?:小德|小格|小迪|小腾|小河|小优)?", compact):
        return "greeting", "最新消息只是问候；只以德创数字航班助手小德身份简短回应，不重复历史查询。"
    if re.fullmatch(r"(?:你)?(?:退下|退出(?:对话|聊天)?|再见|拜拜|现在关机|关机|先到这里|先这样)(?:吧|了|啊)?", compact):
        return "farewell", ""
    if re.fullmatch(r"(?:先)?暂停(?:一下|吧)?", compact):
        return "pause_conversation", ""
    unnamed_stop = re.fullmatch(r"(?:请|我要|我想|帮我)?(?:前往|去|到)(迎宾点|集合点|上车点|接送点|接驳点)", compact)
    if unnamed_stop:
        place = unnamed_stop[1]
        if not any(place in prior and re.search(r"机场|车站|中心|号楼|东区|西区", prior) for prior in users[-4:-1]):
            return "clarify_destination", f"您说的是哪里的{place}？"
    if re.fullmatch(
        r"他一说话它就它就会|把温度开过去到那边|帮我查一下你好小德",
        compact,
    ):
        return "repeat_query", ""
    if len(users) == 1 and not any(m.get("role") == "assistant" for m in history) and re.fullmatch(
        r"这个|那个|(?:帮我|给我|你)?推荐(?:一下)?", compact,
    ):
        return "repeat_query", ""
    if re.fullmatch(r"(?:重新说一下|再说一下|请问)?(?:你是谁(?:你?能(?:干|做)什么)?|你叫什么(?:名字)?|你?能(?:干|做)什么|你有什么功能|介绍一下你自己)", compact):
        return "identity", "最新消息只询问服务身份或能力；介绍德创数字航班助手小德，不调用查询工具。"
    if re.fullmatch(
        r"(?:小德|请问)?(?:你(?:现在)?(?:用的|用|是|背后是|基于)?(?:什么|啥|哪个)(?:大语言|大)?模型"
        r"|你(?:的)?(?:模型|底层模型|后端模型)(?:ID|名|名字|版本)?(?:是什么|叫什么|是啥)"
        r"|你是(?:通义千问|千问|Qwen)[\w.-]*吗)(?:呀|啊|呢|吗)?",
        compact, re.I,
    ):
        return "identity", ""
    if re.fullmatch(r"(?:请问)?(?:今天|现在)(?:是)?(?:几号|几月几号|什么日期)(?:呀|啊|呢)?", compact):
        return "calendar_date", "最新消息只问今天的日期，按当前北京时间回答。"
    if re.fullmatch(
        r"(?:小德)?(?:请问)?(?:现在)?(?:(?:你|我们|咱们|这(?:台)?设备)(?:现在)?(?:是)?在|这里(?:是)?|在)"
        r"(?:哪(?:儿|里)?|什么地方)(?:啊|呢|呀|吗)?",
        compact,
    ):
        return "deployment_site", ""

    # A simple place/hotel search with no stay dates needs one clarification,
    # not invented prices or example booking URLs. Preserve dated follow-ups.
    hotel = r"酒店|民宿|住宿|宾馆|客栈"
    dates = r"\d{1,4}[-/年月]\d{1,2}|今天|明天|后天|今晚|明晚|下周|周[一二三四五六日天末]|星期|住[一二三四五六七八九十\d]+[天晚]"
    positive_latest = re.sub(r"(?:别|不要|不看|不推荐)(?:推荐)?(?:酒店|住宿|景点)", "", latest)
    simple_hotel = re.search(r"(?:酒店|民宿|宾馆|客栈)[吧啊吗呢？?]*$", positive_latest.strip())
    policy_question = re.search(r"套餐|团购|通兑|退改|取消|政策|发票|手续|宠物|介绍|是什么|已订|订单|上次|之前|上一|同样|一样", latest)
    dated_hotel_history = any(re.search(hotel, text) and re.search(dates, text) for text in users[-4:])
    if simple_hotel and not policy_question and not re.search(dates, latest) and not dated_hotel_history:
        return "hotel_dates", "最新消息是未给入住和离店日期的酒店查询，允许使用官方工具搜索参考商品；无日期结果不代表指定日期房价或库存。"

    recent = "\n".join(users[-4:])
    # Jiaxing alone is insufficient: a restaurant/hotel query must retain tools.
    if not re.search(r"嘉兴|南湖机场|嘉湖机场|\bJNH\b|中国航信|中航信", recent, re.I) and not re.search(
        r"这里|这儿|这边|离你|当前位置|咱们附近|我们附近", latest,
    ):
        return None, ""
    facts = {key: value for key, value in airport_facts().items() if key not in {"deployment_site", "nearby_reference"}}
    facts["sources"] = {key: value for key, value in facts["sources"].items() if key != "travelsky-map"}
    context = "本地人工核验资料（核验日期不是实时查询时间；按每项来源日期使用，不能当作当日班次或报价）：\n" + json.dumps(facts, ensure_ascii=False)
    context += "\n本地旅行问询的默认区域为浙江省嘉兴市南湖区示例路周边。用户给出其他地点时用该地点。"
    # Explicit product/flight requests keep all official travel tools available.
    product = r"航班|机票|飞往|直飞|余票|飞机票|火车|高铁|车次|酒店|民宿|住宿|套餐|门票|景点|预订|预约|租车|包车|接送机|订票|买票|餐厅|餐馆|烧烤|网吧|美食|饭店"
    question = latest
    if len(users) > 1 and re.fullmatch(r"(?:那|就|都|再|请)*(?:帮我|给我)?(?:查|看)(?:一下|下|看)?[。！？?\s]*", latest):
        question = users[-2]
    positive = re.sub(r"(?:别|不要|不看|不推荐)(?:推荐)?(?:酒店|住宿|景点)", "", question)
    if re.search(product, positive):
        return None, context
    if re.search(r"怎么走|怎么去|如何去|交通|路线|公交|地铁|打车|自驾|前往|到机场|去机场|到中国航信", positive):
        return "jiaxing_ground", context + "\n若本轮询问嘉兴南湖机场的地面路线，优先参考已核实的接驳点；缺少具体起终点时只追问必要地点。其他地点以用户本轮给出的地点为准。不以商品搜索冒充实时导航，不猜费用、道路或耗时。"
    if re.search(r"嘉兴|南湖机场|嘉湖机场|\bJNH\b", positive, re.I) and re.search(
        r"介绍|通航|开通|开放|客运|货运|位置|在哪|地址|机场信息|跑道|规模|机场代码|三字码", positive
    ):
        return "jiaxing_background", context + "\n若是询问机场基本情况，可直接使用带日期的核验资料；动态业务照常查询。"
    return None, context
