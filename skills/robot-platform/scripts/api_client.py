"""Fixed REST transport for the robot platform; Python standard library only."""
import json
import os
import random
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

BASE_URL = "https://robot.example.invalid"
DEFAULT_CONFIG = Path(os.getenv("ROBOT_PLATFORM_CLI_CONFIG",
                               str(Path.home() / "hermes-8003/config/robot-cli.json")))
# Formal task execution is enabled; individual requests still require --execute.
READ_ONLY_DEPLOYMENT = False
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class RobotError(Exception):
    def __init__(self, code, message, **context):
        super().__init__(message)
        self.code, self.message, self.context = code, message, context

    def as_dict(self):
        return {"code": self.code, "message": self.message, **self.context}


def load_config(path=DEFAULT_CONFIG):
    config = {"base_url": BASE_URL, "token": "", "writes_enabled": False,
              "timeout_seconds": 30, "get_retries": 2}
    path = Path(path)
    if path.exists():
        if os.name == "posix" and path.stat().st_mode & 0o077:
            raise RobotError("CONFIG_PERMISSIONS", "凭证文件权限必须为 600 或更严格。")
        try:
            supplied = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            raise RobotError("CONFIG_INVALID", "凭证文件不是可读取的 JSON。")
        if not isinstance(supplied, dict):
            raise RobotError("CONFIG_INVALID", "凭证配置必须是 JSON 对象。")
        config.update(supplied)
    config["token"] = os.environ.get("ROBOT_PLATFORM_TOKEN") or config.get("token", "")
    return config


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ApiClient:
    def __init__(self, config, opener=None, sleep=time.sleep, observer=None):
        self.config = config
        self.base_url = config.get("base_url", BASE_URL).rstrip("/")
        if self.base_url != BASE_URL:
            raise RobotError("BASE_URL_INVALID", "只允许已配置的 HTTPS 平台地址。")
        self.token = config.get("token", "")
        if not isinstance(self.token, str) or any(c in self.token for c in "\r\n"):
            raise RobotError("TOKEN_INVALID", "平台 Token 格式无效。")
        timeout = config.get("timeout_seconds", 30)
        retries = config.get("get_retries", 2)
        if type(timeout) not in (int, float) or not 1 <= timeout <= 60:
            raise RobotError("CONFIG_INVALID", "timeout_seconds 应介于 1 和 60 秒。")
        if type(retries) is not int or not 0 <= retries <= 2:
            raise RobotError("CONFIG_INVALID", "get_retries 应为 0、1 或 2。")
        self.timeout, self.retries = timeout, retries
        self.opener = opener or urllib.request.build_opener(NoRedirect())
        self.sleep = sleep
        self.observer = observer

    def observe(self, stage, **fields):
        if self.observer:
            self.observer(stage, **fields)

    def assert_write_allowed(self):
        if READ_ONLY_DEPLOYMENT or self.config.get("writes_enabled") is not True:
            raise RobotError("WRITES_DISABLED", "当前配置未启用任务执行，未发送 POST。")

    def request(self, method, path, payload=None, query=None):
        method = method.upper()
        if method == "POST":
            self.assert_write_allowed()
        elif method != "GET":
            raise RobotError("METHOD_NOT_ALLOWED", "客户端仅实现 GET 与 POST。")
        if not path.startswith("/api/v1/external/") or "?" in path or "#" in path:
            raise RobotError("PATH_INVALID", "接口路径不在固定业务范围内。")
        if not self.token:
            raise RobotError("MISSING_TOKEN", "尚未配置机器人平台 Bearer Token，未发出网络请求。")
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {"Authorization": "Bearer " + self.token, "Accept": "application/json",
                   "X-Request-Id": str(uuid.uuid4())}
        body = None
        if method == "POST":
            if not isinstance(payload, dict) or not payload.get("commandId"):
                raise RobotError("COMMAND_ID_REQUIRED", "写操作必须具有持久化的 commandId。")
            headers.update({"Content-Type": "application/json", "Idempotency-Key": payload["commandId"],
                            "X-Trace-Id": str(uuid.uuid4())})
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        attempts = self.retries + 1 if method == "GET" else 1
        for attempt in range(attempts):
            req = urllib.request.Request(url, data=body, headers=headers, method=method)
            evidence = {"method": method, "path": path, "attempt": attempt + 1,
                        "upstream_request_id": headers["X-Request-Id"]}
            try:
                self.observe("robot_tool_request", **evidence, query=query, parameters=payload)
                with self.opener.open(req, timeout=self.timeout) as response:
                    raw = response.read(MAX_RESPONSE_BYTES + 1)
                    status = response.status
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise RobotError("RESPONSE_TOO_LARGE", "平台响应超过客户端大小限制。", status=status)
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    self.observe("robot_tool_response", **evidence, status=status, invalid_json=True)
                    raise RobotError("INVALID_RESPONSE", "平台响应不是有效 JSON。", status=status)
                self.observe("robot_tool_response", **evidence, status=status, data=data)
                expected_status = 200 if method == 'GET' else 202
                if status != expected_status:
                    raise RobotError("INVALID_RESPONSE", "平台成功状态不符合接口契约。", status=status)
                return data
            except urllib.error.HTTPError as exc:
                # POST is never retried automatically, including ambiguous HTTP 5xx.
                if method == "GET" and exc.code in (429, 500, 502, 503, 504) and attempt + 1 < attempts:
                    self.observe("robot_tool_response", **evidence, status=exc.code, retrying=True)
                    exc.close()
                    self.sleep(2 ** attempt + random.uniform(0, 0.2))
                    continue
                try:
                    detail = json.loads(exc.read(MAX_RESPONSE_BYTES).decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    detail = {}
                finally:
                    exc.close()
                if not isinstance(detail, dict): detail = {}
                self.observe("robot_tool_response", **evidence, status=exc.code, data=detail)
                def safe_text(value, fallback=None, limit=500):
                    if not isinstance(value, str): return fallback
                    return value.replace(self.token, "[REDACTED]")[:limit]
                raise RobotError(safe_text(detail.get("code"), "HTTP_ERROR", 128),
                                 safe_text(detail.get("message"), "平台请求失败。"), status=exc.code,
                                 source='platform_http' if isinstance(detail.get('code'), str) and detail['code'] else 'http_transport',
                                 requestId=safe_text(detail.get("requestId"), limit=256),
                                 traceId=safe_text(detail.get("traceId"), limit=256))
            except (urllib.error.URLError, TimeoutError, socket.timeout, OSError):
                self.observe("robot_tool_response", **evidence, network_error=True,
                             retrying=attempt + 1 < attempts)
                if attempt + 1 < attempts:
                    self.sleep(2 ** attempt + random.uniform(0, 0.2))
                    continue
                raise RobotError("NETWORK_ERROR", "网络请求失败；写操作的受理结果可能未知。")


def segment(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise RobotError("ID_INVALID", "ID 必须是非空字符串且不超过 256 字符。")
    return urllib.parse.quote(value, safe="")


class Platform:
    def __init__(self, client): self.client = client

    def list_robots(self):
        data = self.client.request("GET", "/api/v1/external/robots")
        if not isinstance(data, list): raise RobotError("INVALID_RESPONSE", "机器人列表应为 JSON 数组。")
        return data

    def robot(self, robot_id):
        data = self.client.request("GET", "/api/v1/external/robots/" + segment(robot_id))
        if not isinstance(data, dict) or data.get("id") != robot_id:
            raise RobotError("INVALID_RESPONSE", "机器人响应缺少匹配的 id。")
        return data

    def options(self, robot_id, task_type, action=None):
        if not isinstance(task_type, str) or not task_type.strip():
            raise RobotError('PARAMETERS_INVALID', 'taskType 必须为非空字符串。')
        task_type = task_type.strip().upper()
        query = {'taskType': task_type}
        if action is not None:
            if task_type != 'CLEANING' or not isinstance(action, str) or not action.strip():
                raise RobotError('PARAMETERS_INVALID', 'action 只能用于 CLEANING 且必须为非空字符串。')
            query['action'] = action.strip().upper()
        data = self.client.request("GET", "/api/v1/external/robots/" + segment(robot_id) + "/task-options",
                                   query=query)
        if (not isinstance(data, dict) or data.get("robotId") != robot_id
                or data.get("taskType") != task_type or not isinstance(data.get("options"), list)):
            raise RobotError("INVALID_RESPONSE", "任务选项响应的机器人、类型或 options 字段无效。")
        return data

    def task(self, task_id):
        data = self.client.request("GET", "/api/v1/external/tasks/" + segment(task_id))
        if not isinstance(data, dict) or data.get("platformTaskId") != task_id:
            raise RobotError("INVALID_RESPONSE", "任务响应缺少匹配的 platformTaskId。")
        return data

    def command(self, task_id, command_id):
        data = self.client.request("GET", "/api/v1/external/tasks/" + segment(task_id)
                                   + "/commands/" + segment(command_id))
        if not isinstance(data, dict) or data.get('platformTaskId') != task_id or data.get('commandId') != command_id:
            raise RobotError('INVALID_RESPONSE', '控制命令响应的 platformTaskId 或 commandId 不匹配。')
        return data

    def create(self, payload):
        return self.client.request("POST", "/api/v1/external/tasks", payload=payload)

    def control(self, task_id, payload):
        return self.client.request("POST", "/api/v1/external/tasks/" + segment(task_id) + "/commands", payload=payload)
