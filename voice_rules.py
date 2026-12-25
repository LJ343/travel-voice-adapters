"""Select speech from this turn's evidence. No cross-session state or network access."""
import re
import json
from pathlib import Path
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from app.contracts import dates_in, number
from app.results import plain, records, render_item, scheduled_time, station

TZ = ZoneInfo("Asia/Shanghai")
COUNT = re.compile(r"(?:只(?:说|要|给|查|报|列|看|推荐|选)|最多|推荐|列出|给我|找|查|最早|最晚|最快|最便宜)(?:出|我|的|这|那|一下)*([一二两三四五六七八九十\d]{1,3})([个家趟班条处项种])")
ALL = re.compile("全部|所有|完整列表|都列|全列|每一班|所有班次")
CODE = re.compile(r"(?<![A-Z0-9])(?:[A-Z][A-Z0-9]|[0-9][A-Z])\s?\d{3,4}[A-Z]?(?![A-Z0-9])",re.I)
AIRPORTS = {"上海虹桥":"SHA","上海浦东":"PVG","北京首都":"PEK","北京大兴":"PKX",
            "嘉兴南湖":"JNH","西安咸阳":"XIY","广州白云":"CAN","深圳宝安":"SZX",
            "成都天府":"TFU","成都双流":"CTU","杭州萧山":"HGH","重庆江北":"CKG"}
FULL = re.compile("往返|去返|返程|联程|多程|中转|换乘")
TIME_ONLY = re.compile(r"只(?:说|要|报|列|给)(?:出|我)?(?:(?:这|那|最早|最晚)?(?:的)?[一二三四五六七八九十两\d]+[趟班]的?)?(?:车次|航班号)(?:和|与|、|及)(?:发车|出发|起飞)?(?:时间|时刻|几点)(?!和|及|、|与)")
MEAL = re.compile("小吃|口味|美食|好吃的|餐馆|餐厅|饭店|门店|粽子店")
STORE = re.compile("地址|门店|店铺|哪家店|餐馆|餐厅|饭店|门牌号|哪里吃|在哪吃")
STAT = re.compile(r"CPI|PPI|居民消费价格|工业生产者出厂价格",re.I)
MONTH = re.compile(r"(?:(\d{4})年)?(1[012]|0?[1-9]|十二|十一|十|[一二三四五六七八九])月份?(?!\s*\d{1,2}[日号])")
EN_MONTH = "january february march april may june july august september october november december".split()


def limit(text):
    if ALL.search(text):
        return 0
    match = COUNT.search(text) or re.search(
        r"([一二两三四五六七八九十0-9]{1,3})(?:家|趟|班|个|处|条)(?:的)?(?:酒店|住宿|民宿|航班|直飞|飞机|车次|列车|高铁|动车|火车|景点|新闻|方案)", text)
    return min(number(match[1]) or 0, 20) if match else 0


def period_ok(query, evidence):
    """Publication day and reporting month are separate constraints."""
    if not STAT.search(query):
        return True
    requested = []
    for m in MONTH.finditer(query):
        if re.match(r"(?:的)?(?:数据)?(?:不算|除外|不要)",query[m.end():]) or re.search("排除|不含|不要",query[max(0,m.start()-2):m.start()]):
            continue
        requested.append((m[1],number(m[2])))
    if len(set(requested))!=1:
        return True
    year, month = requested[0]
    if not month:
        return True
    metric = r"(?:CPI|居民消费价格|consumer price index)" if re.search("CPI|居民消费价格",query,re.I) else r"(?:PPI|工业生产者出厂价格|producer price index)"
    for m in MONTH.finditer(evidence):
        if number(m[2]) == month and (not year or not m[1] or year==m[1]):
            if re.match(r"(?:全国|我国|中国|的|份|\s|，){0,6}"+metric,evidence[m.end():],re.I) or re.search(metric+r"(?:在|为|\s|（){0,4}$",evidence[:m.start()],re.I):
                return True
    return bool(re.search(metric+r"(?:\s*\([a-z]+\))?\s+(?:in|for)\s+"+EN_MONTH[month-1]+r"\b", evidence,re.I))


def news_rows(query, sources):
    chosen = []
    for s in sources:
        content = s['title']+" "+s['summary']
        if not period_ok(query,content):
            continue
        if chosen and re.search(r"LPR|贷款市场报价利率",content,re.I) and re.search(r"LPR|贷款市场报价利率",chosen[0]['title'],re.I):
            rates=lambda v:[Decimal(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%",v)]
            if rates(s['summary']) and rates(s['summary'])==rates(chosen[0]['summary']):
                continue
        chosen.append(s)
    return chosen


def news_speech(text, sources):
    rows = news_rows(text, sources)
    if not rows:
        return "没查到。" if "没查到" in text or "没有查到" in text else "没查到符合要求的报道。"
    rows=rows[:limit(text) or 2]
    if re.search(r"只(?:报|说|给|要).{0,5}(?:媒体|来源).{0,6}(?:日期|时间)",text):
        return "。".join(f"{x['source']}，{x['date']}" for x in rows)+"。"
    result=[]
    for x in rows:
        if re.search("原发媒体",text) and x['source'].lower().endswith((".com",".cn")):
            return "没查到可核实的原发媒体。"
        summary=x['summary'].strip().rstrip("。")
        if re.search("每条一句|一句话",text):
            summary=re.split("[。！？]",summary)[0]
        source=x["source"]
        prefix="" if re.search("只(?:说|报|要|给).*(?:数据|数字|数值)",text) else f"{x['date']}，{source}报道，"
        result.append(prefix+summary+"。")
    return "\n".join(result)


def named_airports(text):
    normalized=text.replace("国际机场","机场")
    pairs=[]
    for name,code in AIRPORTS.items():
        m=re.search(f"{name[2:]}机场|{name}(?!站)|(?<![A-Za-z]){code}(?![A-Za-z])",normalized,re.I)
        if m:
            pairs.append((m.start(),code))
    return [v for _,v in sorted(pairs)]


# Prefecture names from modood/Administrative-divisions-of-China (dist/pc.json).
# Never use a province as a fallback for a specific airport or a city.
def _province_index():
    data = json.loads(Path(__file__).with_name("province_cities.json").read_text(encoding="utf-8"))
    index = {}
    for full, cities in data.items():
        short = re.sub(r"(省|(?:壮族|回族|维吾尔)?自治区)$", "", full)
        index[full] = frozenset(cities)
        # A bare name shared with a city is ambiguous. Keep the city constraint.
        if short not in cities:
            index[short] = index[full]
    return index


PROVINCES = _province_index()


def matches_place(value,seg,side,flight):
    if not value:
        return True
    if flight and side == 'arr' and value in PROVINCES:
        city = plain(seg.get('arrCityName')).removesuffix('市').removesuffix('地区')
        return city in PROVINCES[value]
    code=plain(seg.get(side+'StationCode')).upper()
    if flight:
        specified=named_airports(value)
        if specified and code:
            return code in specified
        if re.fullmatch('[A-Za-z]{3}',value) and code:
            return value.upper()==code
    norm=lambda v:re.sub(r"国际|机场|站$|市$|\s","",plain(v))
    city=norm(seg.get(side+'CityName'))
    name=norm(seg.get(side+'StationName'))
    if not name and not city:
        return True
    target=norm(value)
    if value.endswith("站"):
        return target==name
    if flight and value.endswith("机场"):
        return target in {name,city+name,city} or bool(name and target.endswith(name))
    return (target in {city,name,city+name,code} or (not city and name.startswith(target))
            or (not flight and target==plain(seg.get(side+'StationShortName')))
            or (flight and target in {plain(seg.get(side+'StationShortName')),city+plain(seg.get(side+'StationShortName'))})
            or (flight and not re.search('[一-龥]',target)))


def rows_for(tool, items, args, text, now):
    flight=tool=="search_flight"
    numbers=[s.replace(" ","").upper() for s in CODE.findall(text)] if flight else re.findall(r"(?<![A-Z0-9])[GDKZTCVS]\d{1,5}(?!\d)",text.upper())
    requested={s.strip().upper() for s in str(args.get('transport_no') or '').split(',') if s.strip()}
    airports=named_airports(text) if flight else []
    days={d.isoformat() for _,d in dates_in(text,now.date())}
    g_only=not flight and ("高铁" in text and "动车" not in text or args.get('high_speed_only'))
    for item in items:
        journeys=records(item.get('journeys'))
        if len(journeys)!=1:
            continue
        segs=records(journeys[0].get('segments'))
        if not segs:
            continue
        first,last=segs[0],segs[-1]
        if (args.get('journey_type')==1 or re.search("直达|直飞|不转机|不要中转",text)) and len(segs)!=1:
            continue
        if flight and "直飞" in text and first.get("stopInfos"):
            continue
        if args.get('journey_type')==2 and len(segs)<2:
            continue
        if not matches_place(args.get('origin'),first,'dep',flight) or not matches_place(args.get('destination'),last,'arr',flight):
            continue
        pair=[first.get('depStationCode'),last.get('arrStationCode')]
        if airports and all(pair) and (len(airports)==2 and pair!=airports or len(airports)==1 and airports[0] not in pair):
            continue
        codes=[plain(s.get('marketingTransportNo')).upper() for s in segs]
        if not all(codes) or (g_only and not all(x.startswith('G') for x in codes)):
            continue
        if (numbers and not set(numbers).intersection(codes)) or (requested and not requested.intersection(codes)):
            continue
        dep=scheduled_time(first.get('depDateTime'),TZ)
        arr=scheduled_time(last.get('arrDateTime'),TZ)
        if not dep or not arr:
            continue
        day = dep.date().isoformat()
        if args.get("dep_date_start") or args.get("dep_date_end"):
            if day < (args.get("dep_date_start") or day) or day > (args.get("dep_date_end") or day):
                continue
        elif (args.get("dep_date") and day != args["dep_date"]) or (len(days)==1 and day not in days):
            continue
        if (re.search("现在出发|现在就走|接下来|还没起飞|还能赶上",text) and dep<=now):
            continue
        if not all(args.get(k+'_hour_start',0)<=t.hour<=args.get(k+'_hour_end',23) for k,t in [('dep',dep),('arr',arr)]):
            continue
        if not re.search("到达|落地|抵达|到站",text):
            if ("上午" in text and dep.hour>=12) or ("下午" in text and not 12<=dep.hour<18) or ("晚上" in text and dep.hour<18):
                continue
        seat=args.get('seat_class_name')
        if seat and not all(s.get('seatClassName') in re.split('[,，、]',seat) for s in segs):
            continue
        try:
            cost=Decimal(str(item.get('ticketPrice') if flight else item.get('price')))
            if not cost.is_finite() or cost<=0: cost=None
        except InvalidOperation:
            cost=None
        if args.get("max_price") and (cost is None or cost>Decimal(str(args['max_price']))):
            continue
        yield dep,arr,cost,item,segs


def route_highlights(rows, flight):
    """Label extrema before voice truncation. Only compare like-for-like dated trips."""
    if len({r[0].date() for r in rows}) != 1:
        return None
    by = [(min(rows, key=lambda r:r[1]-r[0]), "在途最短"),
          (min(rows, key=lambda r:r[1]), "最早到达")]
    priced = [r for r in rows if r[2] is not None]
    if priced:
        by.append((min(priced, key=lambda r:r[2]), "有报价中最低价"))
    grouped = {}
    for row,label in by:
        grouped.setdefault(id(row),(row,[]))[1].append(label)
    # A mixed overview must keep a nonstop option even if a connection arrives first.
    direct = [r for r in rows if len(r[4]) == 1 and not r[4][0].get("stopInfos")]
    if direct and not any(id(r) in grouped for r in direct):
        row = min(direct, key=lambda r: (r[1], r[0]))
        grouped[id(row)] = (row, ["直达中最早到达"])
    lines = []
    for (dep,arr,cost,item,segs),labels in grouped.values():
        minutes = round((arr-dep).total_seconds()/60)
        path = "，".join(
            f"{plain(seg.get('marketingTransportNo'))} {plain(seg.get('marketingTransportName'))} "
            f"{station(seg,'dep',flight,True)} {seg['depDateTime'][11:16]} → "
            f"{station(seg,'arr',flight,True)} {seg['arrDateTime'][5:16]}"
            for seg in segs)
        price = f"，参考价{cost:g}元" if cost is not None else ""
        lines.append(f"{'、'.join(labels)}：{dep.month}月{dep.day}日 {path}，全程{minutes}分钟{price}。")
    return f"本次{len(rows)}条候选中的代表行程，分别按标签说明：" + "\n".join(lines)


def flight_evidence(rows):
    """Compact comparison facts from eligible itineraries, before speech truncation."""
    if not rows:
        return {}
    priced = [r for r in rows if r[2] is not None]
    fastest = min(rows, key=lambda r: r[1] - r[0])
    lowest = min(priced, key=lambda r: r[2]) if priced else None
    # Preserve the first suggestions, both extrema and destination diversity.
    selected = {}
    def include(row):
        if row is not None and len(selected) < 10:
            selected.setdefault(id(row), row)
    for row in rows[:3]:
        include(row)
    include(lowest)
    include(fastest)
    cities = {}
    for row in rows:
        cities.setdefault(plain(row[4][-1].get("arrCityName")), row)
    for row in (*cities.values(), *rows):
        include(row)
    facts = []
    for row in selected.values():
        dep, arr, price, _, segments = row
        path = " / ".join(
            f"{plain(s.get('marketingTransportNo'))} {plain(s.get('marketingTransportName'))} "
            f"{plain(s.get('depStationCode'))} {plain(s.get('depDateTime'))[:16]} → "
            f"{plain(s.get('arrStationCode'))} {plain(s.get('arrDateTime'))[:16]}"
            for s in segments)
        tags = []
        if row is lowest:
            tags.append("本次有报价中最低")
        if row is fastest:
            tags.append("本次在途最短")
        fare = f"{price:g}元" if price is not None else "未报价"
        city = plain(segments[-1].get("arrCityName"))
        facts.append(f"{city} {path}，{round((arr-dep).total_seconds()/60)}分钟，参考价{fare} " + " ".join(tags))
    return {"候选数":len(rows), "直达数":sum(len(r[4]) == 1 for r in rows),
            "到达城市":[c for c in cities if c][:30], "核对用行程":facts,
            "证据范围":"行程组合仅表示可供查询的分段方案。航司为销售方。未确认联程出票、实际承运、行李直挂或中转手续。"}


def transport_reply(tool, text, args, items, now):
    if any(k.startswith('back_date') for k in args) or re.search('往返|去返',text):
        return None
    flight=tool=='search_flight'
    n=1 if re.search("各说一句|各报一条|各一个",text) else limit(text)
    cheapest=bool(re.search("最便宜|最低价|价格最低|最划算|票价最低",text))
    earliest=bool(re.search("最早|首班|头班",text))
    arrival=bool(re.search("最早(?:能|的)?(?:到达|到站|到|抵达|落地)|到达最早|最先到",text))
    late=bool(re.search("最晚|末班|最后一班",text))
    fastest=bool(re.search("用时最短|耗时最短|最快|在途最短",text))
    numbered=bool(args.get("transport_no") or (flight and CODE.search(text)))
    if not args.get('destination') and not numbered and re.search("最早|最晚|最便宜",text) and not re.search('所有|哪些|去哪|哪里|全部|所有目的地|任意|不限',text):
        return "您想去哪个城市？"
    rows=list(rows_for(tool,items,args,text,now))
    if cheapest:
        rows=[r for r in rows if r[2] is not None]
        rows.sort(key=lambda r:r[2])
    elif arrival:
        rows.sort(key=lambda r:r[1])
    elif late or earliest:
        rows.sort(key=lambda r:r[0],reverse=late)
    elif fastest:
        rows.sort(key=lambda r: int(r[3].get("totalDuration")) if str(r[3].get("totalDuration")).isdigit() else (r[1]-r[0]).total_seconds()/60)
    if not rows:
        return "本次返回中没查到符合这些条件的"+("航班。" if flight else "车次。")
    if ALL.search(text) or args.get("dep_date_start") or re.search("详细|详情|退改|行李额|餐食|共享|承运|经停|中转|换乘",text):
        if not n and len(rows)==len(items) and not (earliest or arrival or fastest or late or cheapest):
            return None
        return "\n\n".join(render_item(tool,r[3],i+1) for i,r in enumerate(rows[:n or len(rows)]))
    if (flight and not n and not (earliest or arrival or late or fastest or numbered or cheapest)
            and len(rows)>3 and any(len(r[4])>1 for r in rows)
            and len({plain(r[4][-1].get("arrCityName")) for r in rows}) == 1
            and not re.search("余票|几张|剩余|航站楼|舱位|座位|行李|退改|只说|只报|只要|经停|直达|直飞",text)):
        highlights = route_highlights(rows, flight)
        if highlights:
            return highlights
    if not n:
        n=1 if earliest or late or fastest or numbered or cheapest else 3
    output=[]
    for dep,arr,cost,item,segments in rows[:n]:
        if (len(segments) > 1 and TIME_ONLY.search(text)
                and not re.search("到达|到站|落地|抵达|价格|票价|多少钱|余票|时长|多久|用时|航站楼",text)):
            legs = []
            for seg in segments:
                start = scheduled_time(seg.get("depDateTime"), TZ)
                if not start or start.date() != dep.date():
                    break
                legs.append(f"{plain(seg['marketingTransportNo'])}，{start:%H:%M}{'起飞' if flight else '发车'}")
            if len(legs) == len(segments):
                output.append("，转".join(legs)+"。")
                continue
        if len(segments)!=1:
            output.append(render_item(tool,item,len(output)+1))
            continue
        seg=segments[0]
        no=plain(seg['marketingTransportNo'])
        action="起飞" if flight else "发车"
        if TIME_ONLY.search(text) and not re.search("到达|到站|落地|抵达|价格|票价|多少钱|余票|时长|多久|用时|航站楼",text):
            output.append(f"{no}，{dep:%H:%M}{action}。")
            continue
        arrival_day=arr.strftime("%m月%d日") if arr.date()!=dep.date() else ""
        start=station(seg,'dep',flight,True)
        end=station(seg,'arr',flight,True)
        line=f"{no}，{dep.month}月{dep.day}日{dep:%H:%M}从{start}{action}，{arrival_day}{arr:%H:%M}到{end}"
        if not flight and re.search("只|一趟",text) and re.search("到达时间|到站时间",text):
            line=f"{no}，{dep:%H:%M}发车，{arrival_day}{arr:%H:%M}到达"
        minutes=plain(item.get('totalDuration') or seg.get('duration'))
        if minutes and (fastest or re.search("时长|耗时|多久|时间多长|用时|多长时间",text)):
            line+=f"，用时{minutes}分钟"
        if cheapest or re.search("票价|价格|多少钱|费用|预算|便宜|低价|价钱|舱位|经济舱|商务舱|一等座|二等座",text):
            line+="，"+plain(seg.get('seatClassName'))+(f"参考价{cost:g}元" if cost else "未返回价格")
        if re.search("余票|还有票|剩余|剩几|几张|有票|库存",text):
            q=seg.get('quantity')
            line+=f"，平台显示数量{q}" if q is not None else "，本次未返回余票数量"
        if seg.get('stopInfos'):
            line+="，有经停"
        if flight and re.search("晚点|延误|实时|动态|取消了|起飞了|降落了|落地了|准点|实际起飞",text):
            line+="。这是计划时刻，本次票务查询无法确认实时运行状态"
        output.append(line+"。")
    prefix="本次查到，" if (cheapest or fastest or arrival or len(rows)>n) and not re.search("只说|只报|只给",text) else ""
    return prefix+"\n".join(output)


HOTELS = {"search_hotel", "search_marriott_hotel"}


def place_candidates(tool, text, args, items):
    """Keep provider order. An explicit list request retains every matching item."""
    n = limit(text)
    if tool in HOTELS:
        if "酒店" in text and not re.search("民宿|旅舍|青旅|公寓|客栈", text):
            items = [x for x in items if not re.search("旅舍|青年旅|青旅|客栈|公寓|民宿", str(x.get("name") or ""))]
        poi = args.get("poi_name")
        if poi and args.get("sort") not in ("price_asc","price_desc") and not ALL.search(text):
            # Prefer candidates explicitly identifying this landmark; never change price order.
            items = sorted(items, key=lambda x: poi not in (str(x.get("interestsPoi") or "") + str(x.get("name") or "")))
        if not n and not ALL.search(text):
            n = 3
    elif tool == "search_poi" and n and re.search("推荐|值得|理由|介绍",text):
        key = re.sub(r"景区|旅游区|风景区","",args.get("keyword",""))
        related = [x for x in items if x.get("description") and x.get("name") and x["name"]!=key
                   and (not key or key in x["description"]+x["name"])]
        items = related or items
    return items[:n] if n else items


def place_reply(tool,text,args,items):
    n=limit(text)
    if not n or ALL.search(text):
        return None
    hotel=tool in HOTELS
    if hotel and re.search("参考价|价格|多少钱|房价|价钱|名字|名称|酒店名|店名",text) and not re.search("星级|地址|位置|房型|距离|设施|电话|床型|评分|退改",text):
        items=place_candidates(tool,text,args,items)
        if not items:
            return "本次没有核实到符合条件的酒店。"
        parts=[]
        for i in items[:n]:
            name=plain(i.get("name"))
            price=plain(i.get('price')).lstrip('¥￥')
            if re.search("参考价|价格|多少钱|房价|价钱",text):
                name+=f"，参考价{price}元" if re.fullmatch(r"\d+(?:\.\d+)?",price) else "，未返回价格"
            parts.append(name)
        return "。".join(parts)+"。"
    if tool=="search_poi" and re.search("推荐|值得|理由|介绍",text):
        key=re.sub(r"景区|旅游区|风景区","",args.get("keyword",""))
        places=[x for x in items if x.get('description') and x.get("name") and x["name"]!=key
                and (not key or key in x['description']+x["name"])]
        if not places:return None
        parts=[]
        for x in places[:n]:
            name=plain(x["name"])
            sentence=next((t for t in re.split("[。！？\n]",plain(x['description'])) if 10<=len(t)<=76 and re.search("景|岛|湖|馆|历史|建|纪念|山|文化",t)), "")
            if sentence.startswith(name):
                sentence=sentence[len(name):].lstrip("，")
            parts.append(name+("，"+sentence if sentence and "只说名字" not in text else ""))
        return "。".join(parts)+"。"
    return None


def calculate(expression):
    import ast
    import operator
    allowed={ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,ast.Div:operator.truediv}
    expr=expression.strip().replace("×","*").replace("÷","/").replace("−","-")
    if len(expr)>128 or not re.fullmatch(r"[\d .()+*/-]+",expr):
        return "请提供有效的四则运算算式。"
    def visit(node):
        if isinstance(node,ast.Constant) and type(node.value) in (float,int):
            return Decimal(ast.get_source_segment(expr,node))
        if isinstance(node,ast.UnaryOp) and type(node.op) in (ast.UAdd,ast.USub):
            return visit(node.operand) if isinstance(node.op,ast.UAdd) else -visit(node.operand)
        if isinstance(node,ast.BinOp) and type(node.op) in allowed:
            return allowed[type(node.op)](visit(node.left),visit(node.right))
        raise ValueError()
    try:
        value=visit(ast.parse(expr,mode="eval").body)
        if not value.is_finite() or abs(value.adjusted())>120:
            raise ValueError()
        return f"{value.normalize():f}"
    except (ValueError,SyntaxError,ArithmeticError,RecursionError):
        return "算式无效或超出可计算范围。"


def jiaxing_forecast(body, now):
    """Accept only today's station page with a recent clock and explicit tomorrow temperatures."""
    stamp=re.search(r"嘉兴市气象观测站[：:]\s*(\d+)月(\d+)日(\d+)时(\d+)分",body)
    if not stamp or now.hour<7:
        return None
    month,day,hour,minute=map(int,stamp.groups())
    if (month,day)!=(now.month,now.day) or not 0<=(now.hour-hour)*60+now.minute-minute<=120:
        return None
    forecast=body.partition("今明天气")[2].partition("整点天气实况")[0]
    high=re.search(r"明天白天最高(?:温度|气温)(-?\d+(?:[～至]-?\d+)?)℃",forecast)
    low=re.search(r"明天(?:早晨)?最低(?:温度|气温)(-?\d+(?:[～至]-?\d+)?)℃",forecast)
    summary=re.search(r"(?:今天[^。；\n]{0,20}到)?明天((?:白天)?(?:多云|阴|晴|小雨|阵雨|中雨|大雨)[^。；\n]{0,48})[。；]",forecast)
    if not (high and low and summary):
        return None
    conditions=summary[1]
    if re.search("后天|后半夜|夜里|白天|晚上|转雨|雪|雷|冰雹",conditions):
        return None
    if not re.fullmatch("[晴到多云阴有无局部小中大雨阵转间早晨雾霾，]+",conditions):
        return None
    if re.search("明天(?:夜里|晚上|夜间)|明晚",forecast):
        return None
    rain="，预计无雨" if "雨" not in conditions else ""
    return f"{conditions}{rain}，最高气温{high[1]}℃，市区最低气温{low[1]}℃。"
