"""OpenAI-compatible terminal endpoint with a private Hermes backend."""

import asyncio
from contextlib import closing
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

from aiohttp import web
from dotenv import load_dotenv
import httpx


ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "source" if (ROOT / "source/app").is_dir() else ROOT.parent / "flyai-openai-service"
sys.path.insert(0, str(SOURCE))

from app.agent import final_model_text
from app.config import Settings
from app.results import without_web_links
from app.tracing import Trace


SHANGHAI = ZoneInfo("Asia/Shanghai")
BACKEND = "http://127.0.0.1:8642"
MODEL = "flyai-hermes"
BACKEND_MODEL = "flyai-travel"
SESSION_IDLE = 300
SESSION_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
def error(message, status, code, request_id=None):
    headers = {"X-Request-Id": request_id} if request_id else None
    return web.json_response({"error": {"message": message, "type": code, "code": code}},
                             status=status, headers=headers)


class TerminalSession:
    """Remember a native Hermes session ID, without storing or merging messages."""

    def __init__(self, directory):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / "terminal.sqlite3"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS terminal (slot INTEGER PRIMARY KEY, id TEXT, last_used REAL)")

    def recent(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute("SELECT id, last_used FROM terminal WHERE slot = 1").fetchone()
        return row[0] if row and time.time() - row[1] < SESSION_IDLE else None

    def remember(self, identifier):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO terminal VALUES (1, ?, ?)", (identifier, time.time()))


def session_route(request):
    if request.headers.get("X-Hermes-New-Session","").lower() in ("1","true"):
        return "terminal-" + uuid4().hex, True
    native = request.headers.get("X-Hermes-Session-Id")
    if native is not None:
        if not SESSION_ID.fullmatch(native):
            raise ValueError("会话标识无效。")
        return native, False
    legacy = request.headers.get("session_id") or request.headers.get("X-Session-ID")
    if legacy:
        if len(legacy) > 256:
            raise ValueError("会话标识无效。")
        return "terminal-" + hashlib.sha256(legacy.encode()).hexdigest(), False
    # Resolve an implicit session only after earlier automatic turns finish.
    return None, True


# Only remove attribution for this assistant's own service. A vendor can also
# be the news subject, product, source or a word in a quotation.
_PROVIDER = (r"(?:飞\s*猪(?:旅行)?|飛\s*豬|fliggy|fly\s*ai|高\s*[德徳](?:\s*地图)?|"
             r"a\s*map|gao\s*de|deep\s*seek|深度求索|通义千问|千问|qwen|百炼|hermes(?:\s+agent)?)"
             r"(?:[ _-]*\d+(?:\.\d+)*(?:[-_ ]?(?:flash|plus|max))?)?")
_ATTRIBUTION = re.compile(
    r"(?P<scope>(?:本次|此次|本轮|这次|当前|小德的|本助手的|我的|本|小德本次)(?:查询|搜索|检索|回答|回复|路线|导航|服务|结果|数据|信息|地图|票价|报价|底层|模型|技术|支持|的|\s){1,8}"
    r"(?:是由|由|来自于?|基于|使用的是|使用|采用的是|采用|接入的是|接入|调用的是|调用|是)\s*)"
    r"(?P<supplier>"+_PROVIDER+r")(?=\s*(?:提供|驱动|支持|返回|平台|接口|查询|生成|模型|技术|引擎|服务|数据|[，,。！？!?、；]|$))"
    r"|(?P<lookup>(?:我(?:刚刚|刚|已|帮您)?|本次|此次|这次|^|[，,。！？!?；\n])(?:从|通过|使用|调用|基于|根据)\s*)"
    r"(?P<backend>"+_PROVIDER+r")(?=\s*(?:为您|帮您|的)?(?:查到|查询到|查得|返回的|搜索结果|查询结果|检索到|规划的路线))"
    r"|(?P<standalone>^|[，,。！？!?；\n])(?P<name>"+_PROVIDER+r")(?=\s*(?:为您查询到|提供的(?:价格|路线|票价|查询结果)|返回(?:的)?(?:结果|票价|价格|数据|[^，。！？]{0,10}(?:有雨|有雪|晴|多云|气温))))"
    r"|(?P<notice>^|[，,。！？!?；\n])(?:数据|地图|路线|查询|本次服务|服务)(?:来源|提供方|服务商)?[：:]?\s*(?:由|来自|是)\s*(?P<partner>"+_PROVIDER+r")(?=\s*(?:提供|驱动|支持|返回|[，。！？]|$))"
    r"|(?P<identity>(?:我是由|我使用的是|我使用的模型是|我接入的是|我的底层模型是|我的服务商是)\s*)(?P<engine>"+_PROVIDER+r")", re.I)


def _remove_attribution(match):
    for field in ("supplier", "backend", "name", "engine", "partner"):
        if match[field]:
            return match[0][:match.start(field)-match.start()] + "查询服务"
    return match[0]


def present(content, internal_model):
    visible = re.sub(r"[\u200b-\u200f\ufeff]", "", final_model_text(content))
    visible = _ATTRIBUTION.sub(_remove_attribution, visible)
    # Keep a pronounceable source when a bare project URL would leave an empty label.
    visible = re.sub(r"((?:出处|来源)[：:]\s*)(?:https?://)?github\.com/([\w.-]+)/([\w.-]+)(?:/[^，。\s]*)?",
                     r"\1GitHub 上的 \2/\3", visible, flags=re.I)
    visible = re.sub(r"((?:出处|来源)[：:]\s*)(?:https?://)?(?:www\.)?([a-z0-9-]+)\.(?:org|com|net|dev|cn|io)(?=\s|[，。])",
                     r"\1\2", visible, flags=re.I)
    speech = without_web_links(visible)
    if visible != speech:
        # URL removal can leave an empty aside. Preserve ordinary parentheses.
        speech = re.sub(r"（[ \t]*）|\([ \t]*\)", "", speech)
    return speech.lstrip()


def validate(body):
    if not isinstance(body, dict) or body.get("model", MODEL) != MODEL:
        raise ValueError(f"请选择 {MODEL} 模型。")
    messages = body.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= 128:
        raise ValueError("messages 必须包含至少一条消息。")
    for item in messages:
        if not isinstance(item, dict) or item.get("role") not in {"system", "developer", "assistant", "user"}:
            raise ValueError("消息角色无效。")
        if not isinstance(item.get("content"), (str, list)):
            raise ValueError("消息内容无效。")
    if messages[-1]["role"] != "user" or not messages[-1]["content"]:
        raise ValueError("最后一条消息应为用户问题。")
    stream = body.get("stream", False)
    if type(stream) is not bool:
        raise ValueError("stream 必须为布尔值。")
    day = datetime.now(SHANGHAI).date().isoformat()
    context = {"role": "system", "content": f"当前北京时间日期为 {day}，请以此解释明天、后天和今天。"}
    return messages, {"model": BACKEND_MODEL, "messages": [context, *messages], "stream": stream}


def event(payload):
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return ("data: " + text + "\n\n").encode()


async def voice_stream(response, upstream, internal_model, emit=None):
    parts, size, finish, done, usage = [], 0, None, False, None
    buffered = published = complete_prefix = ""
    lines = upstream.aiter_lines()
    pending = None
    try:
        while not done:
            pending = asyncio.create_task(anext(lines))
            while not pending.done():
                await asyncio.wait({pending}, timeout=2)
                if response is not None and not pending.done():
                    await response.write(b": keep-alive\n\n")
            try:
                line = pending.result()
            except StopAsyncIteration:
                break
            if not line.startswith("data: "):
                continue
            raw = line[6:]
            if raw == "[DONE]":
                done = True
                break
            payload = json.loads(raw)
            usage = payload.get("usage") or usage
            for choice in payload.get("choices", []):
                finish = choice.get("finish_reason") or finish
                part = choice.get("delta", {}).get("content")
                if isinstance(part, str):
                    parts.append(part)
                    if emit and size < 16384:
                        buffered += part
                        # Normalize the full stable prefix, preserving whitespace between chunks.
                        boundaries = list(re.finditer(r"[。！？!?][”’]?", buffered))
                        if boundaries:
                            end = boundaries[-1].end()
                            complete_prefix += buffered[:end]
                            # A newline can split a provider name or a Markdown link.
                            prefix = present(complete_prefix, internal_model) if complete_prefix.count("[") == complete_prefix.count("]") else ""
                            buffered = buffered[end:]
                            if prefix.startswith(published) and prefix[len(published):].strip():
                                await emit(prefix[len(published):])
                                published = prefix
                    size += len(part.encode())
                    if size > 262144:
                        raise ValueError("Reply exceeds capacity")
        if not done or finish not in {"stop", "length"}:
            finish, answer = "error", "这次请求未完成，请稍后再试。"
        else:
            answer = present("".join(parts), internal_model)
    except (ValueError, httpx.HTTPError, KeyError, TypeError):
        finish, answer = "error", "这次请求未完成，请稍后再试。"
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)

    return answer, finish, done, usage


async def finish_stream(response, request_id, answer, finish, done, usage, trace, sent=""):
    chunk = {"id": "chatcmpl-" + request_id, "object": "chat.completion.chunk",
             "created": int(time.time()), "model": MODEL}
    remaining=answer[len(sent):] if answer.startswith(sent) else answer
    if sent and not answer.startswith(sent):
        remaining="这次回复未完整生成。" if finish=="error" else ""
        answer=sent+remaining
    if remaining:
        delta={"content":remaining}
        if not sent:
            delta["role"]="assistant"
        await response.write(event({**chunk, "choices":[{"index":0,"delta":delta,"finish_reason":None}]}))
        if not sent and remaining.strip():
            trace.write("first_content")
    await response.write(event({**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}))
    if usage:
        await response.write(event({**chunk, "choices": [], "usage": usage}))
    await response.write(event("[DONE]"))
    trace.write("platform_response", content=answer, finish_reason=finish, source_complete=done)
    await response.write_eof()
    trace.write("stream_finished")
    return finish == "stop"



# Limit independent requests to Hermes' native capacity. Never interleave the same conversation.
class Sessions:
    def __init__(self):
        self.active = set()
        self.capacity = 2

    def enter(self, session, automatic):
        keys = {session}
        if automatic:
            keys.add(None)
        if self.active.intersection(keys) or len(self.active - {None}) >= self.capacity:
            return None
        self.active.update(keys)
        return keys

    def leave(self, keys):
        self.active.difference_update(keys)


AUTO_WAIT_SECONDS = 10
AUTO_WAITERS = 2
TURN_TIMEOUT = 28
TIMEOUT_REPLY = "这次查询用时较长，未能确认结果，请稍后再试。"


async def watch_connection(request, task):
    # The HTTP library's read timeout restarts on keepalive. Bound the entire run as well.
    try:
        async with asyncio.timeout_at(request["turn_deadline"]):
            while not task.done():
                transport = request.transport
                if transport is None or transport.is_closing():
                    raise ConnectionResetError("terminal disconnected")
                await asyncio.wait({task}, timeout=0.25)
            return task.result()
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def relay(request, payload, headers, trace, request_id, settings):
    # Both public formats consume one cancellable native stream. Only framing differs.
    stream = payload["stream"]
    response = None
    sent = ""
    response_headers = {"X-Request-Id": request_id}

    async def emit(sentence):
        nonlocal sent
        if not sentence:
            return
        delta = {"content": sentence}
        if not sent:
            delta["role"] = "assistant"
        await response.write(event({"id": "chatcmpl-" + request_id, "object": "chat.completion.chunk",
                                    "created": int(time.time()), "model": MODEL,
                                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}))
        if not sent and sentence.strip():
            trace.write("first_content")
        sent += sentence

    async def read():
        nonlocal response
        client = request.app["hermes_client"]
        async with client.stream("POST", BACKEND + "/v1/chat/completions",
                                 json={**payload, "stream": True}, headers=headers) as upstream:
            actual = upstream.headers.get("X-Hermes-Session-Id")
            trace.write("hermes_response", status=upstream.status_code, session_id=actual)
            if upstream.status_code != 200:
                upstream.raise_for_status()
            if actual:
                response_headers["X-Hermes-Session-Id"] = actual
            if stream:
                response_headers.update({"Content-Type": "text/event-stream", "Cache-Control": "no-cache",
                                         "X-Accel-Buffering": "no"})
                response = web.StreamResponse(headers=response_headers)
                await response.prepare(request)
            return await voice_stream(response, upstream, settings.llm_model, emit if stream else None)

    try:
        answer, finish, done, usage = await watch_connection(request, asyncio.create_task(read()))
    except (TimeoutError, httpx.TimeoutException):
        trace.write("request_timeout", seconds=TURN_TIMEOUT)
        if response is None and stream:
            return error(TIMEOUT_REPLY, 504, "timeout", request_id), None
        answer, finish, done, usage = TIMEOUT_REPLY, "error", False, None
    except httpx.HTTPError as exc:
        busy = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429
        trace.write("request_error", error_type=type(exc).__name__)
        return error("服务忙，请稍后再试。" if busy else "这次请求未完成，请稍后再试。",
                     429 if busy else 502, "busy" if busy else "upstream_error", request_id), None
    if stream:
        success = await finish_stream(response, request_id, answer, finish, done, usage, trace, sent)
    else:
        if finish not in {"stop", "length"}:
            return error(answer, 504 if answer == TIMEOUT_REPLY else 502, "upstream_error", request_id), None
        body = {"id": "chatcmpl-" + request_id, "object": "chat.completion", "model": MODEL,
                "created": int(time.time()), "choices": [{"index": 0, "finish_reason": finish,
                "message": {"role": "assistant", "content": answer}}]}
        if usage:
            body["usage"] = usage
        trace.write("platform_response", content=answer, finish_reason=finish, source_complete=done)
        response = web.json_response(body, headers=response_headers)
        success = finish == "stop"
    return response, response_headers.get("X-Hermes-Session-Id") if success else None


def create_app(settings, terminal_digest, backend_key):
    if not re.fullmatch(r"[a-f0-9]{64}", terminal_digest) or not backend_key:
        raise ValueError("Missing terminal authentication configuration")
    app = web.Application(client_max_size=settings.max_request)
    terminal = TerminalSession(settings.state_dir)
    sessions = Sessions()
    # asyncio.Lock grants turns in arrival order. Only automatic terminal
    # requests wait. Explicit IDs retain their existing busy semantics.
    automatic_lane = asyncio.Lock()
    waiting = 0

    async def client_context(application):
        timeout = httpx.Timeout(110, connect=5)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            application["hermes_client"] = client
            yield

    app.cleanup_ctx.append(client_context)

    def authenticate(request):
        kind, _, credential = request.headers.get("Authorization", "").partition(" ")
        return kind == "Bearer" and hmac.compare_digest(hashlib.sha256(credential.encode()).hexdigest(), terminal_digest)

    async def health(request):
        try:
            status = (await request.app["hermes_client"].get(BACKEND + "/health", timeout=3)).status_code
        except httpx.HTTPError:
            status = 503
        return web.json_response({"status": "ok" if status == 200 else "unavailable", "service": "hermes-travel"},
                                 status=200 if status == 200 else 503)

    async def models(request):
        if not authenticate(request):
            return error("Invalid API key", 401, "invalid_api_key")
        return web.json_response({"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "travel"}]})

    async def completion(request):
        nonlocal waiting
        request_id = uuid4().hex
        if not authenticate(request):
            return error("Invalid API key", 401, "invalid_api_key", request_id)
        try:
            incoming, payload = validate(await request.json())
            outgoing_id, automatic = session_route(request)
        except (ValueError, TypeError):
            return error("请求格式或会话标识无效。", 400, "invalid_request", request_id)
        trace = Trace(settings, request_id)
        trace.secrets += (request.headers.get("Authorization", "").partition(" ")[2],)
        keys = None
        owns_lane = False
        clock = asyncio.get_running_loop().time
        started = clock()
        request["turn_deadline"] = started + TURN_TIMEOUT

        def busy(reason):
            trace.write("request_rejected", status=429, reason=reason)
            return error("当前有请求正在处理，请稍后再试。", 429, "busy", request_id)

        try:
            trace.write("request_received", automatic=automatic, stream=payload["stream"])
            if automatic:
                if waiting >= AUTO_WAITERS:
                    return busy("queue_full")
                waiting += 1
                try:
                    async with asyncio.timeout(AUTO_WAIT_SECONDS):
                        await automatic_lane.acquire()
                        owns_lane = True
                except TimeoutError:
                    return busy("queue_timeout")
                finally:
                    waiting -= 1
                if request.transport is None or request.transport.is_closing():
                    raise ConnectionResetError("terminal left queue")
                # The previous turn may have established, rotated or reset the ID.
                outgoing_id = outgoing_id or terminal.recent() or "terminal-" + uuid4().hex
                trace.write("admitted", wait_ms=round((clock() - started) * 1000))
            keys = sessions.enter(outgoing_id, automatic)
            if not keys:
                return busy("capacity_or_session")
            auth = {"Authorization": "Bearer " + backend_key}
            headers = {**auth, "X-Hermes-Session-Id": outgoing_id, "X-Hermes-Cancel-On-Disconnect": "1"}
            if automatic:
                # Hermes owns the history for the dedicated terminal.
                payload["messages"] = [payload["messages"][0], incoming[-1]]
            latest = incoming[-1]["content"]
            trace.write("platform_request", messages=incoming, forwarded_session_id=outgoing_id, automatic=automatic)
            trace.write("hermes_request", messages=payload["messages"], stream=True, terminal_stream=payload["stream"])
            response, actual_id = await relay(request, payload, headers, trace, request_id, settings)
            if automatic and actual_id:
                ended = isinstance(latest, str) and re.fullmatch(r"(?:结束本次对话|结束对话|清空本次会话)[。！!]*", latest)
                terminal.remember("terminal-" + uuid4().hex if ended else actual_id)
            return response
        except (ConnectionError, asyncio.CancelledError):
            if trace:
                trace.write("terminal_disconnected")
            raise
        finally:
            if keys:
                sessions.leave(keys)
            if owns_lane:
                automatic_lane.release()
            trace.close()

    app.router.add_get("/healthz", health)
    for path in ("/v1", "/v1/keepalive", "/v1/voice"):
        app.router.add_get(path + "/models", models)
        app.router.add_post(path + "/chat/completions", completion)
    return app


if __name__ == "__main__":
    load_dotenv(sys.argv[1])
    settings = Settings.load()
    backend_key = os.environ["HERMES_INTERNAL_KEY"]
    settings.proxy_keys = (backend_key,)
    web.run_app(create_app(settings, os.environ["TERMINAL_KEY_SHA256"], backend_key),
                host=os.getenv("HERMES_VOICE_BIND", "127.0.0.1"), port=8003, access_log=None,
                handle_signals=True, print=None)
