"""Offline checks of tool selection, trip comparison and location handoff."""
from datetime import datetime, timedelta
import unittest
from unittest.mock import AsyncMock, patch

import amap_routes as maps
from test_flow import policy
import travel_mcp as travel
import voice_rules as rules


class Coordination(unittest.IsolatedAsyncioTestCase):
    def test_hotel_quantity(self):
        items = [{"name":f"第{i}酒店"} for i in range(8)]
        for text, count in [("帮忙找酒店",3),("推荐两家酒店",2),("看看附近的一家酒店",1),
                            ("所有酒店都列出来",8),("四家酒店",4)]:
            self.assertEqual(len(rules.place_candidates("search_hotel", text, {}, items)),count)

    def test_fast_reply(self):
        request = policy.fast_trip_policy("高铁和坐飞机哪个更快",["我想去广州"])
        self.assertFalse(request.required_tool)
        request = policy.fast_trip_policy("明天",["我想去广州","坐飞机和坐高铁哪个更快"])
        self.assertEqual(request.tool_fields["mode"],"both")
        self.assertTrue(request.tool_fields["high_speed_only"])

    def test_compare(self):
        dep = datetime(2026,1,1,8)
        def leg(no, wait, duration, kind):
            start = dep + timedelta(minutes=wait)
            item = {"journeys":[{"segments":[{"marketingTransportNo":no}]}]}
            return (start,start+timedelta(minutes=duration),item,kind)
        options = [leg("G1",0,133,"search_train"),leg("G2",0,175,"search_train"),
                   leg("MU1234",80,102,"search_flight")]
        out = travel.compare_modes(options,lambda c:c[1]-c[0],False)
        self.assertIn("31分钟",out["comparison"])
        self.assertEqual([x["minutes"] for x in out["best_by_mode"]],[133,102])
        out = travel.compare_modes(options,lambda c:c[1],True)
        self.assertIn("高铁早到49分钟",out["comparison"])
        self.assertNotIn("comparison",travel.compare_modes(options[:1],lambda c:c[1],True))

    def test_map_can_follow_product(self):
        text = "公园附近住一晚，找家酒店，走过去多少时间"
        policy.read_turn(turn_id="a",user_message=text)
        try:
            policy.skip_search("mcp__flyai__search_hotel","a",{})
            policy.record_search("mcp__flyai__search_hotel","a",{"answer":"酒店","places":[{"name":"旅店"}]})
            req = {"tools":["map_query"]}
            policy.prepare_voice_request("a",text,req)
            self.assertIn("tools",req)
            self.assertIsNone(policy.skip_search("mcp__flyai__map_query","a",{"mode":"walking"}))
        finally:
            policy.grounded_reply(turn_id="a")

    def test_ambiguity_does_not_erase_previous_answer(self):
        policy.read_turn(turn_id="x",user_message="推荐一个景点，打车多久")
        policy.record_search("mcp__flyai__search_poi","x",{"answer":"公园"})
        policy.record_search("mcp__flyai__map_query","x",{"answer":"地点同名","clarify_location":True})
        self.assertIsNone(policy.grounded_reply(turn_id="x"))

    def test_station_classes(self):
        rows = [dict(name="中心火车站(地铁站)",typecode="150500",location="120,30"),
                dict(name="中心站",typecode="150200",location="120,30")]
        self.assertEqual(maps.pick(rows,"中心火车站","")["typecode"],"150200")
        with self.assertRaises(maps.Unclear):
            maps.pick(rows[:1],"中心火车站","")

    def test_identify_branch(self):
        loc = maps.product_point(dict(name="朝阳广场晴天阁酒店",latitude=30,longitude=120))
        rows = [dict(name="别家酒店(朝阳广场店)",location="120,30"),
                dict(name="晴天阁酒店(朝阳广场店)",location="120.001,30"),
                dict(name="朝阳广场晴天阁酒店",location="121,30")]
        self.assertEqual(maps.same_place(rows,loc["name"],"",loc),rows[1])
        self.assertIsNone(maps.same_place(rows[:1],loc["name"],"",loc))

    async def test_access_is_private(self):
        args = dict(dest_name="苏州",access_mode="walking",access_origin="博物馆",voice_request="找一家酒店报房价")
        raw = {"data":{"itemList":[dict(name="北门酒店",price="¥80",latitude=30,longitude=120)]}}
        with patch.object(travel,"FlyAI") as api, patch.object(travel,"replace",return_value=None), \
             patch.object(maps,"query",new=AsyncMock(return_value=dict(answer="预计5分钟",api_calls=[],elapsed_ms=1))):
            from types import SimpleNamespace
            api.return_value.call = AsyncMock(return_value=raw)
            result = await travel.query_travel(SimpleNamespace(tool_timeout=10),"search_hotel",args,datetime.now(),client=object())
            self.assertEqual(api.return_value.call.await_args.args[1],{"dest_name":"苏州"})
            self.assertIn("5分钟",result["answer"])
            self.assertNotIn("latitude",str(result))

    async def test_parallel_points(self):
        import asyncio
        endpoints = []
        both_started = asyncio.Event()
        async def resolve(name, city):
            endpoints.append(name)
            if len(endpoints) == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), .5)
            return {"name":name,"location":"120,30" if name=="甲" else "120,30.01"}
        adapter = object.__new__(maps.Maps)
        adapter.resolve = resolve
        result = await adapter.search(dict(mode="distance",origin="甲",destination="乙"))
        self.assertEqual(len(endpoints),2)
        self.assertIn("直线",result)

    def test_ranking_before_truncation(self):
        def row(h, minutes, cost, no):
            dep = datetime(2026,3,1,h)
            arr = dep + timedelta(minutes=minutes)
            leg = dict(marketingTransportNo=no,depStationName="甲机场",arrStationName="乙机场",
                       depDateTime=str(dep),arrDateTime=str(arr))
            return (dep,arr,cost,{},[leg])
        data = [row(8,390,600,"AB1001"),row(14,380,600,"AB1002"),row(14,440,579,"AB1003"),
                row(16,375,750,"AB1004")]
        text = rules.route_highlights(data,True)
        self.assertIn("在途最短：3月1日 AB1004",text)
        self.assertIn("最早到达：3月1日 AB1001",text)
        self.assertIn("最低价：3月1日 AB1003",text)

    def test_only_requested_fields(self):
        for q,expected in [("明天从甲机场到乙机场只说航班号和时间", "AA1234，08:00起飞。"),
                           ("明天查天气，航班只说航班号和时间", None)]:
            policy.read_turn(turn_id="fields",user_message=q)
            policy.record_search("mcp__flyai__search_flight","fields",
                                 {"fields":["service_number","departure_time"],"answer":"AA1234，08:00起飞。"})
            self.assertEqual(policy.grounded_reply(turn_id="fields"),expected)

    def test_invalid_proposal_can_be_corrected(self):
        text="明天从杭州去广州哪个快"
        policy.begin_turn("repair")
        try:
            policy.skip_search(policy.FAST_TRIP_TOOL,"repair",{})
            policy.record_search(policy.FAST_TRIP_TOOL,"repair",{"error":"not a parameter"})
            req = {"tools":["recommend_fast_trip"]}
            policy.prepare_voice_request("repair",text,req)
            self.assertIn("tools",req)
            self.assertIsNone(policy.skip_search(policy.FAST_TRIP_TOOL,"repair",{}))
            policy.record_search(policy.FAST_TRIP_TOOL,"repair",{"answer":"飞机","returned":1})
            policy.prepare_voice_request("repair",text,req)
            self.assertNotIn("tools",req)
        finally:
            policy.grounded_reply(turn_id="repair")
