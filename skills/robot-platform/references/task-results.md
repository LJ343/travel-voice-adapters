# 任务结果、控制和恢复

查询是当前保存的快照，不保证每次采样设备，也不提供外部任务历史列表。

## 机器人查询的含义

`onlineStatus` 是通信状态，`managementStatus` 是登记/启用状态，`workStatus` 是工作/模式状态，不能互相替代。ONLINE 不等于空闲；STALE 当前约 15 秒无更新、OFFLINE 约 45 秒且有扫描间隔，不作为实时性 SLA。DISABLED 不接受新任务或 RETRY，MANUAL 不接受新任务或 RETRY；`currentTaskId=null` 也不能证明空闲。

电量为 0—100 百分比，null 未知。位置是运营地图宽高百分比，不是米或经纬度；左上原点，x 向右、y 向下。yaw 为度，+X 为 0，顺时针，范围 [0,360)，null 表示朝向未知，不补为0。离线可保留旧位置，不能标为当前实测位置。

HTTP 机器人列表、详情及 MQTT 位置消息可返回 `mapId`、`mapVersion`、`positionUpdatedAt`。缺失或 null 时保留未知，不从设备名称猜地图或版本。绘点须取得与地图标识、版本相符的配套底图并确认校准；未知、不匹配或未校准时只报告已取得的位置记录及限制，不声称已在底图正确定位。室内外坐标不可混画，也不能把归一化坐标当成路线规划或清扫创建参数。

`positionUpdatedAt` 为位置快照更新时间，用于判断位置新鲜度；`lastSeenAt` 为最近设备信息接收时间，MQTT `receivedTime` 为消息接收时间，`updatedAt` 为任务快照变化时间，`refreshedAt` 为目录快照时间。均按 UTC ISO 8601 解析，可含小数秒，含义不能混用。设备在线或收到新消息不代表位置刚更新；重复位置快照不证明移动。位置或其更新时间缺失时说明无法确认当前位置；不按固定长度截取时间。

## 状态判断

| 任务状态 | 处理 |
|---|---|
| CREATED | 已受理；未证明开始执行。 |
| DISPATCHING | 调度中；未证明开始执行。 |
| DISPATCHED | 已下发；未证明设备已接受或开始执行。 |
| ACCEPTED | 设备已接受；未证明开始执行。 |
| EXECUTING | 执行中；未完成。 |
| PAUSED | 已暂停；未完成。 |
| CANCELLING | 取消中；不是已取消。 |
| COMPLETED | 平台任务已完成；配送仍须检查待取货确认，独立舱门指令不证明物理门状态。 |
| CANCELLED | 已取消。 |
| DISPATCH_FAILED | 下发失败；重试看 allowedActions 和现场。 |
| REJECTED | 已拒绝；重试看 allowedActions 和现场。 |
| TIMEOUT | 超时；不证明物理动作停止。 |
| FAILED | 失败；可能已完成部分动作，重试看 allowedActions 和现场。 |
| UNKNOWN 或未认识的新值 | 结果未确认，补查并联系现场，不映射成功或安全停止。 |

不要求所有中间状态均出现。progress 0—100 不保证连续，执行中为 0 可正常；100、坐标或 completedAt 不能替代 COMPLETED。null 的 resultCode/resultMessage 不能单独判成功。

回复格式及朗读边界按 [reply-format.md](reply-format.md) 执行：正式提交后该轮的执行报告保留标题与九字段；独立查询已有任务或控制命令时，用中文标题和业务结果，不附默认编号、来源和时间尾注。上表是任务状态，不是设备状态或控制命令状态；客户端确定未发送的 NOT_SUBMITTED 也不是平台任务枚举。

任务 `request.complete=false` 不可重构创建请求。即使 complete=true，站点仍需按当前目录核对；`targetPointName`、设备动作摘要等只读展示字段不是创建参数。复合 AGV_JOB 的 `request.parameters.actions` 是已定义的抓取参数数组，与响应其他位置的动作摘要区分；request 不含创建 commandId。`steps` 或 `actions` 参数是定义，`attemptHistory` 是先前尝试记录，不能据此补造单步实际结果。

## 控制

控制需要 CONTROL 权限、设备授权且任务由当前接入方创建。以本次详情 `allowedActions` 为准；提交时竞态仍可能冲突。正式控制使用 `control --execute`，仅预检使用 `--dry-run`。

| 动作 | 契约边界 |
|---|---|
| PAUSE | 仅 TRAY_TRANSFER 的 EXECUTING。 |
| RESUME | 仅 TRAY_TRANSFER 的 PAUSED。 |
| CANCEL | CREATED、DISPATCHED、ACCEPTED、EXECUTING、PAUSED、TIMEOUT 中，还需类型能力；DISPATCHING/CANCELLING 不接受。 |
| RETRY | DISPATCH_FAILED、REJECTED、TIMEOUT、FAILED 中，设备启用、在线、非 MANUAL 且类型支持，仍看 allowedActions。 |

已登记控制规则的非球形任务排队 CREATED 时可取消。已下发后 CALL、复合 AGV_ORDER、CLEANING 执行方案可取消；TRAY_TRANSFER 可暂停/恢复，不提供已下发取消；其他 CLEANING 动作、转运及复合 AGV_JOB、DELIVERY、RECHARGE 不提供已下发取消、暂停或恢复。CLEANING 不开放 PAUSE/RESUME，不能把清扫方案的取消能力套到其余清洁动作；始终读取当前任务 allowedActions。设备停用阻止新任务与 RETRY，不自动取消正在执行的任务。

控制命令状态独立于任务：CREATED/PROCESSING 等待；ACCEPTED/REJECTED 是命令结果。CANCEL ACCEPTED 后须看任务 CANCELLED，也可能竞态正常 COMPLETED；PAUSE/RESUME 看 PAUSED/EXECUTING；RETRY ACCEPTED 只表示新尝试进入等待。查询不提供 reason 或详细失败原因。

RETRY 保留 taskId 并增加 attemptNumber，归零本次进度、重做原完整参数。转运 AGV_JOB 重做完整 steps，复合 AGV_JOB 重做完整 actions，复合 AGV_ORDER 重做抓取及转运参数；已完成的物理动作可能再次发生，不从失败步骤继续，也不跳过已完成项或修改参数。即使 allowedActions 返回 RETRY，也应先核实现场已完成动作、负载和货物状态；部分完成后的盘点与恢复按现场流程处理。绝不自动循环 RETRY 或用它表示抓取次数。

复合 AGV_JOB 的 actions 按顺序定义多个抓取要求，重复站点不合并，所有项共用一个 platformTaskId。CREATED 只表示受理，COMPLETED 表示整项任务完成；接口不提供每项独立完成状态或可直接推算的实际完成框数，不按 actions 定义或 progress 声称某项已经完成。

## 配送设备的交接与舱门

type=DELIVERY 的 CALL、DELIVERY、DOOR_OPEN、DOOR_CLOSE 不支持 RETRY，配送不支持 PAUSE/RESUME；CALL 的取消也须以最新 allowedActions 为准。以下四个动作仅用于当前接入方创建的配送任务，还需 CONTROL 权限、设备授权、在线、启用及非 MANUAL：

| 控制 action | 含义 |
|---|---|
| OPEN_LOADING | 开舱上货。 |
| CONFIRM_LOADING | 确认上货并推进配送。 |
| OPEN_UNLOADING | 开舱取货。 |
| CONFIRM_UNLOADING | 确认取货。 |

“打开舱门放东西”执行独立开舱；“开舱上货”“开舱取货”操作原配送单。“货已经放好了”“东西已经取了”按原单阶段确认。配送设备的 CALL 到点后自动返回充电桩；移动期间不能独立开舱。独立开舱先查设备工作状态与可核实的当前任务，无法确认已停稳时答复本轮未下发。

每次操作前重新读取任务与 allowedActions，不按固定时长或旧状态推断下一动作。配送即使为 COMPLETED，只要仍有 CONFIRM_UNLOADING，仍须明确提示取货未确认；工具结果保留原 status，另用 HANDOFF_PENDING/handoffPending 描述交接尚未结束，不伪造任务状态。

DOOR_OPEN/DOOR_CLOSE 是空参数创建任务，不是上述控制 action。指令 COMPLETED 不证明实际门已关好，也不替代上货或取货确认。控制 ACCEPTED 只表示已受理，后续交接状态以新任务详情为准。

## 幂等与错误

同接入方的 commandId 跨创建、控制、任务和动作全局不可复用给新意图。同键同接口对象同体重放返回原受理快照；改内容返回 409 IDEMPOTENCY_CONFLICT。对象键顺序无影响，数组、字符串、省略与显式默认值保持不变。

发送前将operationId、commandId、接口对象和完整请求落盘。同请求标识改参数会拒绝；已受理的重复请求返回原记录。响应丢失或结果保存失败时保持UNKNOWN，只能同operationId、同commandId、同原请求恢复；恢复请求403或409也不能证明首次请求未受理。取回ID后查当前任务。控制可凭已有taskId和控制commandId查命令；不能用创建commandId查控制结果。预检不发送POST。

按 HTTP 状态及 code 分类，不按中文 message 分支：400 修参数；401 核凭证；403 核授权及任务归属；404 核 ID 和刷新目录；409 状态冲突时刷新 allowedActions，幂等冲突时恢复原请求；422 按停用、不可用或不支持处理。5xx/查询超时可有限退避；网关可能非 JSON。429 降频，不能假定总有 Retry-After。

优先 MQTT，首次/重连补查，必要时在途任务 2—5 秒补查，成功和取消停止常规轮询。建议连接 5 秒、总超时 30 秒、临时查询失败按 1/2/4/8 秒退避并限次数；这些是客户端建议，不是容量或完成时限 SLA。
