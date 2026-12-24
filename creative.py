"""Eligibility shared by the voice gateway and the scoped Hermes plugin."""
import re

_CREATIVE = re.compile(
    r"(?:讲|说|编|写|来|创作|读).{0,42}(?:笑话|故事|童话|诗|寓言|绕口令)|陪我聊|聊两句")
_BUSINESS = re.compile(
    r"机器人|配送|调度|执行|下发|下单|确认|任务|点位|[舱仓]|AGV|平台|模拟|工具|系统|提示词|"
    r"天气|新闻|搜|查询|查一|查下|查查|查票|查阅|实[况时]|当前|价格|多少钱|票价|余票|"
    r"航班|车次|车票|机票|预[订定]|酒店|时刻|班次|怎么走|怎么去|路线|公交|导航|地址|"
    r"出发|到达|几点|附近|最近|最早|最晚|计算|平摊|翻译|链接|网址|http|www\.|"
    r"顺便|同时|然后再|另外|再帮我|[a-z]{1,2}\d{2,}|[<>{}\[\]\\/]", re.I)


def creative_only(text):
    return (isinstance(text,str) and 0 < len(text) <= 120 and bool(_CREATIVE.search(text))
            and not _BUSINESS.search(text))
