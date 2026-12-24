from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import asyncio
import json
import unittest
from unittest.mock import AsyncMock
import travel_mcp as m
import voice_gateway as v
import voice_rules as r

NOW=datetime(2026,12,21,15,tzinfo=r.TZ)
Q={"origin":"上海虹桥机场","destination":"西安咸阳机场","dep_date":"2026-12-22","journey_type":1}
def item(no="MU1001",dep="07:10",arr="09:20",price=500,**extra):
    seg=dict(depStationCode="SHA",arrStationCode="XIY",depStationName="虹桥国际机场",arrStationName="咸阳机场",
             depCityName="上海",arrCityName="西安",depDateTime="2026-12-22 "+dep,arrDateTime="2026-12-22 "+arr,
             marketingTransportNo=no,seatClassName="经济舱",quantity="9",depTerm="T2",arrTerm="T5")
    seg.update(extra)
    return {"journeys":[{"segments":[seg]}],"ticketPrice":str(price)}

class Tests(unittest.TestCase):
    def flight(self,text,items=None,**kwargs):
        if items is None:
            items=[item("MU1002","08:10","09:15",400),item(),item("MU1003","06:00",depStationCode="PVG")]
        return r.transport_reply("search_flight",text,{**Q,**kwargs},items,NOW)
    def test_order(self):
        for key,no in [("最早起飞","MU1001"),("最早到达","MU1002"),("最晚出发","MU1002"),("价格最低","MU1002"),("耗时最短","MU1002")]:
            with self.subTest(key=key):
                answer=self.flight(key+"的一班直飞航班")
                self.assertIn(no,answer)
                self.assertNotIn("MU1003",answer)
    def test_validators(self):
        for fields in [dict(transport_no="CA1356"),dict(dep_date="2026-12-23"),dict(dep_hour_start=14),dict(max_price=350),dict(seat_class_name="商务舱"),dict(destination="北京首都机场")]:
            self.assertIn("没查到",self.flight("直飞航班",**fields))
        self.assertIn("没查到",self.flight("浦东机场直飞西安", [item()]))
        self.assertIn("没查到",self.flight("直飞", [item(stopInfos=[{"city":"杭州"}])]))
        self.assertIn("没查到",self.flight("指定9C8675", [item()]))
        self.assertIn("没查到",self.flight("直飞",[{"journeys":[{"segments":[{},{}]}]}]))
    def test_fields(self):
        self.assertEqual(self.flight("最早一班，只报航班号和起飞时间"),"MU1001，07:10起飞。")
        line=self.flight("MU1001晚点吗？价格、余票和航站楼", [item(arrDateTime="2026-12-23 00:10")])
        for text in ["12月23日","T2","T5","500元","数量9","无法确认实时"]:
            self.assertIn(text,line)
        self.assertIn("哪个城市",self.flight("最早的航班",destination=""))
    def test_calc(self):
        self.assertEqual(r.calculate("(268-28)/4"),"60")
        self.assertEqual(r.calculate("0.1+0.2"),"0.3")
        for t in ["1/0","9**9999","open('x')","1//4"]:
            self.assertTrue("算式" in r.calculate(t))
    def test_period(self):
        q="查2026年12月9日这天国家统计局有没有发布2026年12月全国CPI新闻，11月数据不算。没有就只回答没查到。"
        self.assertFalse(r.period_ok(q,"2026年12月9日发布11月份全国居民消费价格"))
        self.assertFalse(r.period_ok(q,"December 9 2026 CPI for November"))
        self.assertTrue(r.period_ok(q,"2026年12月份全国居民消费价格"))
        self.assertTrue(r.period_ok("查12月9日CPI新闻","11月份居民消费价格"))
        self.assertTrue(r.period_ok("11月CPI","CPI for November"))
        self.assertFalse(r.period_ok("2026年11月CPI","2025年11月CPI"))
    def test_hotel(self):
        items=[{"name":"甲","price":"¥60"},{"name":"乙","interestsPoi":"近西湖","price":"¥85"}]
        for q in ["只报一家，只说名字和参考价格","只推荐一家，只报酒店名和参考价"]:
            self.assertEqual(r.place_reply("search_hotel",q,{"poi_name":"西湖"},items),"乙，参考价85元。")
    def test_retry(self):
        async def case():
            call=AsyncMock(side_effect=[m.ToolFailure("FlyAI调用失败"),{"data":{"itemList":[]}}])
            await m.search_transport(SimpleNamespace(call=call),"search_flight",Q,NOW)
            self.assertEqual(call.await_count,2)
            self.assertEqual(call.await_args_list[0],call.await_args_list[1])
        asyncio.run(case())
    def test_station(self):
        async def case():
            def page(no):return {"data":{"itemList":[{"info":item(no)}]}}
            call=AsyncMock(side_effect=[page("D2334"),page("G1001")])
            got=await m.search_transport(SimpleNamespace(call=call),"search_train",{"origin":"甲","destination":"乙","sort_type":6},NOW,True)
            self.assertIn('G1001',str(got))
            self.assertNotIn('D2334',str(got))
            self.assertEqual(call.await_args.args[1]["dep_hour_start"],7)
        asyncio.run(case())

if __name__=='__main__':
    unittest.main()
