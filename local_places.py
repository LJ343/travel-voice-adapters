"""Rank same-datum map points. Return evidence to Hermes, never a scripted itinerary."""
import json
from math import radians, sin, cos, asin, sqrt
from pathlib import Path
import re

CATALOG = json.loads(Path(__file__).with_name("places.json").read_text(encoding="utf-8"))
SCHEMA = {
    "type":"object", "properties":{
        "origin":{"type":"string","minLength":1,"maxLength":80,
                  "description":"用户实际指定的嘉兴地标或地址，缺省使用设备地址。"},
        "category":{"enum":sorted({tag for row in CATALOG["places"] for tag in row[4]} - {"设备"}),
                    "description":"用户问最近的某类地点时传类别。"},
        "destinations":{"type":"array","minItems":1,"maxItems":8,
                        "items":{"type":"string","maxLength":80,"minLength":1},
                        "description":"比较具体地点时提供全部候选名称。"}
    }, "additionalProperties":False
}


def normalize(text):
    return re.sub(r"[\s（）()]|公交站$","",text.strip())


def find_point(text, places):
    query = normalize(text)
    for prefix in ("","浙江省嘉兴市南湖区","嘉兴市南湖区","浙江省嘉兴市","嘉兴市","嘉兴","南湖区"):
        if query.startswith(prefix):
            match = [p for p in places if query[len(prefix):] in [p[0], *p[5]]]
            if len(match)==1:
                return match[0]


def distance(a,b):
    ax,ay,bx,by = map(radians,(*a[1:3],*b[1:3]))
    h = sin((ax-bx)/2)**2 + cos(ax)*cos(bx)*sin((ay-by)/2)**2
    return 12742.0 * asin(sqrt(min(1.0,h)))


def compare(args,catalog=CATALOG):
    places = catalog["places"]
    origin = find_point(args.get("origin","设备位置"),places)
    names = args.get("destinations",[])
    dests = [find_point(n,places) for n in names] if names else [
        p for p in places if args.get("category") in p[4]]
    result = {"query":args,"role":"evidence","metric":"直线距离，仅限已收录地点，不等于路程、时间或全市最近。"}
    if not origin or not dests or not all(dests):
        return dict(result,answer="起点或候选地点不全，不能判定远近。请确认地标或用地图核对。",points=[])
    pairs = sorted(((distance(origin,p),p) for p in dests),key=lambda pair:pair[0])
    points = [{"name":p[0],"straight_km":round(d,1),"map_id":p[3]} for d,p in pairs]
    return dict(result,origin=origin[0],origin_id=origin[3],points=points,
                answer="从"+origin[0]+"出发，按所比较地点的直线距离排序。"+
                "、".join(f"{p['name']}约{p['straight_km']}公里" for p in points)+"。")
