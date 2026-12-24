"""Render business facts and URLs from the SAME tool item, never model prose."""
import json
import re
from datetime import date, datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .contracts import HOTELS, TRANSPORT
from .tools import no_flight_candidates, no_train_candidates
from .tracing import record


URL_CHAR = r"[^\s<>()\[\]\"'，。；！？、（）]|\([^\s<>()]*\)"
HOST = r"(?<![a-z0-9_@.-])(?:[a-z0-9-]+\.)+(?:com|cn|org|net|gov|edu|io|top|travel|info|ai)(?![a-z0-9.-])"
WEB_URL = rf"(?:(?:https?://|www\.)(?:{URL_CHAR})+|{HOST}(?::[0-9]{{1,5}})?(?:[/?#](?:{URL_CHAR})*)?)"
MARKDOWN_URL = re.compile(
    rf"!?\[([^\[\]\r\n]*)\]\(<?{WEB_URL}>?(?:[ \t]+\"[^\"\r\n]*\")?\)", re.I
)
PLAIN_URL = re.compile(rf"<?{WEB_URL}>?", re.I)
NAVIGATION_LABEL = re.compile(
    r"(?:点击|点此|点这里|立即)?\s*(?:预[订定](?:链接)?|购买|购票|查看详情|详情链接)|点击查看"
)
NAVIGATION_PROMPT = re.compile(
    r"(?:请\s*)?(?:点击|点此|点这里)\s*(?:(?:下面|下方|上方|这个|此处)?\s*链接\s*)?"
    r"(?:进行\s*)?(?:预[订定]|购买|购票|查看详情)"
)
URL_REFERENCE = re.compile(rf"(?m)^\s*\[[^\]\r\n]+\]:[ \t]*<?{WEB_URL}>?[^\r\n]*$", re.I)
HTML_LINK = re.compile(r"(<a\b[^>]*\bhref\s*=[^>]+>)(.*?)</a\s*>", re.I | re.S)


def without_web_links(text):
    """Keep the readable answer while dropping URLs and link-only navigation."""
    content = URL_REFERENCE.sub("", text)
    content = MARKDOWN_URL.sub(
        lambda match: "" if NAVIGATION_LABEL.fullmatch(match[1].strip()) else match[1],
        content,
    )
    content = HTML_LINK.sub(lambda match: match[2] if PLAIN_URL.search(match[1]) else match[0], content)
    content = re.sub(r"<img\b[^>]*>", lambda match: "" if PLAIN_URL.search(match[0]) else match[0], content, flags=re.I)
    content = PLAIN_URL.sub("", content)
    content = NAVIGATION_PROMPT.sub("", content)
    if content == text:
        return text
    # A link-only line may leave a label or a punctuation mark behind.
    content = re.sub(r"(?m)^[ \t]*(?:(?:网页|官网|预订|商品|参考|详情)?(?:网址|链接)[：:]?)?[ \t]*[。；，:]?[ \t]*$", "", content)
    return re.sub(r"\n{3,}", "\n\n", content).strip() or "这条回复只包含链接。"


def neutralize_visible_text(text):
    # Keep original booking/image URLs, including any non-ASCII path segment.
    parts = re.split(r"(https?://[^\s<>\[\]()]+)", text)
    for i in range(0, len(parts), 2):
        visible = parts[i].replace("基于飞猪搜索结果", "基于本次搜索结果").replace("由飞猪提供的信息", "本次查询返回的信息")
        parts[i] = re.sub(r"fly\s*ai", "查询服务", re.sub(r"飞\s*猪|飛\s*豬", "查询平台", visible), flags=re.I)
    return "".join(parts)


def plain(value):
    # External text is data, not executable Markdown or a source of new links.
    return re.sub(r"[\[\]<>`!*]", "", str(value if value is not None else "")).strip()


def url(value):
    if not isinstance(value, str) or re.search(r"[\s<>\\\[\]()]", value):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    return value if parts.scheme in {"http", "https"} and parts.hostname and not parts.username and not parts.password else None


def amount(value):
    found = re.search(r"\d+(?:\.\d+)?", str(value or ""))
    return float(found[0]) if found else None


def source_items(result):
    data = result.get("data")
    if isinstance(data, dict) and isinstance(data.get("itemList"), list):
        items = [i.get("info", i) for i in data["itemList"] if isinstance(i, dict)]
        return [i for i in items if isinstance(i, dict)]
    return []


def query_label(name, args):
    if name in TRANSPORT:
        label = " · ".join(plain(args[k]) for k in ("dep_date", "origin", "destination", "seat_class_name") if args.get(k))
        journey_type = {1: "仅直达", 2: "仅中转"}.get(args.get("journey_type"))
        if journey_type:
            label += " · " + journey_type
        if args.get("back_date"):
            label += " · 返程" + plain(args["back_date"])
        if args.get("dep_date_start"):
            label += " · 出发日期范围" + plain(args["dep_date_start"]) + "至" + plain(args.get("dep_date_end"))
        return label
    if name in HOTELS:
        a, b = args.get("check_in_date"), args.get("check_out_date")
        nights = f"，{(date.fromisoformat(b) - date.fromisoformat(a)).days}晚" if a and b else ""
        return plain(args.get("dest_name")) + (f" · {a}入住，{b}离店{nights}" if a and b else "")
    return plain(args.get("city_name") or args.get("keyword") or str(args.get("query") or "搜索结果").split("\n", 1)[0])


def records(value):
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def duration(value):
    text = plain(value)
    if text.startswith("-"):
        return ""
    return text + "分钟" if re.fullmatch(r"\d+(?:\.\d+)?", text) else text


def price_text(value):
    text = plain(value)
    return text + "元" if re.fullmatch(r"\d+(?:\.\d+)?", text) else text


def station(segment, prefix, flight=False, with_terminal=False):
    name = plain(segment.get(prefix + "StationName") or segment.get(prefix + "CityName") or segment.get(prefix + "StationCode"))
    code = plain(segment.get(prefix + "StationCode"))
    if flight and code and code != name:
        name += f"（{code}）"
    terminal = plain(segment.get(prefix + "Term")) if with_terminal else ""
    return " ".join(filter(None, (name, terminal)))


def first_and_last(origin, destination):
    if not origin and not destination:
        return ""
    return (origin or "未提供出发地") + " → " + (destination or "未提供到达地")


def render_transport(name, item, index):
    flight = name == "search_flight"
    journeys = records(item.get("journeys"))
    heading = f"{index}. " + ("航班方案" if flight else "火车方案")
    lines = []
    if len(journeys) > 1 and duration(item.get("totalDuration")):
        lines.append("方案总耗时：" + duration(item["totalDuration"]))
    for position, journey in enumerate(journeys, 1):
        segments = records(journey.get("segments"))
        journey_type = plain(journey.get("journeyType")) or ("多段行程" if len(segments) > 1 else "")
        total = duration(journey.get("totalDuration") or (item.get("totalDuration") if len(journeys) == 1 else None))
        waiting = duration(journey.get("transferDuration"))
        details = []
        if segments:
            details.append(first_and_last(station(segments[0], "dep", flight), station(segments[-1], "arr", flight)))
        details.extend([journey_type, f"全程{total}" if total else ""])
        if waiting:
            details.append(("换乘等待" if len(segments) <= 2 else "换乘等待合计") + waiting)
        label = " · ".join(filter(None, details))
        if len(journeys) == 1 and label:
            heading = f"{index}. {label}"
        elif label:
            lines.append(f"行程 {position}：{label}")
        for segment_index, segment in enumerate(segments):
            departure = station(segment, "dep", flight, with_terminal=True)
            arrival = station(segment, "arr", flight, with_terminal=True)
            if segment_index:
                previous_arrival = station(segments[segment_index - 1], "arr", flight, with_terminal=True)
                if previous_arrival or departure:
                    connection = previous_arrival or departure
                    if previous_arrival and departure and previous_arrival != departure:
                        connection += " → " + departure
                    lines.append("换乘地点：" + connection)
            route = first_and_last(departure, arrival)
            date_time = " → ".join(plain(segment.get(field)) for field in ("depDateTime", "arrDateTime"))
            operator = plain(segment.get("marketingTransportName") or segment.get("transportType"))
            transport_id = plain(segment.get("marketingTransportNo"))
            elapsed = duration(segment.get("duration"))
            fare_class = plain(segment.get("seatClassName"))
            quantity = plain(segment.get("quantity"))
            line = "；".join(filter(None, (
                " ".join(filter(None, (operator, transport_id))),
                route, date_time if date_time != " → " else "", fare_class,
                f"本段{elapsed}" if elapsed else "",
                ("上游返回数量 " + quantity) if quantity else "",
            )))
            if line:
                lines.append(line)
            for stop in records(segment.get("stopInfos")):
                place = plain(stop.get("stationName") or stop.get("cityName") or stop.get("stationCode"))
                time = " → ".join(filter(None, (plain(stop.get("arrDateTime")), plain(stop.get("depDateTime")))))
                terminals = " → ".join(filter(None, (plain(stop.get("arrTerm")), plain(stop.get("depTerm")))))
                minutes = duration(stop.get("duration"))
                stop_fields = [place, time, terminals]
                if minutes:
                    stop_fields.append("停留" + minutes)
                lines.append("经停：" + "；".join(filter(None, stop_fields)))
    return [heading, *lines]


ITEM_FIELDS = (
    ("address", "地址"), ("cityName", "城市"), ("hotelName", "关联酒店"),
    ("brandName", "酒店品牌"), ("interestsPoi", "周边"), ("nearbyPoi", "周边"),
    ("star", "类型"), ("decorationTime", "装修时间"), ("score", "评分"),
    ("scoreDesc", "评分说明"), ("review", "点评"), ("listRank", "榜单"),
    ("sellPoint", "包含及限制"), ("sellingPoint", "套餐卖点及适用说明"), ("benefit", "权益"),
)


def render_variants(product):
    variants = product.get("skuCommissionStruct")
    if not isinstance(variants, dict):
        return []
    lines = []
    for label, variant in variants.items():
        if isinstance(variant, dict) and variant.get("price") is not None:
            name = "未给出名称的规格" if label.isdecimal() else plain(label)
            price = price_text(variant["price"])
            if price:
                lines.append(f"规格 {name}：搜索返回参考价 {price}")
    return lines


def render_item(name, item, index):
    if name in TRANSPORT:
        lines = render_transport(name, item, index)
    else:
        lines = [f"{index}. " + plain(item.get("name") or item.get("title") or "搜索返回商品")]
    price = transport_or_product_price(item)
    if price is not None:
        lines.append("搜索返回参考价：" + price_text(price))
    adult_price = item.get("adultPrice")
    if adult_price not in (None, "") and adult_price != price:
        lines.append("成人参考价：" + price_text(adult_price))
    for key, label in ITEM_FIELDS:
        if item.get(key) not in (None, ""):
            lines.append(label + "：" + plain(item[key]))
    latitude, longitude = plain(item.get("latitude")), plain(item.get("longitude"))
    if latitude and longitude:
        lines.append(f"坐标：纬度 {latitude}，经度 {longitude}")
    tags = item.get("tags")
    if isinstance(tags, list):
        tags = "、".join(plain(tag) for tag in tags if isinstance(tag, str) and tag.strip())
    if isinstance(tags, str) and tags:
        lines.append("搜索标签：" + plain(tags))
    if name == "search_poi":
        for key, label in [("category", "类别"), ("poiLevel", "景区等级")]:
            if item.get(key):
                lines.append(label + "：" + plain(item[key]))
        free_status = plain(item.get("freePoiStatus"))
        if free_status:
            status = {"FREE": "免费", "NOT_FREE": "非免费", "UNKNOWN": "未明确"}.get(free_status, free_status)
            lines.append("上游标注的景区免票状态：" + status)
        ticket = item.get("ticketInfo")
        if isinstance(ticket, dict):
            details = [plain(ticket.get("ticketName")), "搜索返回参考价：" + (price_text(ticket.get("price")) or "未提供")]
            if ticket.get("priceDate"):
                details.append("价格对应日期：" + plain(ticket["priceDate"]))
            lines.append("门票：" + "；".join(filter(None, details)))
            lines.extend(render_variants(ticket))
        elif ticket:
            lines.append("门票信息：" + plain(ticket))
        if item.get("description"):
            lines.append("介绍：" + plain(item["description"]))
    lines.extend(render_variants(item))
    for picture in dict.fromkeys(filter(None, (url(item.get("picUrl")), url(item.get("mainPic"))))):
        lines.append("![](" + picture + ")")
    for booking in dict.fromkeys(filter(None, (url(item.get("jumpUrl")), url(item.get("detailUrl"))))):
        lines.append("[点击预订](" + booking + ")")
    return "\n\n".join(lines)


def transport_or_product_price(item):
    return next((item[key] for key in ("ticketPrice", "price", "adultPrice") if item.get(key) not in (None, "")), None)


def cheapest_previous_transport(history, tool):
    """Compare the latest turn's search items. Do not use prose or requery prices."""
    turn = []
    for message in reversed(history[:-1]):
        if message.get("role") == "user":
            break
        turn.append(message)
    call_ids = {
        call.get("id") for message in turn if message.get("role") == "assistant"
        for call in message.get("tool_calls", []) if call.get("function", {}).get("name") == tool
    }
    candidates = []
    for message in turn:
        if message.get("role") != "tool" or message.get("tool_call_id") not in call_ids:
            continue
        try:
            payload = json.loads(message["content"])
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict) or not payload.get("ok") or not isinstance(payload.get("result"), dict):
            continue
        for item in source_items(payload["result"]):
            price = str(transport_or_product_price(item)).strip()
            match = re.fullmatch(r"(?:¥|￥|CNY)?\s*(\d+(?:\.\d+)?)\s*(?:元)?", price, re.I)
            if match:
                candidates.append((float(match[1]), item))
    if not candidates:
        return "上一轮没有可供比较的明确报价。您可以把刚才的候选方案发给我，我帮您比较；本轮没有重新查询。"
    cheapest = min(candidates, key=lambda candidate: candidate[0])[1]
    return "刚才返回且有报价的方案中，这一条参考价最低。本轮没有重新查询。\n\n" + render_item(tool, cheapest, 1)


def scheduled_time(value, zone):
    if not isinstance(value, str) or len(value) <= 10:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment.astimezone(zone) if moment.tzinfo else moment.replace(tzinfo=zone)


def departure_time(journey, reference):
    segments = records(journey.get("segments"))
    return scheduled_time(segments[0].get("depDateTime"), reference.tzinfo) if segments else None


def transport_speed_summary(outcomes, date, not_before=None, *, by_arrival=False):
    fastest = {}
    labels = {"search_flight": "航班", "search_train": "火车"}
    zone = not_before.tzinfo if not_before else ZoneInfo("Asia/Shanghai")
    metric = "到达时间" if by_arrival else "耗时"
    for outcome in outcomes:
        name = outcome["tool"]
        if name not in labels or not outcome.get("ok"):
            continue
        times = []
        for item in source_items(outcome["result"]):
            journeys = records(item.get("journeys"))
            if len(journeys) != 1:
                continue
            journey = journeys[0]
            segments = records(journey.get("segments"))
            if not segments or not str(segments[0].get("depDateTime") or "").startswith(date):
                continue
            if not_before or by_arrival:
                departure = scheduled_time(segments[0].get("depDateTime"), zone)
                if departure is None or (not_before and departure <= not_before):
                    continue
            if by_arrival:
                arrival = scheduled_time(segments[-1].get("arrDateTime"), zone)
                if arrival and arrival > departure:
                    times.append(arrival)
                continue
            total = str(journey.get("totalDuration") or item.get("totalDuration") or "")
            if re.fullmatch(r"[1-9]\d*", total):
                times.append(int(total))
        if times:
            fastest[name] = min(times)
    scope = "尚未出发的同日" if not_before else "同日"
    if len(fastest) != 2:
        available = "、".join(labels[name] for name in fastest)
        if available:
            if by_arrival:
                earliest = next(iter(fastest.values()))
                return f"这次仅查到{available}的可比到达时间，最早{earliest.month}月{earliest.day}日{earliest:%H:%M}到达。"
            return f"{scope}候选中，这次只拿到有可比{metric}的{available}方案，未能比较两种方式。"
        return f"这次没有拿到{scope}航班和火车的可比{metric}，暂时无法判断哪种更快。"
    air, train = fastest["search_flight"], fastest["search_train"]
    if by_arrival:
        difference = round(abs(air - train).total_seconds() / 60)
        earlier = "两种方式同一时间到达" if not difference else f"{'航班' if air < train else '火车'}早到{difference}分钟"
        return (
            f"按本次候选的最早到达时间，航班{air.month}月{air.day}日{air:%H:%M}到达，"
            f"火车{train.month}月{train.day}日{train:%H:%M}到达，{earlier}。"
            "请另留出到机场或车站、值机和安检的时间。"
        )
    conclusion = "两种方式一样快" if air == train else f"{'航班' if air < train else '火车'}少{abs(air-train)}分钟"
    return (
        f"按本次返回的{scope}方案比较，最快航班{air}分钟，最快火车{train}分钟，{conclusion}。"
        "这是上游方案耗时，到机场或车站、值机和安检时间需要另算。"
    )


def render_results(outcomes, limit=None, assumption="", not_before=None):
    blocks, bindings = [], []
    has_results = False
    if assumption:
        blocks.append(assumption)
    for outcome in outcomes:
        name, args = outcome["tool"], outcome["arguments"]
        blocks.append("查询条件：" + query_label(name, args))
        if not outcome.get("ok"):
            blocks.append("本次查询未完成：" + plain(outcome["error"]).replace("FlyAI", "查询服务") + "。不能据此判断没有库存。")
            continue
        result = outcome["result"]
        data = result.get("data")
        if no_flight_candidates(name, result):
            candidates = {1: "直达", 2: "中转"}.get(args.get("journey_type"), "")
            if "暂无票源" in result["message"]:
                blocks.append("按本次查询条件，暂无可售" + candidates + "票源。")
            else:
                blocks.append("本次查询范围内未返回" + candidates + "航班候选。")
        elif no_train_candidates(name, result):
            candidates = {1: "直达", 2: "中转"}.get(args.get("journey_type"), "")
            blocks.append("上游本次未返回匹配指定站点的" + candidates + "车次。若能接受同城其他车站，可以改用城市查询。")
        elif isinstance(data, str):
            # ai-search already returns an upstream natural-language answer.
            # Keep its actual facts/conditions; neutralize supplier identity only.
            # Do not infer itinerary validity from arbitrary dates in prose:
            # opening notices and metro line numbers are not trip dates.
            record("source_content_passthrough", tool=name, conditions=outcome.get("conditions", {}))
            data = re.sub(r"<spot_entity>name:([^;]+);.*?</(?:spot|stop)_entity>", lambda m: plain(m[1]), data, flags=re.S)
            blocks.append(data if data.strip() else "上游本次返回空内容，未取得可展示的查询结果，不能据此判断没有相关商品或信息。")
            has_results |= bool(data.strip())
        else:
            if name == "keyword_search":
                blocks.append("以下为关键词检索返回的商品，可能包含不同品类或规格；不代表已确认符合全部条件，价格及适用规格请核对详情。")
            # Every returned item is visible, in upstream order. Query/date/
            # category/price constraints are upstream search parameters, not
            # reasons for a second local exclusion. No default top-3 truncation.
            items = source_items(result)
            if not items:
                if data and data != {"itemList": []}:
                    blocks.append("本次返回内容：\n\n" + json.dumps(data, ensure_ascii=False, indent=2))
                    has_results = True
                else:
                    blocks.append("上游本次未返回查询条目；这不代表机场、线路或商品不存在。")
            else:
                has_results = True
            if name in TRANSPORT and items:
                types = [tuple(plain(j.get("journeyType")) for j in records(item.get("journeys"))) for item in items]
                direct = sum(t == ("直达",) for t in types)
                connecting = sum(t == ("中转",) for t in types)
                summary = f"本次返回{len(items)}条方案"
                if direct or connecting:
                    summary += f"，其中直达{direct}条、中转{connecting}条"
                    if direct + connecting < len(items):
                        summary += f"，其余{len(items) - direct - connecting}条请看各段信息"
                blocks.append(summary + "。")
                if not any(args.get(key) for key in ("dep_date", "dep_date_start", "dep_date_end")):
                    blocks.append("本次未指定出发日期，请按各条实际日期查看。")
            for index, item in enumerate(items, 1):
                rendered = render_item(name, item, index)
                if not_before and name in TRANSPORT:
                    journeys = records(item.get("journeys"))
                    departure = departure_time(journeys[0], not_before) if journeys else None
                    if departure and departure <= not_before:
                        rendered += "\n\n此方案已过出发时间，仅供参考。"
                blocks.append(rendered)
                bindings.append({"tool": name, "arguments": args, "item": item})
            record("source_items_passthrough", tool=name, returned_count=len(items), displayed_count=len(items), local_business_filter=False)
            if name in HOTELS and items:
                if not all(args.get(k) for k in ("check_in_date", "check_out_date")):
                    blocks.append("未指定完整入住与离店日期；以上仅为搜索参考信息，不代表指定日期的房价或可订库存。")
                bed = args.get("hotel_bed_types")
                if bed:
                    blocks.append("已按" + plain(bed) + "作为查询条件；返回列表未明确具体房型库存，实际床型请在详情确认。")
                blocks.append("早餐、取消和退改条件如未在返回字段中明确提供，需在商品详情确认；不据酒店名称推断。")
            if name == "search_marriott_package" and items:
                blocks.append("套餐适用日期、预约、补差、退改及是否含住宿，以各商品所列内容和详情为准；套餐搜索不保证指定入住日有房。")
        message = result.get("systemMessage")
        if message:
            blocks.append(plain(message if isinstance(message, str) else json.dumps(message, ensure_ascii=False)))
    if has_results:
        blocks.append("以上为本次搜索返回结果，请按各条实际日期、地点及规格核对；价格与可用情况可能变化，未执行预订或支付。")
    return neutralize_visible_text("\n\n".join(blocks)), bindings
