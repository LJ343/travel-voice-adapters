import json
import sys
import tempfile
import unittest
from pathlib import Path

from app.results import render_results
from app.tools import FlyAI, ToolFailure
from test_service import settings


def render(tool, data, args=None):
    return render_results([{"tool": tool, "arguments": args or {}, "ok": True, "result": {"data": data}}])


class ResultDetailsTests(unittest.TestCase):
    def test_separate_trip_legs_keep_transfer_and_stop_details(self):
        outbound = {
            "journeyType": "中转", "totalDuration": "420", "transferDuration": "70",
            "segments": [
                {"depStationName": "起点机场", "arrStationName": "中转机场", "arrTerm": "T1",
                 "depDateTime": "2026-12-01 09:00:00", "marketingTransportNo": "AB101",
                 "stopInfos": [{"stationName": "经停机场", "duration": "-50",
                                "arrDateTime": "2026-12-01 10:10:00", "depDateTime": "2026-12-01 11:00:00"}]},
                {"depStationName": "中转机场", "depTerm": "T3", "arrStationName": "终点机场",
                 "arrDateTime": "2026-12-01 16:00:00", "quantity": 0, "marketingTransportNo": "AB102"},
            ],
        }
        returning = {
            "journeyType": "直达",
            "segments": [{"depStationName": "终点机场", "arrStationName": "起点机场",
                          "depDateTime": "2026-12-03 12:00:00", "marketingTransportNo": "AB103"}],
        }
        item = {"journeys": [outbound, returning], "ticketPrice": "420.00",
                "tags": ["耗时最短"], "jumpUrl": "https://example.com/flyai/飞猪/book"}
        text, bindings = render("search_flight", {"itemList": [item]})
        self.assertIn("行程 1：起点机场 → 终点机场 · 中转 · 全程420分钟 · 换乘等待70分钟", text)
        self.assertIn("换乘地点：中转机场 T1 → 中转机场 T3", text)
        self.assertIn("行程 2：终点机场 → 起点机场 · 直达", text)
        self.assertIn("经停：经停机场；2026-12-01 10:10:00 → 2026-12-01 11:00:00", text)
        self.assertNotIn("-50", text)
        self.assertIn("上游返回数量 0", text)
        self.assertIn("搜索标签：耗时最短", text)
        self.assertIn(item["jumpUrl"], text)
        self.assertEqual(bindings[0]["item"], item)

    def test_keyword_variants_and_poi_ticket_date_keep_business_fields(self):
        item = {"title": "飞猪演出门票", "skuCommissionStruct": {
            "儿童票（不可退）": {"price": "¥38", "commissionMoneyYuan": "567.89"},
            "12345678": {"price": "69"},
        }}
        text, _ = render("keyword_search", {"itemList": [{"info": item}]})
        self.assertIn("儿童票（不可退）：搜索返回参考价 ¥38", text)
        self.assertIn("未给出名称的规格：搜索返回参考价 69元", text)
        for hidden in ("飞猪", "12345678", "567.89"):
            self.assertNotIn(hidden, text)
        poi = {"name": "博物馆", "freePoiStatus": "FREE", "ticketInfo": {
            "ticketName": "特展", "priceDate": "2026-12-01", "price": 0,
        }}
        text, _ = render("search_poi", {"itemList": [poi]})
        self.assertIn("景区免票状态：免费", text)
        self.assertIn("特展；搜索返回参考价：0元；价格对应日期：2026-12-01", text)

    def test_semantic_supplier_replacement_leaves_original_url(self):
        address = "https://example.com/FlyAI/飞猪/book"
        text, _ = render("ai_search", f"基于飞猪搜索结果。[预订]({address})")
        self.assertIn(f"基于本次搜索结果。[预订]({address})", text)


class CandidateStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_confirmed_no_candidate_status_becomes_empty_business_result(self):
        result = {"status": 1, "data": None, "message": "机票：本次已查询范围内，行业未返回候选"}
        args = {"origin": "起点", "destination": "终点", "journey_type": 1}
        with tempfile.TemporaryDirectory() as tmp:
            config = settings(tmp)
            config.node_bin = sys.executable
            config.cli_path = Path(tmp) / "fixture_cli.py"
            config.cli_path.write_text(f"print({json.dumps(result, ensure_ascii=False)!r})\n")
            response = await FlyAI(config).call("search_flight", args)
            text, bindings = render_results([{"tool": "search_flight", "arguments": args, "ok": True, "result": response}])
            self.assertIn("本次查询范围内未返回直达航班候选。", text)
            self.assertEqual(bindings, [])
            for failure in ({**result, "message": "搜索机票低价行业失败"}, {**result, "error": "upstream error"}):
                config.cli_path.write_text(f"print({json.dumps(failure, ensure_ascii=False)!r})\n")
                with self.assertRaises(ToolFailure):
                    await FlyAI(config).call("search_flight", args)
