# Travel Voice Adapters · Hermes 语音终端

`codex/hermes-8003` 保存小德的语音网关、工具、Skill、策略插件、部署样例及必要补丁。2026-12-24 对照运行目录整理。适合在隔离环境复现和维护。这里没有生产密钥、真实会话、企业资料、设备点位、整套 Hermes 源码或供应商二进制包。

| 层 | 入口和职责 |
| --- | --- |
| 终端 | TLS 反向代理转给 [voice_gateway.py](voice_gateway.py)，处理鉴权、会话、SSE、取消和语音格式 |
| Hermes | 内部 API 仅监听回环 8642，Qwen 选择工具和组织回答。[SOUL.md](SOUL.md) 定义行为，[plugins](plugins) 实现工具和口播策略 |
| 旅行与地图 | [travel_mcp.py](travel_mcp.py) 从本地标准输入输出接入 Hermes，使用 [source/app](source/app) 和独立 FlyAI CLI，路线由 [amap_routes.py](amap_routes.py) 查询 |
| 联网 | DeepSeek 插件提供网页搜索和提取，新闻有专用证据选择和回退逻辑。销售记录不能代替实际起降记录 |
| 机器人 | [原生插件](plugins/robot-platform) 配合 [Skill](skills/robot-platform/SKILL.md)。公开版只配虚构模拟数据，平台地址不可用，无真实授权 |

网关提供 `POST /v1/chat/completions` 及 `/v1/voice`、`/v1/keepalive` 前缀，支持 JSON 和 SSE。终端用独立 Bearer 密钥，可显式传 `X-Hermes-Session-Id`、`session_id` 或 `X-Session-ID`。无标识时同一终端空闲 300 秒后新建会话。可传 `X-Hermes-New-Session: 1` 主动重置。多用户必须分别传会话标识。

## 本机离线回归

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -B -m unittest discover -v
```

测试仅需要本机回环端口。机器人用例禁止外连，模拟输入带“离线模拟：”前缀。测试用的地址、时间、地图点和报价不能充当线上数据。生产解释器为 Python 3.14.9，以上测试另用 Python 3.12 验证。

## 在干净环境中复现

1. 单独获取 [Hermes Agent v0.23.6](https://github.com/NousResearch/hermes-agent/tree/a6d60eda2aa6d0bf59189a79647ca8e35600a141)，锁定提交 `a6d60eda2aa6d0bf59189a79647ca8e35600a141`。在上游目录对本分支 [Hermes 补丁](patches/hermes-v0.23.6.patch) 先执行 `git apply --check <补丁绝对路径>`，再执行 `git apply <补丁绝对路径>`。修改涉及无工具文本提前流出、客户端断线取消及语音插件的单次工具回执复用。许可见 [MIT](patches/LICENSE.hermes)。升级时逐项复核。仅单工具、同轮已核对的语音回执可跳过再次生成，并沿用正常助手消息的保存流程。
2. 按 [部署样例](deploy) 的路径布局准备独立账号和目录。上游放在 `~/hermes-agent`，此分支放在 `~/hermes-8003/app`。建立指向已装 Hermes 和 MCP 依赖的解释器启动脚本 `~/hermes-8003/python`。在本分支运行 `python3 source/scripts/install_runtime.py` 校验并安装 [固定版本 CLI](source/docs/upstream/manifest.json)，配置可用的 Node 22+ 绝对路径。运行时无需独立的 8002 服务或其配置。
3. 新建私有 `HERMES_HOME=~/.hermes-flyai`，将 `skills/`、`plugins/` 和 `SOUL.md` 复制到该目录。将 [配置片段](deploy/config.example.yaml) 合并进生成的 `config.yaml`，替换模型地址。可用 [服务记忆样例](deploy/MEMORY.example.md) 初始化 `memories/MEMORY.md`。保留公共终端的记忆写入审批。
4. 另行安装 [deepseek-search-fetch](https://github.com/JasonSwindle/hermes-deepseek-search-fetch) 1.0.11。在插件目录验证并应用 [超时补丁](patches/deepseek-search-fetch-1.0.11.patch)。入口 `__init__.py` 的 SHA-256 变更前为 `5f8c9fb1c46a1ee873395816105bf38432b6b7c1349454b0a03253dfc4db7065`，变更后为 `d9d99a541157db64a1095fc09ae66b6d08e6922f47e7467f22851fc7e0901688`。
5. 在仓库外以 0600 权限配置私密文件。将 `deploy/profile.env.example` 合并到 `$HERMES_HOME/.env`，将 `amap.env.example` 另存为 `~/.config/xiaode/amap.env`。其余四份环境文件去掉 `.example` 后置于 `~/hermes-8003/config/`。为内部 API 单独生成随机密钥，`API_SERVER_KEY` 与 `HERMES_INTERNAL_KEY` 必须相同。另生成终端密钥，`TERMINAL_KEY_SHA256` 只填该明文无换行的 SHA-256 十六进制摘要。保持模型和工具凭据分离。
6. 校准 `places.json`、`knowledge/`、`source/app/knowledge/`、提示词及相关规则中的示例地点和企业介绍。使用自己的 TLS 证书和监听地址。检查两个 systemd 样例的用户名、隔离路径和解释器后先启动内部服务，再启动网关。只在隔离环境验证 `GET /healthz`、鉴权、会话、模拟工具和断流恢复。健康检查无法代替上游业务验收。

回退时恢复同一版本的分支、私有配置和上游环境。补丁可在原版本上用 `git apply --reverse --check` 核验。旧适配器分别位于 [main](https://github.com/LJ343/travel-voice-adapters/tree/main) 和 [codex/flyai](https://github.com/LJ343/travel-voice-adapters/tree/codex/flyai)。FlyAI 元数据来源和许可见 [清单](source/docs/upstream/manifest.json) 与 [许可](source/docs/upstream/LICENSE)。

## 连续输入和历史核对

- 无标识的自动终端会话按顺序运行。正在回答时最多另等两轮，等待上限 10 秒，包含在单轮 28 秒上限内。成功结束或主动新开后再解析下一轮会话。显式 ID 重入、队列满、等待超时及超过两个独立会话并发仍可返回 HTTP 429。切换旅客时调用方应主动新开或切换 ID。终端未发来的语音无法在网关恢复。
- 已鉴权且格式通过的请求会记录受理或拒绝状态。被拒绝时不记录原话。SSE 的 first_content 和 stream_finished 分别标记首次正文写入与写流结束，不代表设备播放。复盘需关联同轮工具记录并核对终端。
- 航班 comparison 提供筛选后候选总数、直达数、到达城市及最多十条核对数据，优先包含本次有报价中最低及耗时最短的行程。保留时刻、价格和跨日信息，缺价不参与比价。仅限省级目的地扩展城市，具体机场仍严格筛选。ai_search 沿用 15 秒单次上限，受更短的工具配置和整轮剩余时间约束。超时只表示未能确认，不能当作没有结果。
- [省市表](province_cities.json) 随 voice_rules.py 一起使用，取自 [Administrative-divisions-of-China 的 pc.json](https://github.com/modood/Administrative-divisions-of-China/blob/master/dist/pc.json)（[WTFPL](https://github.com/modood/Administrative-divisions-of-China/blob/master/LICENSE)）。仅覆盖表中省和自治区列出的城市，省市同名时用完整省名。后续更新行政区划时重新核对。
- 修改后运行整套离线回归。除目标场景外保留会话边界、并发、取消、流式和非流式、天气、新闻、地图、酒店、出行比较、机器人离线模拟等检查。模型回放应分别报告首段有效正文和完整耗时，注明工具数据来源及长尾。

### 机器人执行开关

原生工具使用私有 `HERMES_HOME/robot-native.json`，权限 0600。默认禁止写入，只有明确设置布尔值 `writes_enabled=true` 并已获平台授权才开放真实调度。公共入口使用服务账号已有的设备与动作权限，请按现场范围配置账号。要停用后续写请求，将开关改回 false，已受理任务仍须另外核对状态。不要把配置、点位、凭据、任务记录或运行日志提交到仓库。

可选的 `intent_parser` 使用同一私有配置中的 `endpoint`、`model` 和 `key_env`（凭据环境变量名），供 Skill 解析复杂原话。既有参数校验和预检仍然生效。带“离线模拟：”前缀或存在 `.robot-simulation-only` 的隔离目录使用模拟数据。自动化测试禁止连接真实机器人平台。
