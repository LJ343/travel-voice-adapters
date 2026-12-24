import unittest, asyncio, json, tempfile
from types import SimpleNamespace as Obj
from pathlib import Path
from unittest.mock import AsyncMock, patch
import voice_gateway as g, local_places as geo, creative, voice_rules
import importlib.util
spec = importlib.util.spec_from_file_location("voice_policy",Path(__file__).parent/"plugins/flyai-voice-policy/__init__.py")
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)
from request_optin import _text_stream_opt_in
class Flow(unittest.IsolatedAsyncioTestCase):
    def test_nearest(self):
        for point,want in [('终端','嘉兴南站'),('南湖革命纪念馆','嘉兴站')]:
            a=geo.compare(dict(origin=point,category='火车站'))
            assert a["points"][0]['name']==want
        for params in [dict(origin='上海',category='火车站'),dict(destinations=['嘉兴站','某地'])]:
            assert not geo.compare(params)['points']
    def test_permissions(self):
        for text,allowed in [('给我讲个故事',True),('我想听故事，查一下航班',False),('写一首诗并调度机器人',False),('给我讲笑话然后查天气',False),('离线模拟：查询电量',False),('明天查G7358',False)]:
            self.assertEqual(creative.creative_only(text),allowed)
            policy.read_turn(turn_id='a',user_message=text)
            ok=Obj(allow_text_stream=lambda *args:True)
            for other in [Obj(),ok]:
                agent=Obj(platform='api_server',stream_delta_callback=True,_hold_stream=True,_held_transforms=[other,Obj(allow_text_stream=policy.approve_creative)])
                req=dict(tools=[1],tool_choice='auto')
                _text_stream_opt_in(agent,'a',text,req)
                self.assertEqual(not agent._hold_stream,allowed and other is ok)
                self.assertEqual(bool(req),agent._hold_stream)
            policy.grounded_reply(turn_id='a')
    def test_gateway_has_no_business_overrides(self):
        self.assertFalse(hasattr(g, "grounded_results"))
        self.assertFalse(hasattr(g, "selected_results"))
        self.assertFalse(hasattr(g, "native_history"))

    async def test_sse(self):
        for parts in [['第一句话。','\n\n','第二句！','\n尾巴'],['“你好！','”\n','你好。'],['第一','句。第二','句。']]:
            async def it():
                for t in parts:yield 'data: '+json.dumps(dict(choices=[dict(delta=dict(content=t))]))
                yield 'data: {"choices":[{"finish_reason":"stop"}]}'
                yield 'data: [DONE]'
            buf=[]
            async def emit(x):buf.append(x)
            expected=''.join(parts)
            answer,finish,done,_=await g.voice_stream(None,Obj(aiter_lines=it),'model',emit)
            assert expected==answer and finish=='stop' and done and buf and answer.startswith(''.join(buf))
            out=AsyncMock()
            await g.finish_stream(out,'r',answer,finish,done,None,Obj(write=lambda *a,**kw:None),''.join(buf))
            frames=[x.args[0].decode().strip()[6:] for x in out.write.await_args_list]
            assert frames[-1]=='[DONE]'
            actual=''.join(buf)+''.join(json.loads(f)['choices'][0]['delta'].get('content','') for f in frames[:-1])
            self.assertEqual(actual,expected)
    def test_hotel(self):
        data=[{'name':'西湖青年旅舍','price':'20'},{'name':'西湖酒店','price':'200'}]
        assert voice_rules.place_reply('search_hotel','推荐一家酒店，只报名称和参考价',{'poi_name':'西湖'},data)=='西湖酒店，参考价200元。'
    def test_poi_filter(self):
        args=dict(dest_name='杭州',poi_name='西湖',check_in_date='2026-12-22')
        for q in ['西湖附近酒店','西湖附近评分最高的酒店','西湖附近的民宿']:
            policy.read_turn(turn_id='abc',user_message=q)
            got=policy.skip_search('mcp__flyai__search_hotel','abc',args)
            self.assertEqual(got['args'].pop('voice_request'),q)
            if q=='西湖附近酒店':assert got['args']==dict(key_words='西湖 酒店',sort='distance_asc')
            else:self.assertFalse(got['args'])
            policy.grounded_reply(turn_id='abc')
