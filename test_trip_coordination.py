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

    def test_activity_is_not_a_city(self):
        self.assertIsNone(policy.short_reply("我想去游泳", []))
        self.assertIn("活动", policy.read_turn("outing", "我想去游泳")["context"])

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

    def test_mixed_flight_overview_preserves_direct_and_transfer_times(self):
        from test_voice_rules import item, NOW
        direct = item("XY1000","18:10","21:30",700)
        early = item("XY2001","08:00","09:00",900)
        early["journeys"][0]["segments"].extend(item("XY2002","10:00","11:00")["journeys"][0]["segments"])
        cheap = item("XY3001","15:00","16:00",250,marketingTransportName="示例航司")
        cheap["journeys"][0]["segments"].extend(item("XY3002","21:55","23:05")["journeys"][0]["segments"])
        text = rules.transport_reply("search_flight","有哪些航班",{},[early,direct,item(price=800,dep="18:00",arr="22:00"),cheap],NOW)
        for token in ("XY1000","XY2001","XY2002","XY3001 示例航司","XY3002","21:55","250元"):
            self.assertIn(token,text)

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

class CandidateEvidence(unittest.IsolatedAsyncioTestCase):
    def test_provinces_are_not_airport_aliases(self):
        for region, city in [("湖北", "宜昌"), ("福建省", "厦门市"), ("广西", "桂林"),
                             ("黑龙江", "大庆"), ("吉林省", "长春")]:
            seg = dict(arrCityName=city, depCityName=city)
            self.assertTrue(rules.matches_place(region, seg, "arr", True))
            self.assertFalse(rules.matches_place(region, seg, "dep", True))
            self.assertFalse(rules.matches_place(region, dict(arrCityName="杭州"), "arr", True))
        self.assertFalse(rules.matches_place("吉林", dict(arrCityName="长春"), "arr", True))
        self.assertFalse(rules.matches_place("浙江", {}, "arr", True))

    async def search(self, text, items, **args):
        from test_voice_rules import NOW
        from types import SimpleNamespace
        raw = {"status":0, "data":{"itemList":items}}
        args.update(origin="上海虹桥机场", destination="陕西", voice_request=text)
        with patch.object(travel, "search_transport", AsyncMock(return_value=raw)), \
             patch.object(travel, "replace", return_value=None):
            return await travel.query_travel(SimpleNamespace(tool_timeout=12), "search_flight", args, NOW)

    async def test_overview_does_not_force_departure_order(self):
        from test_voice_rules import item
        for question, expected in [("有哪些航班", None), ("有哪些最早出发的航班", 6),
                                   ("有哪些航班按起飞时间排序", 6)]:
            result = await self.search(question, [item()], sort_type=6)
            self.assertEqual(result["query"].get("sort_type"), expected)

    async def test_hotel_access_mode_is_explicit_or_nearby(self):
        raw = {"data":{"itemList":[dict(name="北门酒店",price="¥80",latitude=30,longitude=120)]}}
        for question, expected in [("东站附近推荐一家酒店怎么走", "walking"),
                                   ("东站附近推荐一家酒店坐公交怎么走", "transit"),
                                   ("东站附近推荐一家酒店我不方便步行", "transit")]:
            with patch.object(maps, "query", AsyncMock(return_value=dict(answer="路线",api_calls=[],elapsed_ms=1))) as call:
                await travel.product_result("search_hotel", question, {"dest_name":"甲市"}, raw, "transit", "东站", object())
                self.assertEqual(call.await_args.args[1]["mode"], expected)

    async def test_full_pool_before_speech(self):
        from test_voice_rules import item
        items = [item("XY"+str(1000+i), price=600-i) for i in range(11)]
        items += [item("ZZ1001", price=90, depStationCode="PVG"),
                  item("ZZ1002", price=80, arrCityName="南京")]
        r = await self.search("飞陕西有什么航班", items)
        self.assertEqual(r["returned"], 11)
        c = r["comparison"]
        self.assertEqual(c["直达数"], 11)
        self.assertEqual(len(c["核对用行程"]), 10)
        self.assertIn("590元 本次有报价中最低", str(c))
        self.assertIn("XY1010", str(c))
        self.assertNotIn("ZZ", str(c))
        self.assertIn("600元", str(c))
        self.assertIn("07:10", str(c))

    async def test_range_and_narrow_readout(self):
        from test_voice_rules import item
        rows = [item(), item("ZZ1001", depStationCode="PVG"),
                item("ZZ1002", depDateTime="2026-12-25 06:00", arrDateTime="2026-12-25 08:00")]
        r = await self.search("飞陕西", rows, dep_date_start="2026-12-22", dep_date_end="2026-12-23")
        self.assertIn("MU1001", str(r))
        self.assertNotIn("ZZ", str(r))
        r = await self.search("飞陕西只报航班号和起飞时间", rows[:1])
        self.assertNotIn("comparison", r)
        self.assertEqual(r["fields"], ["service_number", "departure_time"])

    def test_clear_context_is_not_business_answer(self):
        try:
            msg = policy.read_turn(turn_id="clarify", user_message="那改成别的地方呢",
                                   conversation_history=[{"role":"user","content":"帮我看看飞机航班"}])
            self.assertIn("重新查", msg["context"])
            self.assertIsNone(policy.grounded_reply(turn_id="clarify"))
        finally:
            policy.grounded_reply(turn_id="clarify")

    def test_prioritize_mixed_tools(self):
        self.assertFalse(policy.ready_for_speech(["search_flight"],"飞往苏州再查天气"))
        self.assertFalse(policy.ready_for_speech(["search_flight"],"飞到广州顺便推荐酒店"))
        self.assertTrue(policy.ready_for_speech(["search_flight"],"飞往广州"))

    def test_verified_short_flight_follow_up(self):
        for text, destination, expected in [
            ("那飞珠海呢", "珠海", True), ("那飞珠海呢", "广州", False),
            ("飞珠海怎么换乘", "珠海", False), ("飞珠海顺便查天气", "珠海", False),
            ("飞珠海延误了吗", "珠海", False),
        ]:
            with self.subTest(text=text, destination=destination):
                self.assertEqual(policy.ready_for_speech(["search_flight"], text, destination), expected)

    async def test_ai_search_preserves_time_for_late_evidence(self):
        from test_voice_rules import NOW
        settings = travel.Settings.load()
        for configured, expected in [(75, 15), (10, 10)]:
            with self.subTest(configured=configured), patch.object(travel, "FlyAI") as cli:
                settings.tool_timeout = configured
                cli.return_value.call = AsyncMock(side_effect=travel.ToolFailure("timeout"))
                with self.assertRaises(travel.ToolFailure):
                    await travel.query_travel(settings, "ai_search", {"query":"旅行方案"}, NOW)
                self.assertEqual(cli.call_args.args[0].tool_timeout, expected)
                self.assertEqual(settings.tool_timeout, configured)
                cli.return_value.call.assert_awaited_once()


class TripRecommendations(unittest.IsolatedAsyncioTestCase):
    async def query(self, flights, trains=(), **kwargs):
        from types import SimpleNamespace
        from test_voice_rules import NOW

        self.requests = {}

        async def lookup(client, name, params, now, high_speed):
            self.requests[name] = (params, high_speed)
            rows = flights if name == "search_flight" else trains
            if rows is None:
                raise travel.ToolFailure("unavailable")
            return {"status": 0, "data": {"itemList": rows}}

        args = dict(origin="上海", destination="西安", dep_date="2026-12-22", **kwargs)
        with patch.object(travel, "search_transport", lookup), patch.object(travel, "replace", return_value=None):
            return await travel.query_fast_trip(SimpleNamespace(tool_timeout=20), args, NOW)

    async def test_no_implicit_speed_winner(self):
        from test_voice_rules import item
        flights = [item("XY1001", "12:30", "14:30", 900), item("XY1002", "08:30", "10:45", 400, marketingTransportName="示例航司"),
                   item("XY1003", "09:30", "12:00", None)]
        result = await self.query(flights)
        self.assertEqual(result["returned"], 3)
        self.assertNotIn("best_by_mode", result)
        rows = result["options"]["飞机"]
        self.assertIn("最低价/最早到", rows[0])
        self.assertIn("400元 135分 XY1002 示例航司 经济舱", rows[0])
        self.assertIn("T2 08:30", rows[0])
        self.assertIn("价格未知", rows[1])
        self.assertIn("最短", rows[2])
        self.assertEqual(len(self.requests), 2)
        for criterion, number in (("duration", "XY1001"), ("arrival", "XY1002")):
            result = await self.query(flights, criterion=criterion)
            self.assertIn(number, result["answer"])

    async def test_price_and_minute_limits(self):
        from test_voice_rules import item
        result = await self.query([item("XY1001", "07:15", "09:20", 400),
                                   item("XY1002", "07:14", "09:19", 200),
                                   item("XY1003", "07:17", "09:21", 250),
                                   item("XY1004", price=None), item("XY1005", "07:15", price=401),
                                   item("XY1006", "07:15", arrDateTime="2026-12-23 09:00")],
                                  mode="flight", criterion="price", max_price=400,
                                  depart_after="07:15", arrive_by="09:20")
        self.assertEqual(result["returned"], 1)
        self.assertIn("XY1001", result["options"]["飞机"][0])
        self.assertEqual(self.requests["search_flight"][0]["sort_type"], 3)
        self.assertEqual(len(self.requests), 1)

    async def test_transfer_days_and_stations(self):
        from test_voice_rules import item
        route = item("XY1010", "20:00", "22:10", 600, arrStationName="甲机场")
        onward = item("XY1011", depDateTime="2026-12-23 00:05", arrDateTime="2026-12-23 02:15",
                      depStationName="乙机场")["journeys"][0]["segments"][0]
        route["journeys"][0]["segments"].append(onward)
        row = (await self.query([route]))["options"]["飞机"][0]
        for fact in ("600元 375分", "换乘115分", "甲机场", "乙机场", "12-23 02:15", "XY1011"):
            self.assertIn(fact, row)
        self.assertEqual((await self.query([route, item(stopInfos=[{}])], direct_only=True))["returned"], 0)
        onward["depDateTime"] = "2026-12-22 21:00"
        self.assertEqual((await self.query([route]))["returned"], 0)

    async def test_restricted_rail_and_missing_provider(self):
        from test_voice_rules import item
        trains = [dict(item(n), price=300) for n in ("G101", "D102")]
        result = await self.query(None, trains, high_speed_only=True)
        self.assertEqual(result["returned"], 1)
        self.assertIn("G101", result["options"]["铁路"][0])
        self.assertIn("未完成", result["options"]["飞机"])
        self.assertTrue(self.requests["search_train"][1])
        self.assertFalse(self.requests["search_flight"][1])
        self.assertIn("未完成", (await self.query(None))["answer"])

    def test_preference_is_not_assumed(self):
        text = "高铁和飞机都可以，从长沙去北京，帮我推荐一个方案"
        self.assertIsNone(policy.fast_trip_policy(text, []))
        try:
            context = policy.read_turn("no-day", text)
            self.assertIn("日期", context["context"])
        finally:
            policy.grounded_reply(turn_id="no-day")

    def test_rail_constraint_in_combined_lookup(self):
        try:
            for text, expected in [("明天飞机或高铁，给个建议", True), ("明天火车飞机都行", False),
                                   ("明天高铁动车都能坐", False), ("不坐高铁，明天去杭州", False)]:
                policy.read_turn("mode", text)
                decision = policy.skip_search(policy.FAST_TRIP_TOOL, "mode", {"mode": "both"}) or {}
                self.assertEqual(bool(decision.get("args", {}).get("high_speed_only")), expected)
        finally:
            policy.grounded_reply(turn_id="mode")

    async def test_comparison_keeps_earliest_and_shortest_separate(self):
        from test_voice_rules import item
        result = await self.query([item("XY1001", "12:30", "14:30", 900),
                                   item("XY1002", "08:30", "10:45", 400),
                                   item("XY1003", "07:30", "10:45", 300)])
        summary = result["comparison"]
        self.assertEqual(len(summary), 4)
        self.assertIn("XY1002比XY1001早到225分钟，耗时多15分钟，报价低500元", summary[3])
        self.assertIn("XY1002", summary[0])
        self.assertIn("省500元、多用15分", summary[0])
        self.assertIn("最低报价 XY1003", summary[2])
        self.assertEqual(result["returned"], 3)

    async def test_cross_mode_deltas_use_matching_trips(self):
        from test_voice_rules import item
        flights = [item("XY1001", "07:00", "09:00", 900), item("XY1002", "10:30", "12:00", 200)]
        trains = [dict(item("G101", "06:00", "08:30"), price=450)]
        result = await self.query(flights, trains)
        summary = result["comparison"][-1]
        self.assertIn("G101与XY1001", summary)
        self.assertNotIn("XY1002", summary)
        self.assertIn("铁路比飞机早到30分", summary)
        self.assertIn("铁路耗时多30分", summary)
        self.assertIn("铁路比飞机便宜450元", summary)
        result = await self.query(flights, [dict(trains[0], price=None)])
        self.assertNotIn("元", result["comparison"][-1])

    async def test_single_choice_preserves_rows_without_unrelated_deltas(self):
        from test_voice_rules import item
        result = await self.query([item("XY1001","10:15","12:00",700), item("XY1002","11:00","13:10",250)],
                                  [dict(item("G101","07:00","12:00"),price=530)], single_choice=True)
        self.assertEqual(result["returned"], 3)
        self.assertIn("最低报价 XY1002", str(result["comparison"]))
        self.assertNotIn("早到0分", str(result["comparison"]))
        self.assertNotIn("便宜", str(result["comparison"]))
        self.assertIn("250元 130分 XY1002", str(result["options"]))
        self.assertNotIn("single_choice", self.requests["search_train"][0])

    async def test_tie_is_not_a_saving(self):
        from test_voice_rules import item
        result = await self.query([item("XY1001","10:15","12:00",700)],
                                  [dict(item("G101","10:15","12:00"),price=700)])
        self.assertIn("耗时相同，报价相同", result["comparison"][-1])

    def test_only_departures_includes_every_connection(self):
        from test_voice_rules import item, NOW
        row = item("G123", "06:00", "08:00")
        row["journeys"][0]["segments"].extend(item("G456","08:50","10:00")["journeys"][0]["segments"])
        result = rules.transport_reply("search_train", "最早一班只说车次和发车时间", {"destination":"西安"}, [row], NOW)
        self.assertEqual(result, "G123，06:00发车，转G456，08:50发车。")

    def test_mixed_question_does_not_stop_on_ambiguous_place(self):
        for user, stop in [("打车多久", True), ("打车多久，天气如何", False)]:
            name = "mcp__flyai__map_query"
            policy.read_turn("mixed-route", user)
            try:
                policy.skip_search(name, "mixed-route", {})
                policy.record_search(name, "mixed-route", {"clarify_location":True,"answer":"请确认地点"})
                payload = {"tools":[name]}
                policy.prepare_voice_request("mixed-route", user, payload)
                self.assertEqual("tools" not in payload, stop)
            finally:
                policy.grounded_reply(turn_id="mixed-route")

    async def test_comparison_pair_keeps_full_rows(self):
        from test_voice_rules import item
        result = await self.query([item("XY1001", "07:00", "09:00", 900), item("XY1002", "10:30", "12:00", 200)],
                                  [dict(item("G101","06:00","08:30"),price=450)], single_choice=False)
        pair = result["pair"]
        self.assertIn("900元 120分 XY1001", str(pair))
        self.assertNotIn("XY1002", str(pair))
        self.assertIn("早到30分", pair["仅限以上两条"])
        self.assertIn("便宜450元", pair["仅限以上两条"])

    def test_combined_weather_preserves_source(self):
        policy.read_turn("source", "打车多久，中央气象台预报天气如何")
        try:
            fields = policy.skip_search("mcp__flyai__map_query", "source", {"weather":{"cities":["甲"]}})
            self.assertIn("中央气象台", fields["args"]["weather"]["subject"])
        finally:
            policy.grounded_reply(turn_id="source")

    def test_each_flight_leg_keeps_its_own_carrier(self):
        from test_voice_rules import item, NOW
        row = item("XY1122", "07:00", "09:00", marketingTransportName="示例甲")
        row["journeys"][0]["segments"].extend(item("ZZ1234","10:50","12:00",
                                                   marketingTransportName="示例乙")["journeys"][0]["segments"])
        evidence = rules.flight_evidence(list(rules.rows_for("search_flight", [row], {}, "", NOW)))
        self.assertIn("XY1122 示例甲", evidence["核对用行程"][0])
        self.assertIn("ZZ1234 示例乙", evidence["核对用行程"][0])
        self.assertIn("未确认联程", evidence["证据范围"])

    async def test_paired_deltas_for_different_rankings(self):
        from test_voice_rules import item
        flights = [item("XY1001","06:00","09:00",500), item("XY1002","09:00","11:00",200)]
        trains = [dict(item("G101","06:30","10:00"),price=530),
                  dict(item("G102","14:00","17:00"),price=420)]
        result = await self.query(flights, trains, single_choice=True)
        first, fast = result["pair"]["matched_differences"]
        self.assertIn("XY1001比G101早到60分钟，耗时少30分钟，报价低30元", first)
        self.assertIn("XY1002比G102早到360分钟，耗时少60分钟，报价低220元", fast)
        result = await self.query(flights, [dict(trains[0],price=None)], single_choice=True)
        self.assertNotIn("报价", str(result["pair"]["matched_differences"]))

    def test_missing_weather_source_is_not_attributed(self):
        for message, solo in [("按中央气象台查明天天气",True),("查天气，顺便查航班",False)]:
            name = "mcp__flyai__search_weather"
            policy.read_turn("source-check",message)
            policy.skip_search(name, "source-check", {})
            policy.record_search(name,"source-check",{"source_status":"unverified","unavailable":True,"answer":"未核实到所要求的预报。"})
            reply = policy.grounded_reply(turn_id="source-check")
            self.assertEqual(reply, "未核实到所要求的预报。" if solo else None)

    def test_weather_subject_retains_extremes_and_wind(self):
        subject = policy.weather_context("明天的最高和最低气温以及风向",{"subject":"天气预报"})
        for term in ("最高","最低","风向"):
            self.assertIn(term,subject)

    def test_explicit_single_or_comparison(self):
        for q, single in [("明天从甲去乙选一趟不要备选",True),("给两条，比较到达时间",False)]:
            policy.read_turn("qty", q)
            try:
                result = policy.skip_search(policy.FAST_TRIP_TOOL,"qty",{"mode":"rail"})
                self.assertEqual(result["args"]["single_choice"],single)
            finally:
                policy.grounded_reply(turn_id="qty")

    def test_single_choice_also_on_ticket_tools(self):
        for name, text, one in [
            ("search_train","明天去乙地，高铁只选一趟",True),
            ("search_flight","明天只坐飞机，推荐一班航班",True),
            ("search_train","明天推荐两趟高铁",False),
            ("search_train","明天有哪些高铁",False),
            ("search_flight","明天所有直飞航班，别选了",False),
        ]:
            tool = "mcp__flyai__" + name
            policy.read_turn("solo",text)
            try:
                policy.skip_search(tool, "solo", {})
                policy.record_search(tool, "solo", {"answer":"候选", "returned":4})
                payload = {"messages":[{"role":"system","content":"正常口播"}]}
                policy.prepare_voice_request("solo",text,payload)
                self.assertEqual("只输出一条行程" in payload["messages"][0]["content"],one)
            finally:
                policy.grounded_reply(turn_id="solo")

    async def test_open_recommendation_keeps_verified_alternatives(self):
        from test_voice_rules import item
        result = await self.query([item("XY1001","06:00","09:00",500)],
                                  [dict(item("G101","06:30","10:00"),price=330)])
        self.assertIn("备选", result["scope"])
        self.assertNotIn("单方案", result["scope"])
        for text in ["帮我选个合适的","只坐高铁，请推荐","飞机高铁哪个比较好"]:
            self.assertFalse(policy.choose_one(text))
        self.assertTrue(policy.choose_one("只给我一条路线"))
        self.assertFalse(policy.choose_one("各推荐一趟，比较价格"))

    def test_weather_followup_uses_current_forecast_only(self):
        for text, only in [("改成明天呢",True),("那明天和今天比呢",False),("明天天气和航班呢",False)]:
            name = "mcp__flyai__search_weather"
            policy.read_turn("day",text)
            try:
                policy.skip_search(name,"day",{})
                policy.record_search(name,"day",dict(answer="预报",source="高德天气",query={"dates":["2026-12-26"]}))
                req = {"messages":[{"role":"system","content":"口播"}]}
                policy.prepare_voice_request("day",text,req)
                self.assertEqual("更改日期" in req["messages"][0]["content"],only)
            finally:
                policy.grounded_reply(turn_id="day")

    async def test_same_mode_earlier_can_take_longer(self):
        from test_voice_rules import item
        rows = [dict(item("G111","07:10","10:32"),price=400),
                dict(item("G222","12:15","15:16"),price=400)]
        result = await self.query([], rows, mode="rail")
        self.assertIn("G111比G222早到284分钟，耗时多21分钟，报价相同",str(result["comparison"]))
        result = await self.query([], rows[:1], mode="rail")
        self.assertNotIn("同方式",str(result["comparison"]))
        rows[1]["price"] = None
        result = await self.query([], rows, mode="rail")
        self.assertIn("耗时多21分钟",result["comparison"][-1])
        self.assertNotIn("报价",result["comparison"][-1])
