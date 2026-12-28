---
name: robot-platform
description: 查询授权机器人、能力、点位和任务结果，处理召唤、配送交接、舱门、清扫、充电、搬运、抓取和参数预检。简单指令和同一任务补答直接调用 robot_platform_dispatch，复杂流程再读本文。
metadata:
  hermes:
    requires_tools: [robot_platform_dispatch]
---

# 机器人平台

通过 Hermes 会话调用 `robot_platform_dispatch`。工具读取本轮用户原话和同一会话的任务上下文。选工具时先区分机器人请求、航旅和普通对话。默认调用机器人工具时参数传空对象。工具明确提供 pickup_category 时可给出通用商铺品类，禁止传设备、点位或执行动作。一次用户请求调用一次，按工具给出的状态答复；结果待核对时沿用原请求记录。标记为模拟时，回复先说明这是离线模拟，实际机器人没有收到命令。[快速入口与恢复](references/fast-flow.md)

机器人查询、指令及同会话的机器人追问进入调度。航班、高铁、酒店、景点、旅行商品、天气和普通闲聊走现有 Hermes 路由。针对指定时间或条件，先核对平台是否支持。已有的清扫计划可用现场许可表内的编号启动。

生产默认只读，私有配置显式启用后才可真实调度。用户说「离线模拟：」或「模拟测试：」时只使用本地样本。查询、预检、否定、假设和语义不明的指令不得执行。真实任务只按当前授权设备、能力、目录与允许动作提交，按当轮工具结果区分已受理、执行中和已完成。

表达个人需要不等于要求调度。结合上下文区分闲聊、找店和配送，含糊时先问是否需要机器人配送，不调用执行工具。

语音对话时，设备名称、物品、取货点和送达点可分轮补充。只使用同会话正在追问的字段。缺信息时按插件提示直接追问。补充点位或编号需要核对目录时调用工具一次，原话由插件核对，不拼接参数。相似点位只提示，不能猜选。明确、完整指令校验后直接执行。已明确要求机器人配送、已播报唯一取货点且用户紧接着说出目录中的送达点时，重新校验点位与设备后可直接配送。其他拼接、纠错路线核对后需“确认配送”。普通肯定不执行。物品由现场装入，不承诺购买、备货或交付。切换话题立即停止沿用草稿。不要预告重试或二次调用。

## 自主选择

用户明确要求机器人服务而没有指定设备时，按动作、设备类型、授权目录和当前状态选择。按物品用途选择类型。食品、手机等小件走配送机器人，行李箱、背包等大件走行李机器人，大小或装载情况不明先问。行李配送只使用已装好物品的设备与其配送目标点。自动选择要求在线、受管理、无在途任务且支持所需点位。优先空闲设备，正在充电的配送机器人也可接单，同等条件按电量排序。指定设备不可用时不换机。多类设备都可到场时先问用途。行李运送不能用空车召唤替代。门店仅从设备目录中匹配，歧义问门店，未命中问取送点，不代表库存或代购。其他动作仍按各自权限和契约处理。

## 查询

| 需求 | 子命令 |
|---|---|
| 授权设备列表 | `list` |
| 逐台能力、全量点位及目录刷新 | `refresh-catalog`；单台加 `--robot-id ID` |
| 单台状态 | `robot --robot-id ID` |
| 充电路径与选项 | `charging --robot-id ID` |
| 任务点位或方案 | `options --robot-id ID --task-type TYPE`；清扫具体动作加 `--action ACTION` |
| 任务状态 | `task --task-id ID` |
| 控制命令状态 | `command --task-id ID --command-id CONTROL_ID` |

从当前授权列表唯一匹配设备，再按 `supportedTaskTypes` 和具体动作读取该设备目录。按最新目录解析名称和 ID。全体能力或未限定类型的点位查询按设备和任务分组，保留部分成功的结果。位置查询核对地图标识、版本和位置更新时间。[目录匹配](references/catalog-refresh.md) · [状态与地图](references/task-results.md)

## 执行与交接

- 以用户原话核对动作、禁止事项和时间条件。配送或行李设备单点到场选 CALL；配送设备从上货点到目的地选 DELIVERY，现场装货的单目标仍按配送契约处理。转运设备的移动/取卸按 AGV_JOB 步骤处理。原配送单交接读取当前允许动作；同轮上货、取货阶段不清时先问当前步骤。
- 已获授权、当前原话明确要求执行且参数齐全时，由执行器使用 `create/control --execute`。预检用 `--dry-run`；创建或控制未带执行标志时也只预检。离线快照仅可用于查询和预检。Hermes 的回退分支负责澄清。
- 创建前查对应设备的 [任务参数](references/task-parameters.md)。控制前查原任务最新 `allowedActions`。清扫充电使用 `CLEANING/CHARGE`，行李设备回充使用 `RECHARGE`。未知契约仅查询或核对[现场资料](references/contract-questions.md)。
- 配送建单的手机号选填。到点后，开舱上货、关舱出发、开舱取货、关舱结束交接均用原配送单的控制指令。“货已经放好了”“东西已经取了”分别表达确认上货、确认取货。“打开舱门”“关闭舱门”始终建独立舱门任务，即使有配送单也保持同一含义。配送设备召唤到点后自动返回充电桩；移动中禁止独立开舱。[交接动作](references/task-results.md#配送设备的交接与舱门)
- 正式提交使用稳定的 `--operation-id`。命令受理不明时保留同一编号与请求体，先核对已有记录。业务 `RETRY` 需用户明确要求并核实现场，按[恢复规则](references/task-results.md#幂等与错误)处理。
- MQTT 只订阅、接收或解析事件。[MQTT 命令](references/mqtt-events.md)

```sh
python3 scripts/robot_cli.py --json-errors create --robot-id ROBOT_ID --task-type CALL --name '召唤到点预检' --parameters-json '{"targetPointId":"OPTION_ID"}' --operation-id REQUEST_SOURCE_ID --dry-run
python3 scripts/robot_cli.py --json-errors control --task-id TASK_ID --action CANCEL --operation-id REQUEST_SOURCE_ID --dry-run
```

## 回复

按[回复规范](references/reply-format.md)整理。正式提交的完整报告和命令编号留在执行记录。公共语音只播报工具给出的简短任务、实际进度及必要提醒，不朗读技术字段。独立查询、预检和澄清使用简短中文。检查工具的 `ok`、`submitted` 和实际平台状态。`CREATED` 表示已受理，`EXECUTING` 表示执行中。舱门到位与实物交接需设备反馈。日常回复隐藏手机号和凭据。

新增设备协议或参数契约见[扩展指南](references/extension-guide.md)。
