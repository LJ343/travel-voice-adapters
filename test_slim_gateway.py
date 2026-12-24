"""Local protocol harness. No real providers, identities or devices."""
import asyncio
import hashlib
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import voice_gateway as g
from test_flow import policy
import voice_rules as rules


class Gateway(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.seen=[]
        self.pending=asyncio.Event()
        self.release=asyncio.Event()
        self.closed=asyncio.Event()
        self.slow=False
        async def native(r):
            body=await r.json()
            sid=r.headers["X-Hermes-Session-Id"]
            self.seen.append((sid,body))
            resp=web.StreamResponse(headers={"X-Hermes-Session-Id":sid,"Content-Type":"text/event-stream"})
            await resp.prepare(r)
            if body["messages"][-1]["content"]=="wait":
                self.pending.set()
                try:
                    await self.wait_disconnect(r)
                except asyncio.CancelledError:
                    self.closed.set()
                    raise
            for v in ["从高", "德地图查到约六公里。", "飞", "猪提供的价格已核实。","Deep","Seek"," 返回明天有雨。"]:
                    await resp.write(g.event(dict(choices=[dict(delta=dict(content=v))])))
            await resp.write(g.event(dict(choices=[dict(delta={},finish_reason="stop")])))
            await resp.write(g.event("[DONE]"))
            return resp
        async def wait_disconnect(r):
                while not self.release.is_set():
                    if not r.transport or r.transport.is_closing():
                        self.closed.set()
                        return
                    await asyncio.sleep(.03)
        self.wait_disconnect=wait_disconnect
        upstream=web.Application()
        upstream.router.add_post('/v1/chat/completions',native)
        self.server=TestServer(upstream)
        await self.server.start_server()
        self.url=patch.object(g,'BACKEND',str(self.server.make_url('')).rstrip('/'))
        self.url.start()
        settings=SimpleNamespace(max_request=65536,state_dir=Path(self.temp.name),proxy_keys=(),llm_key='',flyai_key='',llm_model='qwen3.8-flash')
        self.client=TestClient(TestServer(g.create_app(settings,hashlib.sha256(b"test").hexdigest(),"local")))
        await self.client.start_server()

    async def asyncTearDown(self):
        self.release.set()
        await self.client.close()
        self.url.stop()
        await self.server.close()
        self.temp.cleanup()

    async def post(self,q='正常',sid='a',stream=False,base='/v1',history=None):
        headers={"Authorization":"Bearer test"}
        if sid:headers["X-Hermes-Session-Id"]=sid
        return await self.client.post(base+'/chat/completions',headers=headers,json=dict(model=g.MODEL,
            messages=(history or [])+[dict(role='user',content=q)],stream=stream))

    def test_removed_url(self):
        for link in ("（www.example.org）", "(https://example.org)"):
            self.assertEqual(g.present("官网"+link+"标注（节假日除外）。","model"),"官网标注（节假日除外）。")
        self.assertEqual(g.present("写一个函数 f()。","model"),"写一个函数 f()。")

    async def test_protocols(self):
        for base in ['/v1','/v1/voice','/v1/keepalive']:
            r=await self.post(base=base)
            answer=(await r.json())['choices'][0]['message']['content']
            s=await self.post(stream=True,base=base)
            frames=(await s.text()).strip().split('\n\n')
            self.assertEqual(frames[-1],'data: [DONE]')
            v=[json.loads(x[6:])['choices'][0] for x in frames[:-1]]
            self.assertEqual(v[-1]['finish_reason'],'stop')
            self.assertEqual(''.join(x['delta'].get('content','') for x in v),answer)
            self.assertIn('六公里',answer)
            self.assertIn('有雨',answer)
            self.assertNotRegex(answer,r'飞猪|高德|DeepSeek')
        self.assertTrue(all(body['stream'] for _,body in self.seen))

    async def test_sessions(self):
        await self.post(sid=None,history=[dict(role='user',content='旧')])
        await self.post(sid=None)
        self.assertEqual(self.seen[0][0],self.seen[1][0])
        self.assertEqual(len(self.seen[0][1]['messages']),2)
        await self.post(sid='explicit')
        self.assertEqual(self.seen[-1][0],'explicit')
        await self.post(sid=None)
        self.assertEqual(self.seen[0][0],self.seen[-1][0])

    async def test_automatic_session_expiry(self):
        clock = SimpleNamespace(now=1_000_000.0)
        clock.time = lambda: clock.now

        async def send(text, gap, stream=False, sid=None):
            clock.now += gap
            response = await self.post(text, sid=sid, stream=stream)
            self.assertEqual(response.status, 200)
            await response.read()
            return response.headers["X-Hermes-Session-Id"]

        with patch.object(g, "time", clock):
            initial = await send("我要去武汉", 0)
            for word in ("再见", "拜拜！", "退出", "退下吧", "再见。"):
                self.assertEqual(await send(word, 1, stream=True), initial)
                self.assertEqual(await send("刚才说去哪里", 299.999), initial)
            after_idle = await send("下一句", 300)
            self.assertNotEqual(after_idle, initial)
            self.assertEqual(await send("清空本次会话", 1), after_idle)
            self.assertNotEqual(await send("新会话", 1), after_idle)
            self.assertEqual(await send("继续", 360, sid="explicit"), "explicit")

    async def test_busy(self):
        t=asyncio.create_task(self.post('wait','one'))
        await asyncio.wait_for(self.pending.wait(),2)
        self.assertEqual((await self.post(sid='one')).status,429)
        self.assertEqual((await self.post(sid='two')).status,200)
        self.release.set()
        self.assertEqual((await t).status,200)
        self.assertEqual((await self.post(sid='one')).status,200)

    async def test_timeout_cleanup(self):
        with patch.object(g,'TURN_TIMEOUT',.35):
            r=await self.post('wait',stream=True)
            data=await r.text()
            self.assertIn('[DONE]',data)
            self.assertIn('error',data)
        await asyncio.wait_for(self.closed.wait(),1)
        self.assertEqual((await self.post()).status,200)

    async def test_disconnect_cleanup(self):
        r=await self.post('wait',stream=True)
        await self.pending.wait()
        r.close()
        await asyncio.wait_for(self.closed.wait(),1.5)
        self.assertEqual((await self.post()).status,200)

    async def test_auth(self):
        self.assertEqual((await self.client.post('/v1/chat/completions')).status,401)
        self.assertEqual((await self.post(sid='bad id')).status,400)

    def test_budget(self):
        for sid in ('one','two'):
            policy.read_turn(turn_id=sid,user_message='查公开资料')
        for _ in range(3):
            self.assertIsNone(policy.skip_search('web_search','one',{}))
        for sid in ('one','two'):
            args=dict(tools=['some'],tool_choice='auto')
            policy.prepare_voice_request(sid,'查公开资料',args)
            self.assertEqual(bool(args),sid=='two')
            policy.grounded_reply(turn_id=sid)

    def test_limits(self):
        self.assertEqual(rules.limit("找附近的一家酒店"),1)
        self.assertEqual(rules.limit("给我查附近两家酒店的名称"),2)
        self.assertEqual(rules.limit("本月12日的全部酒店"),0)

    async def test_auto_fifo_and_reset(self):
        first = await self.post("wait", sid=None, stream=True)
        await asyncio.wait_for(self.pending.wait(), 2)
        second = asyncio.create_task(self.post("清空本次会话", sid=None))
        await asyncio.sleep(.08)
        third = asyncio.create_task(self.post("新问题", sid=None))
        await asyncio.sleep(.08)
        self.assertEqual(len(self.seen), 1)
        self.assertEqual((await self.post("队列已满", sid=None)).status, 429)
        self.assertEqual((await self.post("独立", sid="other")).status, 200)
        self.release.set()
        await first.read()
        for result in await asyncio.gather(second, third):
            self.assertEqual(result.status, 200)
            await result.read()
        self.assertEqual([b["messages"][-1]["content"] for _, b in self.seen],
                         ["wait", "独立", "清空本次会话", "新问题"])
        self.assertEqual(self.seen[0][0], self.seen[2][0])
        self.assertNotEqual(self.seen[2][0], self.seen[3][0])

    async def test_auto_timeout_and_trace(self):
        first = await self.post("wait", sid=None, stream=True)
        await asyncio.wait_for(self.pending.wait(), 2)
        with patch.object(g, "AUTO_WAIT_SECONDS", .1):
            rejected = await self.post("不应写入原文", sid=None)
        self.assertEqual(rejected.status, 429)
        self.release.set()
        await first.read()
        later = await self.post("继续", sid=None, stream=True)
        await later.read()
        self.assertEqual(len(self.seen), 2)
        self.assertEqual(self.seen[0][0], self.seen[1][0])
        def log(resp):
            return (Path(self.temp.name)/"conversations"/(resp.headers["X-Request-Id"]+".jsonl")).read_text()
        self.assertNotIn("不应写入原文", log(rejected))
        self.assertIn("queue_timeout", log(rejected))
        stages = [json.loads(line)["stage"] for line in log(later).splitlines()]
        self.assertEqual(stages.count("first_content"), 1)
        self.assertLess(stages.index("first_content"), stages.index("stream_finished"))

    async def test_auto_queued_disconnect(self):
        first = await self.post("wait", sid=None, stream=True)
        await asyncio.wait_for(self.pending.wait(), 2)
        pending = asyncio.create_task(self.post("已断开", sid=None))
        await asyncio.sleep(.1)
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        await asyncio.sleep(.1)
        self.release.set()
        await first.read()
        self.assertEqual((await self.post("继续", sid=None)).status, 200)
        self.assertEqual(len(self.seen), 2)

    async def test_new_session_in_queue(self):
        first = await self.post("wait", sid=None, stream=True)
        await asyncio.wait_for(self.pending.wait(), 2)
        request = self.client.post("/v1/chat/completions", headers={
            "Authorization":"Bearer test", "X-Hermes-New-Session":"1"},
            json={"messages":[{"role":"user","content":"问候"}]})
        reset = asyncio.ensure_future(request)
        await asyncio.sleep(.1)
        self.release.set()
        await first.read()
        self.assertEqual((await reset).status, 200)
        self.assertEqual((await self.post("接上", sid=None)).status, 200)
        self.assertNotEqual(self.seen[0][0], self.seen[1][0])
        self.assertEqual(self.seen[1][0], self.seen[2][0])
