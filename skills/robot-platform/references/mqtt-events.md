# MQTT 消息与读取

REST `mqtt-event --file FILE --topic TOPIC` 只解析本地 JSON，不代表实时消息；独立 `scripts/mqtt_cli.py` 用于有界只读订阅。MQTT 不提供发布 JSON 创建或控制任务的协议；不把账号发布权限当业务指令协议。

## 订阅规则

平台为 `mqtt.example.invalid:1883`，MQTT 3.1.1 普通 TCP，不用 TLS 或 WebSocket。HTTP apiToken 和 MQTT 账号独立，由安全配置提供，不写入 Skill。每在线实例 Client ID 唯一；建议订阅 QoS 1，平台不提供 retain 快照。

实时订阅使用 Hermes 8003 专用解释器，依赖 `paho-mqtt` 2.x。将 `requirements-mqtt.txt` 安装到 8003 专用环境。

```sh
~/hermes-8003/python scripts/mqtt_cli.py --config /path/to/private/robot-cli.json --duration 30 --max-events 100
```

命令行默认读取 `~/hermes-8003/config/robot-cli.json`。也可用 `--config FILE` 指定专用凭证文件，其 `mqtt` 对象包含 host、port、username、password。8003 接入层从对应应用配置读取此对象。凭据文件使用权限 `0600`。当前 host 为 `mqtt.example.invalid`、port 为 1883，MQTT 使用独立用户名和密码。

客户端只 SUBSCRIBE、不发布，订阅前读取 HTTP 授权设备范围并按 robotId 过滤。每次连接补查一次机器人 HTTP 快照，在途任务仍需单独 `task` 补查。设置有限时长和事件量：duration 最大 300 秒，max-events 最大 1000，最多初次连接及三次重连；不将此命令作为无人值守无限监听。duration 是订阅循环预算，退出可额外耗用有限连接超时。

| Topic | 内容 |
|---|---|
| `robot-platform/external/v1/robots/{robotId}/state` | ROBOT_STATE_CHANGED、ROBOT_DELETED |
| `robot-platform/external/v1/robots/{robotId}/position` | 位置变化，读取 position、mapId、mapVersion、positionUpdatedAt；未提供字段保留未知 |
| `robot-platform/external/v1/robots/{robotId}/tasks` | 任务及控制命令变化 |
| `robot-platform/external/v1/robots/{robotId}/alarms` | 告警变化 |
| `robot-platform/external/v1/tasks/{platformTaskId}/events` | 单任务及命令变化 |
| `/robot-platform/external/v1/events` | 统一设备事件流，注意首斜杠 |

`robot-platform/external/v1/#` 不匹配带首斜杠的统一流。按业务设备范围过滤 MQTT，权限范围不等同于 HTTP 授权。任务主题可在已有 robotId、尚无 taskId 时订阅；MQTT客户端只接收，正式任务下发使用REST固定客户端。

## 事件读取

信封含 eventId、eventType、schemaVersion（当前 1.0）、robotId（可 null）、deviceTime（可 null）、receivedTime、traceId、data。data 必须按 eventType 读取，兼容新增字段；统一流的增量载荷不是完整快照。

- 状态快照不带 supportedTaskTypes，能力用 HTTP 查询。position 使用配套地图归一化百分比，mapId/mapVersion 用于配图，不是任务目录版本。室外设备使用原标准主题，不另连厂家私有 MQTT；室内外坐标不可混画，底图标识、版本和校准须与位置记录一致，规则见 [task-results.md](task-results.md)。yaw=null 表示朝向未知，不补成0。
- 位置新鲜度读取 data.positionUpdatedAt，不用 lastSeenAt 或信封 receivedTime 替代。收到新消息、设备仍在线或重复坐标不能证明位置刚更新或设备移动；缺少位置更新时间时说明无法确认当前位置。HTTP 列表和详情也可返回地图与位置更新时间，新增字段保留原值。
- TASK_STATUS_CHANGED 读取平台 taskId、status、progress、结果及时间；未知状态不作成功。TASK_COMMAND_CHANGED 读取 taskId、robotId、commandId、action、status、createdAt、completedAt，其含义同控制命令查询。
- ALARM_CHANGED 读取 alarmId、关联机器人/任务、title、severity、status 和发生/确认/恢复时间。可为空的关联和时间不补造；在线消息不能自动证明告警恢复。severity/status 枚举未给出时保留原值，默认回复说明告警等级或状态含义待确认，不猜已恢复；用户明确索要详情时再提供原始代码。
- ROBOT_DELETED 和统一增量事件未给具体 data 契约的部分保留原值，不能一律覆盖完整快照；需要业务解析再按 [N02](contract-questions.md) 获取说明。

eventId 用于跨 Topic 及重复投递去重，不是 taskId/commandId。消息可能重复、延迟、乱序；QoS 1 不是业务恰好一次。不同 eventId 也不必代表不同物理动作。未知事件保留并标识未解释，不推导执行结果。

无 retain 或事件历史重放。连接后先订阅、再查询当前机器人与关注任务，合并后续消息；重连再次通过 HTTP 补查当前机器人地图、位置和关注任务快照，不假定补齐断线全部消息。关键结果或能力不确定时以授权 HTTP 补查。有界订阅的去重只在该次运行内生效，不能冒充长期事件存储或完整历史。

用户回复按 [reply-format.md](reply-format.md) 的非执行格式，用中文说明实际变化或本次未收到新事件，不直接输出事件JSON、技术信封、来源和时间尾注。由正式执行该轮持续跟踪的任务结果仍用执行格式。
