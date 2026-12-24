import json
import tempfile
import unittest
from datetime import date

from app.agent import Agent
from app.contracts import Contract
from app.tools import no_flight_candidates, no_train_candidates
from test_service import settings


def history(*questions):
    return [{"role": "user", "content": question} for question in questions]


EMPTY_STATIONS = {
    "status": 1, "data": None,
    "message": "火车：无候选匹配指定站点，可改用城市查询",
}


class Planner:
    def __init__(self, *calls):
        self.calls = calls

    async def turn(self, *args):
        yield "message", {"role": "assistant", "tool_calls": [
            {"type": "function", "id": str(i), "function": {
                "name": name, "arguments": json.dumps(arguments, ensure_ascii=False),
            }} for i, (name, arguments) in enumerate(self.calls)
        ]}


class Search:
    def __init__(self, respond):
        self.calls = []
        self.respond = respond

    async def call(self, name, args):
        self.calls.append((name, args))
        return self.respond(name, args)


class TargetedLookupTests(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, questions, plan, response):
        service = Search(response)
        with tempfile.TemporaryDirectory() as tmp:
            events = [e async for e in Agent(settings(tmp), Planner(*plan), service).run(history(*questions), True, 512)]
        return service.calls, next(value["text"] for kind, value in events if kind == "result")

    async def test_food_landmarks_and_oral_followup_use_semantic_search_only(self):
        cases = [
            ("请推荐嘉兴南湖旅游区附近的美食。",),
            ("请推荐西安钟楼附近的美食。",),
            ("帮我找机场附近酒店旁边的餐厅",),
            ("在嘉兴月河吃家常菜", "那就找两家，带地址"),
            ("给我推荐嘉兴南湖机场附近的烧烤店",),
            ("西安钟楼附近哪里能吃到泡馍？给我店名和地址，酒店就别给我了。",),
        ]
        for questions in cases:
            with self.subTest(questions=questions):
                calls, text = await self.run_case(
                    questions, [("keyword_search", {"query": "美食"}), ("search_poi", {"city_name": "嘉兴"})],
                    lambda *_: {"data": "本次候选：[街区](https://example.com/spot)"},
                )
                self.assertEqual([name for name, _ in calls], ["ai_search"])
                self.assertTrue(all(q in calls[0][1]["query"] for q in questions))
                self.assertIn("[街区](https://example.com/spot)", text)

    async def test_explicit_combination_and_dining_products_keep_their_queries(self):
        cases = [
            ("找月河附近酒店，再推荐一家餐厅", [("search_hotel", {"dest_name": "嘉兴"}), ("ai_search", {})]),
            ("查西安钟楼附近的美食团购套餐", [("keyword_search", {"query": "西安钟楼 美食团购"})]),
            ("查嘉兴到西安的航班和火车票", [("search_flight", {"origin": "嘉兴", "destination": "西安"})]),
        ]
        for question, plan in cases:
            with self.subTest(question=question):
                calls, _ = await self.run_case((question,), plan, lambda *_: {"data": {"itemList": [{"name": "示例"}]}})
                self.assertEqual([name for name, _ in calls], [name for name, _ in plan])

    async def test_verified_route_in_both_directions_and_unknown_route(self):
        option = [("search_poi", {"city_name": "嘉兴", "keyword": "南湖机场"})]
        for question, expected in [
            ("给出从嘉兴南湖机场到嘉兴中航信云数据中心的推荐出行方案", "一楼到达层"),
            ("中国航信嘉兴数据中心到嘉兴南湖机场怎么走", "二楼出发层"),
        ]:
            calls, text = await self.run_case((question,), option, lambda *_: {"data": ""})
            self.assertEqual(calls, [])
            self.assertIn(expected, text)
            self.assertIn("示例路1001号", text)
        question = "从嘉兴南湖机场到嘉兴博物馆的推荐出行方案"
        calls, _ = await self.run_case((question,), option, lambda *_: {"data": ""})
        self.assertEqual([name for name, _ in calls], ["ai_search"])
        self.assertIn(question, calls[0][1]["query"])

    async def test_known_airport_station_shuttle_uses_guide_without_guessing_schedule(self):
        plan = [("ai_search", {})]
        for question, direction in [
            ("嘉兴南湖机场怎么去嘉兴南站，想坐公交", "从嘉兴南湖机场到嘉兴南站"),
            ("请问从嘉兴南站到嘉兴南湖机场有直达公交吗？", "从嘉兴南站到嘉兴南湖机场"),
            ("从南湖机场到嘉兴南站怎么走比较方便呀？", "从嘉兴南湖机场到嘉兴南站"),
            ("嘉兴南湖机场到嘉兴南站的公交怎么坐啊？", "从嘉兴南湖机场到嘉兴南站"),
            ("那南湖机场到嘉兴南站有公交车不？", "从嘉兴南湖机场到嘉兴南站"),
        ]:
            with self.subTest(question=question):
                calls, reply = await self.run_case((question,), plan, lambda *_: {"data": "综合搜索"})
                self.assertEqual(calls, [])
                self.assertIn(direction, reply)
                self.assertIn("98路", reply)
                self.assertIn("末班，请出发前", reply)
        for question in [
            "从嘉兴南湖机场到嘉兴站怎么坐公交？",
            "从嘉兴南湖机场到嘉兴南站怎么坐公交，还想查附近的酒店",
            "从嘉兴南湖机场到嘉兴南站，今晚末班公交是几点？",
        ]:
            with self.subTest(question=question):
                calls, reply = await self.run_case((question,), plan, lambda *_: {"data": "综合搜索"})
                self.assertEqual([name for name, _ in calls], ["ai_search"])
                self.assertIn("综合搜索", reply)

    async def test_station_and_data_center_directions_give_the_verified_address(self):
        plan = [("ai_search", {})]
        for question in [
            "从嘉兴南站到中国航信云数据中心怎么走？",
            "从这里怎么去嘉兴南站？",
        ]:
            with self.subTest(question=question):
                calls, reply = await self.run_case((question,), plan, lambda *_: {"data": ""})
                self.assertEqual(calls, [])
                self.assertIn("示例路1001号", reply)
                self.assertIn("没有核实这段路的具体公交车次", reply)

        calls, reply = await self.run_case(
            ("我现在在桐乡", "从这里怎么去嘉兴南站？"), plan,
            lambda *_: {"data": "本次查询路线"},
        )
        self.assertEqual([name for name, _ in calls], ["ai_search"])
        self.assertIn("我现在在桐乡", calls[0][1]["query"])
        self.assertIn("本次查询路线", reply)

    async def test_deictic_dining_gets_the_site_without_overriding_user_location(self):
        plan = [("keyword_search", {"query": "推荐附近家常菜馆"})]
        latest = "就在你这儿附近，有没有家常菜馆？给个地址。"
        for questions, expect_site in [
            (("你在什么地方？", latest), True),
            (("我现在在杭州", latest), False),
        ]:
            with self.subTest(questions=questions):
                calls, _ = await self.run_case(questions, plan, lambda *_: {"data": "本次搜索结果"})
                self.assertEqual([name for name, _ in calls], ["ai_search"])
                self.assertIn(latest, calls[0][1]["query"])
                self.assertEqual("示例路周边" in calls[0][1]["query"], expect_site)
                self.assertNotIn("1001号", calls[0][1]["query"])
                self.assertNotIn("云数据中心", calls[0][1]["query"])

    async def test_sim_validity_period_does_not_add_unasked_itinerary_search(self):
        question = "我要去日本玩七天，手机支持eSIM，帮我找当地能用的上网卡。"
        plan = [("keyword_search", {"query": "日本七天eSIM"})]
        calls, text = await self.run_case((question,), plan, lambda *_: {"data": "七天eSIM"})
        self.assertEqual(calls, plan)
        self.assertIn("七天eSIM", text)

    async def test_filtered_flight_availability_is_not_a_service_error(self):
        response = {
            "status": 1, "data": None,
            "message": "机票：本次查询范围内暂无票源。已下发筛选条件（仅直飞、舱等经济舱、出发机场JNH、到达机场PKX），可能影响结果",
        }
        tools = [("search_flight", {"origin": "嘉兴南湖机场", "destination": "北京大兴", "journey_type": 1})]
        calls, text = await self.run_case(("查嘉兴到北京大兴的直飞机票",), tools, lambda *_: response)
        self.assertEqual(calls, tools)
        self.assertTrue(no_flight_candidates("search_flight", response))
        self.assertTrue(no_flight_candidates("search_flight", {**response, "message": "机票：本次查询范围内暂无票源"}))
        self.assertFalse(no_flight_candidates("search_flight", {**response, "error": "系统故障"}))
        self.assertIn("暂无可售直达票源", text)
        self.assertNotIn("本次查询未完成", text)

    async def test_empty_train_retries_only_inferred_direct_filter(self):
        args = {"origin": "嘉兴南站", "destination": "西安北站", "journey_type": 1,
                "dep_date": "2026-12-01", "seat_class_name": "二等座"}
        alternative = {"data": {"itemList": [{"price": "¥200", "jumpUrl": "https://example.com/train"}]}}
        def result(_, actual):
            return EMPTY_STATIONS if actual.get("journey_type") == 1 else alternative
        plan = [("search_train", args)]
        calls, text = await self.run_case(("12月1日嘉兴南站到西安北站的高铁",), plan, result)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1], ("search_train", {k: v for k, v in args.items() if k != "journey_type"}))
        self.assertIn("https://example.com/train", text)
        for questions in [
            ("12月1日嘉兴南站到西安北站的高铁，只要直达",),
            ("查嘉兴南到西安北的直达高铁", "那明天呢？"),
        ]:
            calls, text = await self.run_case(questions, plan, result)
            self.assertEqual(calls, plan)
            self.assertIn("未返回匹配指定站点的直达车次", text)
            self.assertNotIn("查询未完成", text)
        success, _ = await self.run_case(("查杭州东到上海虹桥的高铁",), plan, lambda *_: alternative)
        self.assertEqual(success, plan)
        self.assertFalse(no_train_candidates("search_train", {**EMPTY_STATIONS, "message": "系统错误"}))


class SemanticRevisionTests(unittest.TestCase):
    def test_complete_new_semantic_request_does_not_forward_an_older_task(self):
        query = Contract(
            history("查下北京的酒店", "帮我推荐西安钟楼附近的泡馍店，写清店名和地址"), date(2026, 11, 26),
        ).enforce("ai_search", {})["query"]
        self.assertIn("西安钟楼附近的泡馍店", query)
        self.assertNotIn("北京的酒店", query)

    def test_new_departure_date_is_explicit_even_with_old_human_history(self):
        question = "明天下午离开"
        query = Contract(history("我今天下午抵达嘉兴南湖，后天下午离开", question), date(2026, 11, 26))
        args = query.enforce("ai_search", {})
        self.assertTrue(args["query"].startswith(question + "\n"))
        self.assertIn("2026-11-27下午", args["query"])
        self.assertIn("后天下午离开", args["query"])
