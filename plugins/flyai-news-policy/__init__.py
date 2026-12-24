"""Keep news searches within the voice request's time and source budget."""

from collections import OrderedDict
from datetime import datetime, timedelta
import re
from threading import Lock
from zoneinfo import ZoneInfo


SHANGHAI = ZoneInfo("Asia/Shanghai")
RELATIVE_DAY = re.compile(r"今天|今日|当天|昨天|昨日|前天")
DATE_RANGE = re.compile(r"之前|以后|之后|以来|截至|至今|最近|过去|近[一二两三四五六七八九十\d]+天")
NEWS_SUBJECT = re.compile(r"新闻|报道|头条|新政策|开源.{0,16}新版本|大模型.{0,10}发布|文艺界|娱乐圈|科技动态|新发布|新进展")
NEWS_TIME = re.compile(r"今天|今日|当天|昨天|昨日|前天|最新|近日|最近|过去|近[一二三四五六七八九十0-9]|本周|上周|\d{1,2}月\d{1,2}[日号]|\d{4}[-/]\d{1,2}[-/]\d{1,2}")
PUBLIC_LINK = re.compile(r"https?://", re.I)
DAY_OFFSET = {"今天": 0, "今日": 0, "当天": 0, "昨天": -1, "昨日": -1, "前天": -2}
turns = OrderedDict()
lock = Lock()


def relative_span(text, today):
    digits = dict(zip("一二三四五六七八九十",range(1,11)), 两=2)
    match = re.search(r"(?:最近|过去|近|这)([一二两三四五六七八九十]|\d{1,2})(?:个)?(天|日|周|星期)",text)
    if not match or re.search(r"之前|以前|截至|截止|\d+月\d+日|\d{4}-\d{2}-\d{2}", text):
        return None
    length = int(match[1]) if match[1].isdigit() else digits[match[1]]
    if match[2] in ("周","星期"):
        length *= 7
    if 1 <= length <= 90:
        return ((today-timedelta(days=length-1)).isoformat(), today.isoformat())


def read_turn(turn_id="", user_message=None, **_):
    if not turn_id:
        return
    window = None
    dated_news = False
    if isinstance(user_message, str):
        dated_news = bool(NEWS_SUBJECT.search(user_message) and NEWS_TIME.search(user_message)
                          and not PUBLIC_LINK.search(user_message))
        window = relative_span(user_message, datetime.now(SHANGHAI).date())
        if not window and not DATE_RANGE.search(user_message):
            offsets = {DAY_OFFSET[day] for day in RELATIVE_DAY.findall(user_message)}
            if len(offsets) == 1:
                absolute_day = (datetime.now(SHANGHAI).date() + timedelta(days=offsets.pop())).isoformat()
                window = (absolute_day,absolute_day)
    with lock:
        turns.setdefault(turn_id, (window, False, dated_news))
        if len(turns) > 256:
            turns.popitem(last=False)


def limit_news(tool_name="", turn_id="", **_):
    if tool_name not in {"mcp__flyai__search_news", "web_search", "web_extract"} or not turn_id:
        return
    with lock:
        window, used, dated_news = turns.get(turn_id, (None, False, False))
        if tool_name != "mcp__flyai__search_news":
            if dated_news and not used:
                return {"action": "block", "message": (
                    "本轮是在查询指定日期或近期的新闻报道。请调用 mcp__flyai__search_news，"
                    "传入主题和所问的北京时间范围，由新闻工具核对发布日期和来源。"
                )}
            return
        if used:
            return {"action": "block", "message": "本轮已查询过新闻，请按已取得的结果简短回答。"}
        turns[turn_id] = (window, True, dated_news)
        if len(turns) > 256:
            turns.popitem(last=False)
    if window:
        return {"action": "modify", "args": {"start_date": window[0], "end_date": window[1]}}


def register(ctx):
    ctx.register_hook("pre_llm_call", read_turn)
    ctx.register_hook("pre_tool_call", limit_news)
