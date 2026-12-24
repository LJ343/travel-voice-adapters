import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app.agent import Agent, AgentFailure, WEATHER_UNAVAILABLE
from app.grounding import LOCAL_REPLIES
from test_service import settings
from test_targeted_lookup import Planner, Search, history


class WeatherPlanner(Planner):
    weather_text = "测试天气预报"
    search_usage = {"x_tools": {"search": {"count": 1}}, "prompt_tokens": 32, "completion_tokens": 16, "total_tokens": 48}

    def __init__(self, *calls):
        super().__init__(*calls)
        self.weather_requests = []

    async def weather(self, messages, max_tokens):
        self.weather_requests.append(messages)
        prompt = messages[-1]["content"]
        place = re.search(r"仅查询以下地点：(.+)", prompt)
        day = re.search(r"仅查询以下预报适用日期：(.+)", prompt)
        forecasts = [{"city": city, "date": when, "summary": self.weather_text, "source": "当地气象台"}
                     for city in place[1].split("、") for when in day[1].split("、")]
        return json.dumps({"forecasts": forecasts}, ensure_ascii=False), self.search_usage, "stop"


class IntentRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def ask(self, messages, model, stream=True, max_tokens=512):
        tool = Search(lambda *_: {"status": 0, "data": "工具结果"})
        with tempfile.TemporaryDirectory() as tmp:
            events = [event async for event in Agent(settings(tmp), model, tool).run(messages, stream, max_tokens)]
        reply = next(value for kind, value in events if kind == "result")
        self.assertEqual(reply["text"], "".join(value for kind, value in events if kind == "text"))
        return tool.calls, reply

    async def test_logged_farewells_and_fragments_skip_search_even_with_previous_results(self):
        fail = self.fail

        class UnexpectedModel:
            async def turn(self, *args):
                fail("A known non-query reached the model")
                yield "text", ""

        base = history("查北京南到上海虹桥的高铁") + [{"role": "assistant", "content": "此前的查询结果"}]
        for utterance, policy in [
            ("退下吧", "farewell"), ("退出", "farewell"), ("现在关机", "farewell"),
            ("你好小河", "greeting"),
            ("把温度开过去到那边", "repeat_query"), ("帮我查一下你好小德", "repeat_query"),
        ]:
            with self.subTest(utterance=utterance):
                calls, reply = await self.ask(base + history(utterance), UnexpectedModel())
                self.assertEqual(calls, [])
                self.assertEqual(reply["text"], LOCAL_REPLIES[policy])

    async def test_non_search_answers_are_not_replaced_even_after_a_train_query(self):
        class NoTool:
            async def turn(self, *args):
                yield "text", self.response
                yield "message", {"role": "assistant", "content": self.response}

        for question, response in [
            ("你多大了", "我是数字助手，没有人的年龄。"),
            ("你你看见屏幕了吧", "我看不到你的屏幕。"),
            ("离你最近是哪个机场", "我没有所在的位置。您在哪座城市或哪个区？"),
            ("刚刚那个麦克风怎么这样", "我看不到麦克风设置。您是遇到了收音问题吗？"),
            ("那个那边嗯蓝色先", "您想查什么？请再说一遍。"),
            ("飞机为什么能飞？", "机翼与流动的空气相互作用产生升力。"),
            ("高铁一等座和二等座有什么区别？", "一等座通常更宽敞。"),
            ("帮我写一首关于坐高铁的小诗", "晨光随列车穿过原野。"),
            ("为什么会下雨？", "水汽凝结成水滴，水滴变大后落下。"),
            ("今天有点累，陪我聊两句吧", "好呀，今天发生了什么？"),
            ("旅行这个话题，陪我聊两句吧", "好呀，你更喜欢慢慢逛还是随性出发？"),
            ("今天星期几？", "今天是星期一。"),
            ("可以换成英文说你叫什么吗？", "My name is Xiao De."),
        ]:
            with self.subTest(question=question):
                model = NoTool()
                model.response = response
                messages = history("查北京南到上海虹桥的高铁", question)
                calls, reply = await self.ask(messages, model, stream=False)
                self.assertEqual(model.tool_choice, "auto")
                self.assertEqual(calls, [])
                self.assertEqual(reply["text"], response)
                self.assertEqual(reply["history"][-1]["content"], response)

    async def test_calendar_question_after_train_search_answers_the_date_without_searching(self):
        model = Planner(("search_train", {"origin": "北京", "destination": "上海"}))
        day = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        calls, reply = await self.ask(history("查北京南到上海虹桥的高铁", "今天几号"), model)
        self.assertEqual(calls, [])
        self.assertEqual(reply["text"], f"今天是{day.year}年{day.month}月{day.day}日。")

    async def test_device_location_is_local_even_after_travel_history(self):
        model = Planner(("search_train", {"origin": "北京", "destination": "上海"}))
        calls, reply = await self.ask(history("查北京南到上海虹桥的高铁", "小德，我们现在在哪里？"), model)
        self.assertEqual(calls, [])
        self.assertIn("这台设备位于浙江省嘉兴市南湖区中国航信云数据中心", reply["text"])
        self.assertIn("示例路1001号", reply["text"])

    async def test_precise_local_device_address_stays_out_of_model_context(self):
        class InspectPlanner(Planner):
            async def turn(self, messages, *args):
                self.outbound = json.dumps(messages, ensure_ascii=False)
                async for event in super().turn(messages, *args):
                    yield event

        model = InspectPlanner(("ai_search", {}))
        checkpoint = {
            "role": "assistant",
            "content": "这台设备位于浙江省嘉兴市南湖区中国航信云数据中心，地址是示例路1001号。",
        }
        messages = history("你现在在哪？") + [checkpoint] + history("就在你这儿附近，有没有家常菜馆？")
        calls, reply = await self.ask(messages, model)
        self.assertNotIn("云数据中心", model.outbound)
        self.assertNotIn("1001号", model.outbound)
        self.assertIn("示例路周边", model.outbound)
        self.assertIn("示例路周边", calls[0][1]["query"])
        self.assertEqual(reply["history"][1], checkpoint)

    async def test_model_identity_question_never_calls_model_or_travel_tools(self):
        for question in ("你是什么模型？", "你的后端模型ID是什么？", "你是Qwen3.8-Flash吗？"):
            with self.subTest(question=question):
                model = Planner(("search_train", {"origin": "北京"}))
                calls, reply = await self.ask(history("查北京到上海的高铁", question), model)
                self.assertEqual(calls, [])
                self.assertEqual(reply["text"], LOCAL_REPLIES["identity"])

    async def test_prose_does_not_reveal_the_configured_model_id(self):
        class Model:
            async def turn(self, *args):
                text = "我是通义千问，内部型号是 Qwen 3.8 Flash。14 乘 17 等于 238。"
                yield "text", text
                yield "message", {"role": "assistant", "content": text}

        with tempfile.TemporaryDirectory() as tmp:
            config = settings(tmp)
            config.llm_model = "qwen3.8-flash"
            services = Search(lambda *_: None)
            events = [
                event async for event in Agent(config, Model(), services).run(history("顺便帮我做一道算术"), True, 512)
            ]
        text = dict(events)["result"]["text"]
        self.assertIn("德创数字的航班助手小德", text)
        self.assertIn("238", text)
        self.assertNotIn("3.8", text)
        self.assertNotIn("千问", text)
        self.assertEqual(services.calls, [])

    async def test_compare_last_ticket_list_without_requery_or_using_old_turn(self):
        def tool_turn(call_id, options):
            call = {"id": call_id, "type": "function", "function": {"name": "search_train", "arguments": "{}"}}
            items = [{"ticketPrice": price, "journeys": [{"segments": [{"marketingTransportNo": train}]}]}
                     for train, price in options]
            payload = {"ok": True, "result": {"data": {"itemList": items}}}
            return [
                {"role": "assistant", "content": None, "tool_calls": [call]},
                {"role": "tool", "tool_call_id": call_id, "content": json.dumps(payload)},
                {"role": "assistant", "content": "此前的结果"},
            ]
        messages = (
            history("查今天杭州东到上海虹桥的车次") + tool_turn("old", [("G777", "10")])
            + history("改明天") + tool_turn("new", [("G196", "55"), ("G397", "￥32")])
            + history("刚才的车次哪个好？要最便宜的，别再查了。")
        )
        calls, answer = await self.ask(messages, Planner())
        self.assertEqual(calls, [])
        self.assertIn("G397", answer["text"])
        self.assertIn("32", answer["text"])
        self.assertNotIn("G777", answer["text"])

    async def test_valid_short_and_mixed_utterances_still_search_on_first_turn(self):
        cases = [
            (history("明天嘉兴到广州的航班") + [
                {"role": "assistant", "content": "广州目的机场是白云吗？"}, *history("白云"),
            ], "search_flight", {"origin": "嘉兴", "destination": "广州白云"}),
            (history("西安北到嘉兴南的高铁", "那后天呢"), "search_train", {"origin": "西安北", "destination": "嘉兴南"}),
            (history("查嘉兴到上海的高铁", "只要直达"), "search_train", {"origin": "嘉兴", "destination": "上海", "journey_type": 1}),
            (history("飞机为什么会飞？再帮我查嘉兴到广州的航班"), "search_flight", {"origin": "嘉兴", "destination": "广州"}),
            (history("陪我聊两句旅行吧，顺便查嘉兴到广州的航班"), "search_flight", {"origin": "嘉兴", "destination": "广州"}),
            (history("今天杭州天气怎么样", "那查明天杭州到上海的高铁"), "search_train", {"origin": "杭州", "destination": "上海"}),
            (history("你好小德，帮我查下嘉兴到广州的航班"), "search_flight", {"origin": "嘉兴", "destination": "广州"}),
            (history("刘欢"), "keyword_search", {"query": "刘欢演出"}),
            (history("嘉兴到杭州的车票") + [
                {"role": "assistant", "content": "您要看杭州东还是杭州西？"}, *history("杭州西"),
            ], "search_train", {"origin": "嘉兴", "destination": "杭州西"}),
        ]
        for messages, name, args in cases:
            with self.subTest(latest=messages[-1]["content"]):
                model = Planner((name, args))
                calls, reply = await self.ask(messages, model)
                self.assertEqual(calls, [(name, args)])
                self.assertIn("工具结果", reply["text"])

    async def test_default_flight_departure_only_when_no_origin_was_provided(self):
        model_args = {"origin": "北京", "destination": "西安", "sort_type": 6, "dep_date": "2026-12-09"}
        for question in ("去西安最早的航班", "后天 帮我查去西安最早的航班"):
            with self.subTest(question=question):
                calls, answer = await self.ask(
                    history("能聊两句吗？", question),
                    Planner(("search_flight", model_args)),
                )
                self.assertEqual(calls, [("search_flight", {**model_args, "origin": "嘉兴南湖机场"})])
                self.assertIn("未指定出发地，本次按嘉兴南湖机场查询", answer["text"])

        disclosed_origins = [
            history("上海到西安最早的航班"),
            history("去西安最早的航班，从上海出发"),
            history("去西安最早的航班，我现在在上海"),
            history("我现在在上海", "去西安最早的航班"),
            history("上海出发", "那去西安最早的航班"),
            history("想去西安") + [{"role": "assistant", "content": "您从哪座城市出发？"}]
            + history("上海", "去西安最早的航班"),
        ]
        for messages in disclosed_origins:
            with self.subTest(messages=messages):
                args = {**model_args, "origin": "上海"}
                calls, answer = await self.ask(messages, Planner(("search_flight", args)))
                self.assertEqual(calls, [("search_flight", args)])
                self.assertNotIn("未指定出发地", answer["text"])

    async def test_flight_number_and_return_do_not_get_default_origin(self):
        cases = [
            ("去西安的CA1234航班最早几点？", {"transport_no": "CA1234", "origin": "北京", "destination": "西安"}),
            ("去西安往返的机票", {"origin": "上海", "destination": "西安", "back_date": "2026-12-12"}),
        ]
        for question, args in cases:
            with self.subTest(question=question):
                calls, reply = await self.ask(history(question), Planner(("search_flight", args)))
                self.assertEqual(calls, [("search_flight", args)])
                self.assertNotIn("未指定出发地", reply["text"])

    async def test_transport_short_answers_clarify_without_a_trip(self):
        model = Planner(("search_poi", {"city_name": "北京", "keyword": "飞机"}))
        for messages in (history("飞机"), history("我要去西安", "今天有点累，聊两句", "火车"), history("哪个快", "哪个更快")):
            with self.subTest(messages=messages):
                calls, answer = await self.ask(messages, model)
                self.assertEqual(calls, [])
                self.assertIn("哪里" if messages[-1]["content"] != "哪个更快" else "目的地", answer["text"])

    async def test_short_transport_choice_only_searches_selected_mode_and_current_trip(self):
        plan = [
            ("search_poi", {"city_name": "北京", "keyword": "飞机"}),
            ("search_flight", {"origin": "北京", "destination": "上海", "dep_date_start": "2026-12-08"}),
            ("search_train", {"origin": "北京", "destination": "上海", "dep_date_end": "2026-12-09"}),
        ]
        for word, name, origin in [
            ("飞机", "search_flight", "嘉兴南湖机场"), ("火车", "search_train", "嘉兴")
        ]:
            with self.subTest(word=word):
                messages = history("从上海去杭州旅游", "我要去西安") + [
                    {"role": "assistant", "content": "去西安，您想坐飞机还是火车？"},
                    *history(word),
                ]
                calls, answer = await self.ask(messages, Planner(*plan))
                self.assertEqual(calls, [(name, {"origin": origin, "destination": "西安"})])
                self.assertIn("未指定出发地", answer["text"])

    async def test_bare_destination_follows_trip_prompt_and_carries_train_or_flight_choice(self):
        for first, bare_city, mode, expected in [
            ("我要出去玩", "广州", "飞机", ("search_flight", "嘉兴南湖机场", "广州")),
            ("我准备出去玩", "西安", "高铁", ("search_train", "嘉兴", "西安")),
            ("我要从上海出发", "杭州", "火车", ("search_train", "上海", "杭州")),
        ]:
            with self.subTest(first=first, city=bare_city):
                if first == "我要从上海出发":
                    first_history = history(first) + [{"role": "assistant", "content": "好的，请问您想去哪里、大概什么时候出发？"}]
                else:
                    calls, reply = await self.ask(history(first), Planner())
                    self.assertEqual(calls, [])
                    first_history = reply["history"]
                calls, reply = await self.ask(first_history + history(bare_city), Planner(("search_poi", {"city_name": bare_city})))
                self.assertEqual(calls, [])
                self.assertEqual(reply["text"], f"去{bare_city}，您想坐飞机还是火车？")
                name, origin, destination = expected
                invented = "CZ6235" if name == "search_flight" else "G999"
                calls, _ = await self.ask(reply["history"] + history(mode), Planner((name, {"transport_no": invented})))
                self.assertEqual(calls, [(name, {"origin": origin, "destination": destination})])

    async def test_uncertain_spoken_route_does_not_override_model_places(self):
        prefix = history("飞机") + [
            {"role": "assistant", "content": "您想坐飞机去哪里？未指定出发地时，我会按嘉兴查询。"},
        ]
        for utterance in ("不是这边到上海没有飞机", "是不是这边到上海没有飞机？", "嘉兴到上海有没有航班？"):
            with self.subTest(utterance=utterance):
                args = {"origin": "嘉兴南湖机场", "destination": "上海"}
                calls, _ = await self.ask(prefix + history(utterance), Planner(("search_flight", args)))
                self.assertEqual(calls, [("search_flight", args)])

    async def test_selected_mode_preserves_user_supplied_flight_and_train_numbers(self):
        for number, spoken, mode, tool, origin in [
            ("CA1858", "CA 1858", "飞机", "search_flight", "嘉兴南湖机场"),
            ("G7536", "G7536", "高铁", "search_train", "嘉兴"),
        ]:
            with self.subTest(number=number):
                messages = history(f"去上海，查{mode} {spoken}", mode)
                calls, _ = await self.ask(messages, Planner((tool, {"transport_no": number})))
                self.assertEqual(calls, [(tool, {"origin": origin, "destination": "上海", "transport_no": number})])

    async def test_device_origin_and_nanhu_district_are_rail_city_for_shanghai_followup(self):
        for first in (
            "从这里去上海怎么去", "从南湖区去上海怎么去", "从你现在所在的地方去上海怎么去",
            "从我现在所在的地方去上海怎么去", "从示例路1001号出发去上海",
        ):
            with self.subTest(first=first):
                calls, reply = await self.ask(history(first), Planner())
                self.assertEqual(calls, [])
                self.assertIn("去上海", reply["text"])
                calls, _ = await self.ask(reply["history"] + history("火车"), Planner())
                self.assertEqual(calls, [("search_train", {"origin": "嘉兴", "destination": "上海"})])

    async def test_device_origin_only_is_a_departure_answer_and_missing_route_is_clarified(self):
        messages = history("我现在要去上海", "火车") + [
            {"role": "assistant", "content": "您想从哪里出发呢？"},
            *history("从你现在所在的地方"),
        ]
        now = datetime(2026, 12, 8, 8, 49, tzinfo=ZoneInfo("Asia/Shanghai"))
        with patch("app.agent.datetime") as clock:
            clock.now.return_value = now
            calls, _ = await self.ask(messages, Planner())
            self.assertEqual(calls, [("search_train", {
                "origin": "嘉兴", "destination": "上海", "dep_date": "2026-12-08", "dep_hour_start": 8,
            })])

        calls, reply = await self.ask(history("从你现在所在的地方"), Planner())
        self.assertEqual(calls, [])
        self.assertIn("嘉兴市南湖区中国航信云数据中心（示例路1001号）出发。您要去哪里", reply["text"])
        calls, reply = await self.ask(history("从我现在所在的地方"), Planner())
        self.assertEqual(calls, [])
        self.assertIn("按默认位置", reply["text"])
        calls, reply = await self.ask(history("我现在在上海", "从我现在所在的地方"), Planner())
        self.assertEqual(calls, [])
        self.assertIn("按您说的上海出发", reply["text"])

    async def test_origin_reply_after_query_keeps_the_active_destination_mode_and_time(self):
        now = datetime(2026, 12, 8, 9, 19, tzinfo=ZoneInfo("Asia/Shanghai"))
        cases = (
            ("我现在要去上海", "火车", "从我现在所在的地方", "search_train", "嘉兴", "上海", {"dep_date": "2026-12-08", "dep_hour_start": 9}),
            ("我要去广州，明天出发", "飞机", "从这里", "search_flight", "嘉兴南湖机场", "广州", {"dep_date": "2026-12-09"}),
            ("我现在要去上海", "火车", "从杭州出发", "search_train", "杭州", "上海", {"dep_date": "2026-12-08", "dep_hour_start": 9}),
        )
        for route, mode, origin_reply, name, origin, destination, schedule in cases:
            with self.subTest(route=route, origin_reply=origin_reply), patch("app.agent.datetime") as clock:
                clock.now.return_value = now
                _, first = await self.ask(history(route), Planner())
                initial_calls, prior = await self.ask(first["history"] + history(mode), Planner())
                self.assertEqual([tool for tool, _ in initial_calls], [name])
                calls, reply = await self.ask(prior["history"] + history(origin_reply), Planner())
                self.assertEqual(calls, [(name, {"origin": origin, "destination": destination, **schedule})])
                self.assertNotIn("您想坐火车去哪里", reply["text"])
                if name == "search_train":
                    calls, _ = await self.ask(reply["history"] + history("从苏州出发"), Planner())
                    self.assertEqual(calls, [(name, {"origin": "苏州", "destination": destination, **schedule})])

    async def test_origin_reply_after_unrelated_question_does_not_resurrect_route(self):
        messages = history("我现在要去上海", "火车", "你现在在哪里") + [
            {"role": "assistant", "content": "这台设备位于嘉兴市南湖区。"},
            *history("从我现在所在的地方"),
        ]
        calls, reply = await self.ask(messages, Planner())
        self.assertEqual(calls, [])
        self.assertIn("您要去哪里", reply["text"])

    async def test_repeated_comparison_without_route_leads_to_short_destination_prompt(self):
        _, reply = await self.ask(history("哪个更快呢"), Planner())
        calls, reply = await self.ask(reply["history"] + history("哪个更快你就推荐哪个"), Planner())
        self.assertEqual(calls, [])
        self.assertTrue(reply["text"].startswith("您要去哪个城市？"))
        calls, _ = await self.ask(reply["history"] + history("上海"), Planner())
        self.assertEqual([(tool, args["destination"]) for tool, args in calls], [("search_flight", "上海"), ("search_train", "上海")])

    async def test_bare_location_command_asks_one_question_and_keeps_qualified_navigation(self):
        calls, reply = await self.ask(history("查过飞机", "前往迎宾点"), Planner(("search_poi", {"city_name": "嘉兴"})))
        self.assertEqual(calls, [])
        self.assertEqual(reply["text"], "您说的是哪里的迎宾点？")
        calls, _ = await self.ask(history("怎么走到浦东机场的迎宾点？"), Planner())
        self.assertEqual([name for name, _ in calls], ["ai_search"])

    async def test_rail_default_is_a_city_and_complete_station_request_is_preserved(self):
        for question, expected in [
            ("去西安最早的火车", "嘉兴"),
            ("北京南站到西安北站最早的高铁", "北京南站"),
        ]:
            with self.subTest(question=question):
                args = {"origin": "北京南站", "destination": "西安", "sort_type": 6}
                calls, _ = await self.ask(history(question), Planner(("search_train", args)))
                self.assertEqual(calls, [("search_train", {**args, "origin": expected})])

    async def test_mode_comparison_asks_only_for_date_then_queries_both_on_that_date(self):
        first = history("我现在要去西安", "我现在在嘉兴", "我要去上海") + [
            {"role": "assistant", "content": "去上海，您想坐飞机还是火车？"},
            *history("哪个快你给我推荐最优方案"),
        ]
        calls, answer = await self.ask(first, Planner())
        self.assertEqual(calls, [])
        self.assertIn("嘉兴到上海", answer["text"])
        self.assertIn("您哪天出发", answer["text"])
        self.assertNotIn("西安", answer["text"])

        day = (datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)).isoformat()
        messages = answer["history"] + history("明天")
        tool = Search(lambda name, args: {"data": {"itemList": [{"journeys": [{
            "totalDuration": "150" if name == "search_flight" else "75",
            "segments": [{"depDateTime": day + " 09:00:00"}],
        }]}]}})
        with tempfile.TemporaryDirectory() as tmp:
            events = [event async for event in Agent(settings(tmp), Planner(), tool).run(messages, True, 512)]
        self.assertEqual(tool.calls, [
            ("search_flight", {"origin": "嘉兴南湖机场", "destination": "上海", "dep_date": day, "sort_type": 4}),
            ("search_train", {"origin": "嘉兴", "destination": "上海", "dep_date": day, "sort_type": 4}),
        ])
        self.assertIn("火车少75分钟", dict(events)["result"]["text"])

    async def test_immediate_departure_uses_current_trip_date_and_future_departures(self):
        now = datetime(2026, 12, 7, 15, 25, tzinfo=ZoneInfo("Asia/Shanghai"))
        first = history("我现在要去西安", "我现在要去上海") + [
            {"role": "assistant", "content": "去上海，您想坐飞机还是火车？"},
            *history("哪个更快"),
        ]
        device_history = history("我现在要去上海") + [
            {"role": "assistant", "content": "你想坐飞机还是火车？"},
        ]
        explicit_reply = history("我要去上海", "哪个更快") + [
            {"role": "assistant", "content": "可以比较嘉兴到上海。您哪天出发？我按同一天比较飞机和火车。"},
            *history("现在"),
        ]

        def result(name, _):
            future = ("16:10", "17:10", "60") if name == "search_flight" else ("15:35", "17:05", "90")
            return {"data": {"itemList": [{"journeys": [{
                "totalDuration": duration,
                "segments": [{"depDateTime": f"2026-12-07 {dep}:00", "arrDateTime": f"2026-12-07 {arr}:00"}],
            }]} for dep, arr, duration in [("15:10", "15:20", "10"), future]]}}

        for messages in (
            first,
            explicit_reply,
            device_history + history("推荐一个最优的方案"),
            device_history + history("哪个更快你就推荐哪个"),
            history("我现在从嘉兴出发去上海，帮我比较还没出发的航班和高铁，哪个更快？"),
            history("我现在从嘉兴去上海查一下飞机和高铁哪个更快"),
        ):
            with self.subTest(messages=messages), tempfile.TemporaryDirectory() as tmp, patch("app.agent.datetime") as clock:
                clock.now.return_value = now
                tool = Search(result)
                events = dict([event async for event in Agent(settings(tmp), Planner(), tool).run(messages, True, 512)])
                self.assertEqual(tool.calls, [
                    ("search_flight", {"origin": "嘉兴南湖机场", "destination": "上海", "dep_date": "2026-12-07", "dep_hour_start": 15, "sort_type": 6}),
                    ("search_train", {"origin": "嘉兴", "destination": "上海", "dep_date": "2026-12-07", "dep_hour_start": 15, "sort_type": 6}),
                ])
                reply = events["result"]["text"]
                self.assertIn("今天北京时间15:25之后", reply)
                self.assertIn("航班12月7日17:10到达，火车12月7日17:05到达，火车早到5分钟", reply)
                self.assertEqual(reply.count("此方案已过出发时间"), 2)
                self.assertEqual(reply.count("本次返回2条方案"), 2)

    async def test_incomplete_comparison_recovers_destination_on_next_turn(self):
        now = datetime(2026, 12, 7, 15, 25, tzinfo=ZoneInfo("Asia/Shanghai"))
        for first in ("哪个更快你就推荐哪个", "推荐一个最优的方案"):
            calls, answer = await self.ask(history(first), Planner())
            self.assertEqual(calls, [])
            self.assertIn("告诉我目的地", answer["text"])
            for reply, date_args in (
                ("西安", {"dep_date": "2026-12-07", "dep_hour_start": 15}),
                ("西安，明天出发", {"dep_date": "2026-12-08"}),
            ):
                with self.subTest(first=first, reply=reply), patch("app.agent.datetime") as clock:
                    clock.now.return_value = now
                    calls, _ = await self.ask(answer["history"] + history(reply), Planner())
                    self.assertEqual(calls, [
                        ("search_flight", {"origin": "嘉兴南湖机场", "destination": "西安", "sort_type": 6 if "dep_hour_start" in date_args else 4, **date_args}),
                        ("search_train", {"origin": "嘉兴", "destination": "西安", "sort_type": 6 if "dep_hour_start" in date_args else 4, **date_args}),
                    ])

    async def test_both_ticket_types_with_constraints_keep_the_model_tool_selection(self):
        args = {"origin": "嘉兴南湖机场", "destination": "西安", "seat_class_name": "经济舱"}
        calls, _ = await self.ask(
            history("从嘉兴到西安，查经济舱机票和高铁二等座，哪个更快？"),
            Planner(("search_flight", args)),
        )
        self.assertEqual(calls, [("search_flight", args)])

    async def test_recommendation_remains_generic_outside_a_transport_choice(self):
        messages = history("我在考虑怎么装修书房") + [
            {"role": "assistant", "content": "您喜欢现代风格还是传统风格？"},
            *history("推荐一个最优的方案"),
        ]

        class Model:
            async def turn(self, *args):
                answer = "书房可以用浅色墙面和靠窗的书桌。"
                yield "text", answer
                yield "message", {"role": "assistant", "content": answer}
        calls, reply = await self.ask(messages, Model())
        self.assertEqual(calls, [])
        self.assertIn("书房", reply["text"])

    async def test_immediate_departure_is_carried_to_a_single_mode_and_explicit_date_takes_priority(self):
        now = datetime(2026, 12, 7, 15, 25, tzinfo=ZoneInfo("Asia/Shanghai"))
        confirm = {"role": "assistant", "content": "去上海，您想坐飞机还是火车？"}
        for original, date_args in (
            ("我现在要去上海", {"dep_date": "2026-12-07", "dep_hour_start": 15}),
            ("我现在要去上海，明天出发", {"dep_date": "2026-12-08"}),
        ):
            with self.subTest(original=original), patch("app.agent.datetime") as clock:
                clock.now.return_value = now
                calls, _ = await self.ask(history(original) + [confirm, *history("火车")], Planner())
                self.assertEqual(calls, [("search_train", {"origin": "嘉兴", "destination": "上海", **date_args})])

    async def test_model_draft_prefix_is_not_displayed(self):
        class Model:
            async def turn(self, *args):
                text = "用户反复说还想再听一次。我应该耐心回应。  好的，我再说一遍。"
                yield "text", text
                yield "message", {"role": "assistant", "content": text}
        _, answer = await self.ask(history("能重说一遍吗"), Model())
        self.assertEqual(answer["text"], "好的，我再说一遍。")

    async def test_weather_is_not_a_travel_product_or_an_old_train_followup(self):
        for messages in [
            history("杭州东到上海虹桥的高铁", "今天嘉兴和西安的天气怎么样？"),
            history("明天杭州天气预报", "那后天呢？"),
            history("明天杭州天气预报", "那后天呢？", "西安呢？"),
            history("上海今晚会下雨吗？"),
            history("从杭州出发的高铁", "明天天气怎么样？"),
            history("今天天气怎么样？"),
            history("现在这里的天气怎样啊？"),
            history("今天会不会下雨？"),
        ]:
            with self.subTest(messages=messages):
                model = WeatherPlanner(("keyword_search", {"query": "酒店"}))
                calls, reply = await self.ask(messages, model)
                self.assertEqual(calls, [])
                self.assertIn(model.weather_text, reply["text"])
                self.assertEqual(reply["usage"]["total_tokens"], 48)
                [weather_request] = model.weather_requests
                self.assertIn("嘉兴市", weather_request[0]["content"])
                prompt = weather_request[-1]["content"]
                self.assertIn(messages[-1]["content"], prompt)
                self.assertNotIn("高铁", prompt)
                if messages[-1]["content"] in {"那后天呢？", "西安呢？"}:
                    self.assertIn(" / ".join(message["content"] for message in messages[:-1]), prompt)
                    expected = (datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=2)).isoformat()
                    self.assertIn(f"仅查询以下预报适用日期：{expected}", prompt)

    async def test_weather_without_confirmed_web_search_is_not_shown(self):
        model = WeatherPlanner()
        model.search_usage = {"total_tokens": 4}
        calls, reply = await self.ask(history("嘉兴今晚会不会下雨？"), model)
        self.assertEqual(calls, [])
        self.assertEqual(reply["text"], WEATHER_UNAVAILABLE)

    async def test_weather_forecast_with_wrong_city_or_date_is_not_displayed(self):
        class WrongWeather(WeatherPlanner):
            async def weather(self, messages, max_tokens):
                data = {"forecasts": [
                    {"city": "嘉兴", "date": "2026-12-08", "summary": "旧日期", "source": "气象台"},
                    {"city": "杭州", "date": "2026-12-09", "summary": "别的城市", "source": "气象台"},
                    {"city": "西安", "date": "2026-12-09", "summary": "测试天气预报", "source": "气象台"},
                ]}
                return json.dumps(data, ensure_ascii=False), self.search_usage, "stop"

        now = datetime(2026, 12, 8, 14, 31, tzinfo=ZoneInfo("Asia/Shanghai"))
        with patch("app.agent.datetime") as clock:
            clock.now.return_value = now
            calls, reply = await self.ask(history("明天嘉兴和西安的天气怎么样？"), WrongWeather())
        self.assertEqual(calls, [])
        self.assertIn("西安 2026-12-09天气", reply["text"])
        self.assertIn("嘉兴 2026-12-09未查到", reply["text"])
        self.assertNotIn("旧日期", reply["text"])
        self.assertNotIn("杭州", reply["text"])

    async def test_weather_and_train_keep_the_train_tool(self):
        for question in [
            "帮我查杭州今天的天气，再帮我查杭州东到上海虹桥的高铁",
            "查杭州天气和杭州东到上海虹桥的高铁",
            "杭州今晚天气怎样？顺便帮我查明天杭州东到上海虹桥的高铁。",
        ]:
            with self.subTest(question=question):
                args = {"origin": "杭州东", "destination": "上海虹桥"}
                model = WeatherPlanner(("search_train", {**args, "transport_no": "G"}))
                calls, reply = await self.ask(history(question), model)
                self.assertEqual(calls, [("search_train", args)])
                self.assertIn("工具结果", reply["text"])
                self.assertIn(model.weather_text, reply["text"])
                self.assertEqual(len(model.weather_requests), 1)
                self.assertNotIn("高铁", model.weather_requests[0][-1]["content"])

    async def test_mixed_weather_failure_still_returns_train(self):
        class WeatherFailure(WeatherPlanner):
            async def weather(self, messages, max_tokens):
                raise AgentFailure("timeout", "model_timeout", 504)

        requested = {"origin": "嘉兴南站", "destination": "上海虹桥站"}
        proposed = {"origin": "嘉兴南", "destination": "上海虹桥", "transport_no": "G"}
        calls, reply = await self.ask(history("今天嘉兴天气怎样？顺便查嘉兴南站到上海虹桥站的高铁"),
                                      WeatherFailure(("search_train", proposed)))
        self.assertEqual(calls, [("search_train", requested)])
        self.assertIn("工具结果", reply["text"])
        self.assertIn(WEATHER_UNAVAILABLE, reply["text"])

    async def test_sdk_length_probe_preserves_finish_reason(self):
        class Truncated:
            async def turn(self, *args):
                yield "text", "您好"
                yield "finish_reason", "length"
                yield "message", {"role": "assistant", "content": "您好"}

        _, reply = await self.ask(history("Hello"), Truncated(), max_tokens=1)
        self.assertEqual(reply["finish_reason"], "length")
