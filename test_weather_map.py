"""Offline district, forecast, source and POI checks. No API credentials required."""
import copy
import unittest
from unittest.mock import AsyncMock, patch

import amap_routes as maps
import travel_mcp as travel
from test_amap_routes import poi
from test_voice_rules import NOW


class Landmarks(unittest.TestCase):
    def test_scenic_area_and_store_are_different(self):
        store = dict(poi("小湖石桥店", 30.2, "060000"), address="小湖石桥")
        area = poi("小湖风景名胜区-石桥飞雪", 30.3, "110202")
        self.assertIs(maps.pick([store, area], "小湖石桥", "甲市"), area)
        self.assertIs(maps.pick([store, area], "小湖石桥店", "甲市"), store)
        with self.assertRaises(maps.Ambiguous):
            maps.pick([store], "小湖石桥", "甲市")

    def test_exact_landmark_and_district(self):
        area = poi("甲市古楼", 30.1, "110202")
        label = poi("古楼", 30.2, "190700")
        secondary = poi("古楼", 30.4, "110000")
        self.assertIs(maps.pick([label, secondary, area], "古楼", "甲市"), area)
        with self.assertRaises(maps.Ambiguous):
            maps.pick([area, dict(secondary, adcode="330403")], "古楼", "甲市")
        with self.assertRaises(maps.Unclear):
            maps.pick([dict(area, cityname="甲乙市")], "古楼", "甲市")

    def test_missing_city_does_not_substitute_a_store(self):
        one = dict(poi("甲市小湖风景名胜区-石桥飞雪", 30.3, "110202"), cityname="甲市")
        two = dict(poi("乙市小湖风景区-石桥飞雪", 31.1, "110202"), cityname="乙市")
        store = poi("小湖石桥店", 30.1, "060000")
        self.assertIs(maps.pick([store, one], "小湖石桥", ""), one)
        with self.assertRaises(maps.Ambiguous):
            maps.pick([store, one, two], "小湖石桥", "")

    def test_museum_alias_excludes_entries(self):
        museum = poi("海城博物院", 30.1, "110201|140100")
        gate = poi("海城博物院-南门", 30.3, "110200")
        self.assertIs(maps.pick([gate, museum], "海城", "甲市"), museum)
        with self.assertRaises(maps.Ambiguous):
            maps.pick([gate], "海城", "甲市")


class Weather(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.maps = object.__new__(maps.Maps)
        self.place = dict(name="甲市", adcode="123400", level="city")
        self.report = dict(city="甲市", adcode="123400", reporttime="2026-12-21 14:40:00",
                           weather="晴", temperature="0", humidity="58",
                           casts=[dict(date="2026-12-22", dayweather="阴", nightweather="雪",
                                       daytemp="2", nighttemp="-3")])

    def mock(self, **changes):
        row = dict(copy.deepcopy(self.report), **changes)
        self.maps.weather_get = AsyncMock(side_effect=[dict(districts=[self.place]),
                                                      dict(forecasts=[row], lives=[row])])

    async def test_short_forecast_and_live(self):
        for live, day, expected in [(False,"2026-12-22","白天阴，2℃，夜间雪，-3℃"),
                                    (True,"2026-12-21","气温0℃，相对湿度58%")]:
            self.mock()
            reply = await self.maps.weather("甲", [day], NOW, live)
            self.assertIn(expected, reply["lines"][0])
            self.assertEqual(self.maps.weather_get.call_args.kwargs,
                             dict(city="123400", extensions="base" if live else "all"))

    async def test_missing_wrong_or_stale(self):
        for change in [dict(adcode="111111"), dict(city="乙市"), dict(casts=[]),
                       dict(reporttime="2026-12-20 12:00:00"), dict(reporttime="2026-12-21 16:30:00")]:
            self.mock(**change)
            with self.assertRaises(maps.Unclear):
                await self.maps.weather("甲", ["2026-12-22"], NOW)

    async def test_multiple_districts(self):
        self.maps.weather_get = AsyncMock(return_value=dict(districts=[self.place,dict(self.place,adcode="223400")]))
        with self.assertRaises(maps.Ambiguous):
            await self.maps.weather("甲", ["2026-12-22"], NOW)
        self.maps.weather_get.assert_awaited_once()

    async def test_fallback_paths(self):
        with patch.object(maps, "Maps", return_value=self.maps) as create:
            for subject, day in [("逐小时预报","2026-12-22"),("中央气象台","2026-12-22"),
                                 ("气温","2026-12-26"),("空气质量","2026-12-21")]:
                self.assertIsNone(await travel.amap_weather(None, ["甲"], [day], subject, NOW))
            create.assert_not_called()
            self.mock(casts=[])
            self.assertIsNone(await travel.amap_weather(None, ["甲"], ["2026-12-22"], "天气", NOW))

    async def test_requested_source(self):
        data = dict(cities=["甲"], dates=["2026-12-22"], subject="中央气象台")
        with patch.object(travel, "Model"), patch.object(travel, "Agent") as agent:
            agent.return_value.weather_reply = AsyncMock(return_value="甲 2026-12-22天气\n晴 19度\n来源 乙市气象台")
            result = await travel.query_weather(None, None, data, NOW)
            self.assertNotIn("19度", result["answer"])
            self.assertIn("未核实", result["answer"])
