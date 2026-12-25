"""Isolated checks for speech attribution, evidence and combined read-only tools."""
import asyncio
from datetime import date
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import voice_gateway as g
import travel_mcp as m
from test_flow import policy

spec = importlib.util.spec_from_file_location("news_policy", Path(__file__).parent / "plugins/flyai-news-policy/__init__.py")
news = importlib.util.module_from_spec(spec)
spec.loader.exec_module(news)


class VoiceNews(unittest.IsolatedAsyncioTestCase):
    def test_names(self):
        for text in ["飞猪发布了出行趋势。", "据高德地图公告，地图已更新。", "DeepSeek 和 Qwen3.8-Flash 有什么区别？",
                     "据飞猪官方公告，高德地图上线新功能。", "该公司与百炼合作。", "小猪的名字叫飞猪。"]:
            self.assertEqual(g.present(text, "qwen3.8-flash"), text)

    def test_providers(self):
        for text in ["本次查询由飞猪提供。", "本次路线由高德地图提供。", "我使用的模型是Qwen3.8-Flash。", "我使用的模型是Qwen4-Max。",
                     "本次查询使用的是 DeepSeek。", "从高德地图查到约六公里。"]:
            self.assertNotRegex(g.present(text,"qwen3.8-flash"),r"飞猪|高德|Qwen|DeepSeek")

    async def test_stream(self):
        async def events():
            for t in ["据飞", "猪公告，高德", "地图与Deep", "Seek合作。", "本次搜索由Deep", "Seek提供。"]:
                yield "data: "+json.dumps(dict(choices=[dict(delta=dict(content=t))]))
            yield 'data: {"choices":[{"finish_reason":"stop"}]}'
            yield 'data: [DONE]'
        out=[]
        async def emit(s): out.append(s)
        result,finish,done,_=await g.voice_stream(None,SimpleNamespace(aiter_lines=events),'qwen3.8-flash',emit)
        self.assertTrue(done and finish=="stop")
        self.assertEqual(''.join(out),result)
        self.assertTrue(result.startswith("据飞猪公告，高德地图与DeepSeek合作。"))
        self.assertEqual(result.count('DeepSeek'),1)

    async def test_reasoning_is_not_spoken(self):
        async def events():
            for delta in ({"reasoning_content": "隐藏段落。"}, {"content": "有效正文。"}):
                yield "data: " + json.dumps({"choices": [{"delta": delta}]})
            yield 'data: {"choices":[{"finish_reason":"stop"}]}'
            yield 'data: [DONE]'

        spoken = []

        async def emit(part):
            spoken.append(part)

        result, finish, done, _ = await g.voice_stream(None, SimpleNamespace(aiter_lines=events), "qwen3.8-flash", emit)
        self.assertEqual((result, finish, done), ("有效正文。", "stop", True))
        self.assertEqual(spoken, [result])

    def test_source_name(self):
        text=g.present('来源：github.com/acme/paper 的发布页。','model')
        self.assertIn("GitHub",text)
        self.assertNotIn(".com",text)

    def test_relative(self):
        for s in ('近七天','最近一周','过去7天','这一个星期'):
            self.assertEqual(news.relative_span(s,date(2026,1,4)),("2025-12-29","2026-01-04"))
        self.assertIsNone(news.relative_span("截至12月4日过去7天",date.today()))

    def test_index(self):
        hit=dict(published_date="2026-01-01",site_name="日报",url="https://example.org/"+"x"*1800,title="报道")
        s=json.dumps(dict(articles=[dict(id=i,summary="文字",url="https://fake.test",source="错误",published_date="2027-01-01")
                                    for i in (0,True,1,-1,2,"1",1)]))
        rows=m.verified_articles(s,[hit])
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]["date"],rows[0]["url"],rows[0]["source"]),("2026-01-01",hit["url"],"日报"))

    def test_stale(self):
        hit=dict(date="2026-02-01",title="标题",description="文章",url="https://a.test/20260201/abc")
        rows=lambda:list(m.deepseek_news_evidence(dict(data=dict(web=[hit])),date(2026,2,2),date(2026,2,4)))
        self.assertFalse(rows())
        hit["date"]="2026-02-03"
        self.assertFalse(rows())

    async def test_parallel(self):
        both=asyncio.Event()
        entered=[]
        async def route(client,args):
            self.assertNotIn("weather",args)
            entered.append(1)
            if len(entered)==2:both.set()
            await asyncio.wait_for(both.wait(),.25)
            return dict(answer="路线",api_calls=[],elapsed_ms=20)
        async def weather(*args):
            entered.append(2)
            if len(entered)==2:both.set()
            await asyncio.wait_for(both.wait(),.25)
            raise TimeoutError()
        with patch.object(m.amap_routes,"query",route),patch.object(m,"query_weather",weather):
            r=await m.map_with_weather(None,None,dict(mode="walking",weather=dict(cities=["乙"],dates=["2026-03-01"])),None)
        self.assertFalse(r["unavailable"])
        self.assertIn("路线",r["answer"])
        self.assertTrue(r["weather"]["unavailable"])

    def test_both_json_wrappers(self):
        article = dict(id=1, summary="正文")
        for obj in [[article],dict(articles=[article])]:
            self.assertEqual(m.news_articles(json.dumps(obj)),[article])

    def test_deduplicate(self):
        s="高空探测团队乘坐科考船从甲地出发，开始本年度大规模海洋观测任务。"
        a=dict(title="海洋观测",summary=s)
        self.assertTrue(m.same_event(a,dict(title="观测船出航",summary="昨日，"+s[:-2]+"，行程为期一个月。")))
        self.assertFalse(m.same_event(a,dict(title="观测站",summary="天文台公布望远镜观测数据。")))

    def test_non_dated_article_path(self):
        stamp="2026-12-15T16:00:00+00:00"
        url="https://example.org/news/item"
        self.assertIsNone(m.search_hit_date(stamp,url,"会议召开在2026-12-16"))
        self.assertEqual(m.search_hit_date(stamp,url,"发布时间：2026年12月16日"),date(2026,12,16))
        self.assertIsNone(m.search_hit_date(stamp,"https://example.org/20261203/item","发布时间：2026年12月16日"))
        self.assertEqual(m.search_hit_date(stamp,"https://github.com/test/example/releases/tag/v1.4",
                                           "v1.4 (2026-12-16)"),date(2026,12,16))

    def test_refinement(self):
        a,b=m.search_terms("行业新闻", date(2026,1,1), date(2026,1,3))
        self.assertNotEqual(a,b)
        self.assertTrue(max(len(a),len(b))<=128)

    def test_concurrent_and_mixed(self):
        with self.subTest("新闻不覆盖查询"):
            try:
                question="给我播一条新闻，顺便查天气"
                policy.read_turn(turn_id='m',user_message=question)
                policy.skip_search("mcp__flyai__search_news","m",{})
                policy.record_search("mcp__flyai__search_news","m",{"answer":"新闻","query":{"query":"主题"}})
                req={"tools":["search_weather"]}
                policy.prepare_voice_request("m",question,req)
                self.assertIn("tools",req)
            finally:
                policy.grounded_reply(turn_id='m')

    def test_domain_publisher(self):
        row=dict(date="2026-07-01",source="journal.example.com",title="文章",summary="公开资料")
        result=m.news_result({},[row])
        self.assertIn("journal",result["answer"])
        self.assertNotIn(".com",result["answer"])

    def test_indirect_event_dates(self):
        for day in ["2026年4月25日", "4月25日", "2026-04-25"]:
            source="记者25日从部门获悉，相关机构近日联合印发文件。"
            text=m.preserve_event_scope(day+"，相关机构联合印发文件。",source)
            self.assertNotIn(day,text)
            self.assertIn("近日",text)
            self.assertIn("未核实具体印发日",text)
            explicit=day+"，相关机构联合印发文件。"
            self.assertEqual(m.preserve_event_scope(explicit,explicit),explicit)
            reported=day+"报道，相关机构近日印发文件。"
            self.assertIn(day+"报道",m.preserve_event_scope(reported,source))

    def test_plan_date_not_discarded(self):
        s="机构近日发布方案，计划于6月12日召开会议。"
        self.assertIn("6月12日",m.preserve_event_scope(s,s))

    def test_release_kind(self):
        row=dict(date="2026-01-02",url="https://github.com/owner/project/releases/tag/v2.1.0",
                 title="Release v2.1.0",description="# v2.1.0\nPre-release \n## 2.1.0 (2026-01-02)")
        def rows(preview=False):
            return list(m.deepseek_news_evidence({"data":{"web":[row]}},date(2026,1,1),date(2026,1,3),
                                                 allow_preview=preview))
        self.assertFalse(rows())
        self.assertEqual(len(rows(True)),1)
        row['description']=row['description'].replace('Pre-release','Latest')
        self.assertEqual(len(rows()),1)

    def test_same_event_paraphrase(self):
        a=dict(title="科研进展",summary="日前实验室联合完成新型高性能光学材料低温环境控制试验，并公开数据。")
        b=dict(title="技术动态",summary="新型高性能光学材料低温环境控制试验圆满成功，团队公布了最新研究结果。")
        self.assertTrue(m.same_event(a,b))
