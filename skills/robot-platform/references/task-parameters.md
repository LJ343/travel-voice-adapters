# 任务参数

能力、目标和状态由当前 GET 查询确定。参数校验规则在同目录 `task-schemas.json`，未知字段不得自行添加。

## 逐台选择任务与中文说明

机器人 ID 从当前授权列表获取，再按设备实际公布的能力查询目录；查询不限制类别，执行只使用该类别已登记的契约。

| 机器人 | taskType 的中文说明 | action/参数在哪里看 |
|---|---|---|
| 室内清扫 CC1 | `CLEANING` 清洁指令 | 下文 CLEANING 六分支；充电是 CHARGE。 |
| 室外清洁 MT1 Max | `CLEANING` 清洁指令 | 同一分支契约，各目录查询本设备。 |
| 行李 T300 | `CALL` 呼叫机器人；`DELIVERY` 配送任务；`TRAY_TRANSFER` 顶升任务；`RECHARGE` 一键回充 | 下文行李参数表，充电不传 CLEANING action。 |
| 配送设备 DELIVERY | CALL 召唤到点；DELIVERY 远程或现场装货配送；DOOR_OPEN/DOOR_CLOSE 开关舱门 | 下文配送设备；不能套用行李 DELIVERY 的 targetPointId。 |
| 转运 | `AGV_JOB` 转运行李框 | steps 使用本设备站点 ID 和 MOVE/PICKUP/DROPOFF。 |
| 复合 | `AGV_ORDER` 抓取并转运行李框；`AGV_JOB` 仅抓取行李框 | 两类分别读取本设备目录和参数规则；不得使用转运机器人的 steps 规则。 |

顺序为：先机器人 → supportedTaskTypes → taskType → CLEANING action → 对应目录 → parameters。robotId 取当前 REST 列表 id。界面中文标签可以对应展示，网页数字操作码不能替代外部字符串 action/operation；目标取对应目录的 id。

**`AGV_JOB` 必须结合机器人类别解释：转运 TRAY_TRANSPORT 是转运行李框，复合 COMPOSITE 是仅抓取行李框。相同 taskType 不代表参数结构相同。**

**充电查询优先 `charging --robot-id ID`：清扫 → CLEANING/CHARGE，行李 → RECHARGE。没有 RECHARGE 不等于清扫不能充电。** 同时公布两种路径需澄清；未公布已知路径只说明外部未声明，不推断物理能力。空 options 只说明本范围未列目标选项，不证明不支持、内部编排或现场可执行。

## 公共请求

`parameters` 必须为对象，不能为空值、数组或字符串。创建顶层只发送 `commandId`、`name`、`robotId`、`taskType`、`priority`、`parameters`。`commandId`、`robotId` 非空且最多 128 字符；`name` 非空且最多 200 字符；`taskType` 非空且最多 64 字符。`priority` 为 0—100 的 JSON 整数，省略或 null 时平台使用 50；它不改变先后排队顺序，也不抢占。

所有 ID 保持字符串，包括 19 位 `programId`。名称仅用于展示，不定义动作、数量或路线。创建与控制使用不同的新 `commandId`，`Idempotency-Key` 必须与正文完全相同。`X-Request-Id`、`X-Trace-Id` 可选且不是幂等键。

## 行李机器人

| taskType / 中文说明 | parameters | 目标来源与边界 |
|---|---|---|
| `CALL` 呼叫机器人 | `{"targetPointId":"ID"}` | 当前 CALL 目录；仅前往目标，不含装卸参数。 |
| `DELIVERY` 配送任务 | `{"targetPointId":"ID"}` | 当前 DELIVERY 目录；配送流程，控制能力不同于 CALL。 |
| `TRAY_TRANSFER` 顶升任务 | `{"pickupPointId":"ID1","destinationPointId":"ID2"}` | 当前 TRAY_TRANSFER 目录；从取货点到送达点的顶升搬运流程。 |
| `RECHARGE` 一键回充 | `{}` | 使用已配置充电位置，不传目标或电量；`options=[]` 正常，不验证实际站点。 |

点位必须非空。取送两点没有统一相异校验，但须采用现场可执行组合。目录不说明是否允许取卸或工装是否合适；接口没有装卸、交接确认入口。现场确认通过设备界面或已约定流程完成；`RESUME` 只用于继续 PAUSED 的 TRAY_TRANSFER。

## 配送设备：DELIVERY 类别

先由实际 robot.type=DELIVERY 选择契约，再核对 supportedTaskTypes。相同 DELIVERY 任务代码在行李设备与配送设备上参数不同，不通过名称或参数形状猜类别。

| taskType / 模式 | 必填 parameters | 目录来源 |
|---|---|---|
| CALL 召唤到点 | targetPointId | 本设备 CALL 目录。 |
| DELIVERY / REMOTE 远程配送 | pickupPointId、destinationPointId | 上货点和取货点取本设备 DELIVERY 目录。可选 loadingCode、unloadingCode。 |
| DELIVERY / ONSITE 现场装货 | deliveryMode="ONSITE"、destinationPointId | 取货点取本设备 DELIVERY 目录。可选 unloadingCode。 |
| DOOR_OPEN / DOOR_CLOSE 独立开关舱门 | 空对象 `{}` | 不需要点位，options=[] 正常。 |

deliveryMode 省略时为 REMOTE。提供时使用大写模式名。loadingCode 是上货人手机号，unloadingCode 是取货人手机号。用户未提供时，由客户端按平台网页格式发送空字符串。提供号码时按角色填写符合 `^1[3-9][0-9]{9}$` 的字符串。

ONSITE 禁止 pickupPointId、loadingCode，两种配送模式均禁止 targetPointId。CALL 只接收 targetPointId，独立舱门任务使用空参数。点位缺失时只追问必要点位，日常回复隐藏号码。

已有配送任务的 OPEN_LOADING、CONFIRM_LOADING、OPEN_UNLOADING、CONFIRM_UNLOADING 是控制动作，按最新 allowedActions 执行，不创建新的舱门任务来替代交接。配送 COMPLETED 后仍可能需要 CONFIRM_UNLOADING；独立开关门完成不证明人工交接或物理门状态。详见 task-results.md。

## 清扫机器人：CLEANING 六分支

`CLEANING` 对应“清洁指令”这个任务类别，包含下面六种操作，不仅指清扫。中文“清扫/执行清洁方案”对应 EXECUTE_PROGRAM；“充电”对应 CHARGE。用户无需说英文，构造接口参数时才使用这些代码。

`parameters.action` 缺省为 `EXECUTE_PROGRAM`；提供时必须非空字符串，忽略首尾空白及大小写，`charge` 等价于 `CHARGE`。null 和空串不等于省略。各分支互斥，不能混传字段。

| external action | 当前网页标签（仅用于对应展示） | 允许参数 | 如何取得 ID |
|---|---|---|---|
| `EXECUTE_PROGRAM` | 清扫任务（UI 3） | 必填 `programId`；`action` 可省略 | 本设备 CLEANING 默认目录中的清洁方案。 |
| `CHARGE` | 充电任务（UI 1） | 必填 `action`；可选 `targetPointId` | 不填目标使用默认充电站；指定站 ID 由现场交付，目录为空。 |
| `SUPPLY` | 补给任务（网页标签“充电+换水”，UI 4） | 必填 `action`；可选 `targetPointId` | 不填目标使用默认补给站；指定站 ID 由现场交付，目录为空；实际补给内容由设备及现场配置确定。 |
| `RETURN_HOME` | 一键返航（UI 5） | 只传 `action` | 使用默认返航位置。 |
| `RETURN_TO_POINT` | 返回返航点（UI 6） | 必填 `action`、`targetPointId` | 本设备 `options --task-type CLEANING --action RETURN_TO_POINT` 的返航点。 |
| `START_SCHEDULE` | 控制定时任务（UI 10） | 必填 `action`、`scheduleId` | external 只启动已有计划；现场提供 ID，不查询、创建或修改计划。 |

`{"programId":"ID"}` 是执行清扫方案，`{"action":"charge"}` 是充电；`{}` 缺 programId，`{"action":"CHARGE","programId":"ID"}` 混分支，均不合法。一次请求只执行一个字符串 programId，不接受方案数组；执行整个已配置内容，不添加区域、次数、策略、坐标或方案版本参数。清扫充电使用 `CLEANING/CHARGE`，不替换成行李机器人的 `RECHARGE`。

清扫方案和返航点每次按机器人和 action 查询。RETURN_TO_POINT 目录中的返航点不能直接代替 CHARGE 目标，即使名称含“充电”；CHARGE 的空选项也不证明当前现场已可执行。

室外清扫沿用以上六分支，方案和返航点名称、ID由本设备目录发现，不跨设备借用。中文“先清扫北侧，再清扫南侧”等顺序要求，须待前一任务真实状态为 COMPLETED 后再创建后一项；提交先后和预计时长不保证完成顺序。不能把两方案同时提交后声称已经编排顺序，跨轮继续执行须有实际任务跟踪机制。

CHARGE、SUPPLY、RETURN_HOME、START_SCHEDULE 均以现场已配置并可用为前提。空目录只说明未列选项，不证明不支持或已经验收；现场配置未知时说明具体缺项，不以真实动作探测。SUPPLY 不仅凭通用网页标签承诺室外设备能换水；START_SCHEDULE 只启动已有计划，不扩展成创建、修改、删除、停止或任意启停。指定站和计划 ID 按现场许可资料校验。

目录返回的 targetPointId 等 ID 完整保留，包括 `##` 等字符；作为 JSON 字符串传入，不截断、不自行编码，也不以中文名称替代 ID。

## 转运机器人：AGV_JOB

只允许 `{"steps":[{"siteId":"ID","operation":"MOVE"}]}`。`steps` 非空，每步只含非空 `siteId`、`operation`；数组顺序就是动作顺序。站点来自当前 AGV_JOB 目录，动作来自 `operations[].id`，当前为 `MOVE`、`PICKUP`、`DROPOFF`，动作忽略大小写及首尾空白。

MOVE 仅移动；PICKUP 前往站点并取货；DROPOFF 前往站点并卸货。目录没有逐站点动作矩阵或实时载荷信息，接口也不统一规定先取后卸、禁止重复站点等序列限制。保持用户明确要求的动作顺序，不擅自加取卸步骤；实际组合须满足现场用途和载荷条件。返回 `steps` 只是步骤定义，不是逐步执行结果；接口无单步继续或取消。

网页“转运行李框”的操作编号 0 移动、13 取货、14 卸货分别对应 external `MOVE`、`PICKUP`、`DROPOFF`。发送参数和目录校验使用这些字符串，不传网页数字编号。

## 复合机器人：两类任务与站点目录

先查当前机器人 `supportedTaskTypes`，再分别查询 `AGV_JOB` 或 `AGV_ORDER` 的站点。**AGV_JOB 的 `options[].id` 填入 `actions[].destinationId`；AGV_ORDER 的 `options[].id` 填入顶层 `destinationId`。两个目录不得互相替代，站点名称或 ID 相同也分别核对本类型目录。** `operations=[]` 不影响这两类已定义参数的使用，不凭设备扫描或抓取摘要拼造 operation。

两类任务的 `loadIndex` 都表示本次动作抓取行李框的个数，为 **1—100（含边界）的 JSON 整数值，无默认值**，不是载位序号、货架编号或动作序号。布尔值、0、101、负数、1.5、字符串 `"1"`、null 或缺失均不合法，建议使用整数写法。

名称仅展示，数量由 loadIndex 决定；写 `name="抓3个框"` 但 loadIndex=1，请求数量仍为 1。不添加 quantity，也不用 RETRY 表示次数。只读预检可校验字段、数量范围及对应目录，不证明现场货物、工装或动作完成情况。

## 复合机器人：AGV_JOB 仅抓取行李框

`parameters` **只允许 `actions`**，它必须为非空数组；每项为对象，且**只允许必填的 `destinationId`、`loadIndex`**。单项与多项均使用数组，不在 parameters 顶层放 destinationId/loadIndex，不混入转运的 steps、operation 或 quantity。

单项结构：`{"actions":[{"destinationId":"ID","loadIndex":1}]}`。destinationId 为本机器人 AGV_JOB 目录中的非空站点 ID，loadIndex 采用上面的数量规则。actions 不能为 null、空数组或对象；元素不能为 null、字符串或空对象。

多项按数组顺序执行，允许重复站点且不合并。例如 `{"actions":[{"destinationId":"ID","loadIndex":1},{"destinationId":"ID","loadIndex":2}]}` 表示先抓 1 个，再抓 2 个，合计请求 3 个框，共用一个平台任务 ID。不能把用户明确的“先后两次”合并成一次抓取 3 个。

1—100 是**每一项**的数量范围，不是数组长度或整项任务的数量总上限。接口未单独规定更小的数组长度上限，按实际业务提交，不依赖无限长度。任一项字段、数量或站点不合法，整项请求返回 `400 VALIDATION_ERROR`，不创建部分动作的任务。

`202/CREATED` 仅表示整项任务受理；查询任务详情或实时事件，以 `COMPLETED` 判断整个任务完成。接口不提供每项抓取动作的独立完成状态，不能从 progress 或名称推算实际已抓取框数。设备详情中的 VisuallyLocat、Detect、PickUp 等是动作摘要，不是需要额外选择的创建参数。

## 复合机器人：AGV_ORDER 抓取并转运行李框

当前外部接口此类型仅支持目录与历史任务查询，不创建新 AGV_ORDER；以下参数只用于解释已有任务，不能作为下发示例。

`parameters` 只允许 `{"destinationId":"ID","loadIndex":3}`，两字段必填；destinationId 来自本机器人 AGV_ORDER 目录，loadIndex 采用上面的 1—100 数量规则。一项请求仅含一组目的站点与抓取数量，不接受 actions、quantity、steps 或 operation。

此参数组由平台执行抓取并转运流程，不另传扫描/抓取动作，也不拆成多个抓取请求。实际完成框数、部分失败后的盘点和恢复需按现场结果确认，不能由 progress 或任务名称推算。

## 机器人范围与预检

机器人、支持任务和点位均来自当前授权列表及目录；新增同类设备无需改 Skill。BAGGAGE_TRANSPORT、DELIVERY、CLEANING、TRAY_TRANSPORT、COMPOSITE 各自使用已登记参数。未知类别或协议仍可查询，parametersRegistered=false 时不构造执行；未公布 PATROL 等任务不自行扩展。AGV_ORDER 当前只读。

预检检查实际 `supportedTaskTypes`、启用及在线状态、分支字段、当前目录引用和登记的现场 ID。停用、非 ONLINE 或 MANUAL 不允许新任务。MANUAL 时可以查询支持任务，不能自动切换模式或据网页支持标签声称可下发。ONLINE、IDLE 或非 MANUAL 只提供状态快照，不证明随时可调度、负载/道路条件或“整体良好”；空 currentTaskId 也不证明空闲。指定清扫充电/补给站或计划 ID 的本地现场配置方式见 [extension-guide.md](extension-guide.md)。
