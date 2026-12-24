import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from jsonschema import Draft202012Validator
import amap_routes as m


def poi(name, y, code="150200"):
    return dict(name=name, location=f"120.8,{y}", typecode=code, adcode="330402")


class MapTests(unittest.IsolatedAsyncioTestCase):
    def test_road_summary(self):
        steps=[dict(road_name=n) for n in ["甲路","乙快速路出口","匝道","丙大道"]]
        text=m.route_text(dict(paths=[dict(distance=5000,duration=500,steps=steps)]),"driving")
        self.assertIn("甲路、丙大道",text)
        self.assertNotIn("快速路",text)

    def test_combined(self):
        import importlib.util
        spec=importlib.util.spec_from_file_location("policy",Path(__file__).parent/"plugins/flyai-voice-policy/__init__.py")
        policy=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(policy)
        args=dict(mode="nearby",nearby="公园",origin="城市广场")
        for text,combine in [("去最近的公园怎么走",True),("最近的公园在哪",False),
                             ("到最近的公园步行怎么走",False),("不打车，去最近的公园怎么去",False),
                             ("附近的公园坐公交怎么走",False)]:
            policy.read_turn(turn_id='test',user_message=text)
            call=policy.skip_search("mcp__flyai__map_query","test",args)
            self.assertEqual(call,dict(action="modify",args=dict(args,mode="driving")) if combine else None)
            policy.grounded_reply(turn_id='test')

    def test_nearest(self):
        start = poi("起点",30.7)
        rows = [poi("远站",30.8),poi("出站口",30.701,"150203"),poi("铁路货场",30.702,"150210"),
                poi("某站(建设中)",30.703),poi("客站",30.73),poi("进站口",30.704,"150202")]
        self.assertEqual(m.first_near(rows,start,"火车站",20000)["name"],"客站")
        with self.assertRaises(m.Unclear):
            m.first_near(rows,start,"火车站",600)

    def test_ambiguous(self):
        for rows, name, city in [([poi("同名楼",30.1),poi("同名楼",30.8)],"同名楼","嘉兴"),
                                 ([poi("海宁人民广场",30.8)],"人民广场","嘉兴"),
                                 ([poi("人民广场",30.8)],"人民广场","")]:
            with self.assertRaises(m.Ambiguous):
                m.pick(rows,name,city)
        self.assertEqual(m.pick([poi("上海人民广场",31.2)],"人民广场","上海")["name"],"上海人民广场")

    def test_schema(self):
        schema = Draft202012Validator(m.SCHEMA)
        for mode in m.SCHEMA["properties"]["mode"]["enum"]:
            self.assertTrue(schema.is_valid(dict(mode=mode,nearby="医院")))
        for bad in [{},dict(nearby="医院",destination="医院"),dict(destination="公园",key="bad"),dict(url="bad")]:
            self.assertFalse(schema.is_valid(dict(mode="walking",**bad)))

    def test_transit(self):
        line = dict(name="1路",departure_stop=dict(name="甲"),arrival_stop=dict(name="乙"))
        parts = [dict(walking=dict(distance=300),bus=dict(buslines=[line])),dict(walking=dict(distance=90))]
        text=m.route_text(dict(transits=[dict(distance=5540,cost=dict(duration=901),segments=parts)]),"transit")
        for word in ["共步行约390米","步行约300米","在甲乘1路","到乙下车","16分钟"]:
            self.assertIn(word,text)
        with self.assertRaises(m.Unclear):
            m.transit_steps(dict(segments=[dict(walking=dict(distance=300))]))

    async def test_http_failure_closed(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"amap.env"
            secret="f"*32
            path.write_text("AMAP_WEBSERVICE_KEY="+secret)
            path.chmod(0o600)
            with patch.dict("os.environ",XIAODE_AMAP_CONFIG=str(path)):
                async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(429,json={"status":"0"}))) as c:
                    with self.assertNoLogs("httpx",level=logging.INFO):
                        result=await m.query(c,dict(mode="driving",nearby="火车站"))
                    self.assertTrue(result["unavailable"])
                    self.assertNotIn(secret,str(result))
                    path.chmod(0o644)
                    with self.assertRaises(OSError):
                        m.Maps(c)

    async def test_transfer_parameters(self):
        a=m.Maps.__new__(m.Maps)
        a.get=AsyncMock(side_effect=[{"pois":[poi("嘉兴南站",30.69)]},
                    {"route":{"paths":[{"cost":{"duration":"970"},"distance":"8524"}]}}])
        response=await a.search(dict(mode="driving",nearby="火车站"))
        self.assertIn("直线",response)
        self.assertIn("驾车路线约8.5公里",response)
        self.assertEqual(a.get.await_args.kwargs["destination"],"120.8,30.69")
        self.assertEqual(a.get.await_args.kwargs["origin"],"120.81,30.72")

    async def test_city_not_device(self):
        a=m.Maps.__new__(m.Maps)
        with self.assertRaises(m.Unclear):
            await a.search(dict(mode="distance",city="杭州",nearby="火车站"))
