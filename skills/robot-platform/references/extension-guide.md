# 新机器人与新功能扩展

用动态目录发现设备，用已登记参数规则校验动作，不为每台设备复制 Skill。

## 点位与方案变化

换房间、调整站点或清扫方案后，使用 `refresh-catalog`（单台可加 `--robot-id ID`）读取当前目录，不把名称和 ID 固化进 Skill，也不重写 workspace 路由。中文名称与 ID 的匹配、重名和部分查询失败处理见 [catalog-refresh.md](catalog-refresh.md)。仅目录数据变化无需改 schema；新增任务类型、动作或参数结构才按下文扩展。刷新不会修改机器人地图、默认充电站、现场许可表或已有定时计划。

## 新机器人，已有任务类型

当前凭据授权的新设备从 list 动态发现，不需要新增设备 ID 或类别查询白名单。目录按 supportedTaskTypes 动态获取；同类 DELIVERY 配送设备增加、改名或调整点位，平台登记授权后下一次查询即可跟随。执行仍以真实类别对应的已登记契约及现场资料为准，未登记协议只查询不构造请求。

平台先登记、授权、启用及配置。使用当前 REST 列表 `id` 查询详情，按 `robotId → taskType → CLEANING action（如适用）→ 该范围目录 → 参数` 逐层判断，不跨设备复用站点。网页数字动作码不替代 external action/operation。中文 UI 标签可补充映射，外部字段和值保持原样。

已有机器人类别和 taskType 对应的 schema 能适用时，不必复制 Skill 或重写 workspace 路由。相同 taskType 在不同类别上可能使用不同参数：行李 DELIVERY 只有目标点，DELIVERY 类设备的 DELIVERY 区分 REMOTE/ONSITE；转运 AGV_JOB 使用 steps，复合 AGV_JOB 使用 actions。必须按真实设备类别选规则，不凭参数形状猜类别。AGV_ORDER 当前仅查询。需要工装、取卸条件、指定站或计划资料时补充该设备配置。

新增设备的充电查询优先用 `charging --robot-id ID` 按能力选择：清扫类 CLEANING/CHARGE、行李类 RECHARGE；两路同时公布先澄清，无路只报告未公布已知外部路径。空目录、在线、空闲或成功 HTTP 响应均不能扩大成“内部自动编排”“现场能执行”或“整体状态良好”。

## 新 taskType 或 CLEANING action

先取得正式更新说明：字段类型、必填/互斥、ID 来源、空选项含义、受理条件、控制能力和结果。`options` 可查询未知 taskType；创建无 schema 时拒绝 `UNSUPPORTED_SCHEMA`，不从名称或样例猜字段。

内置 task-schemas.json 的 taskTypes 条目含 schema（客户端支持的 JSON Schema 子集）、optionFields、operationFields、onsiteFields。allowedRobotTypes 绑定已登记的真实类别；AGV_JOB、DELIVERY 使用 robotVariants，CLEANING 与配送模式使用 selector/variants。配送模式严格区分大小写，手机号使用字符串 pattern 校验。新协议需要正式契约及客户端回归，不加载来自用户请求的任意规则。

新增 taskType 可放入独立目录的 JSON 注册文件，通过 REST 全局 `--schema-dir DIR` 增量加载；不可重复注册或覆盖内置 taskType。已有 CLEANING 增加 action 时，更新内置 CLEANING variants 后重新校验部署，不在额外文件再注册 CLEANING。`schemas` 子命令可离线查看当前已登记类型和动作。

若需要新的校验能力、目录查询或字段语义，同时更新客户端，不能仅写自然语言放行。维护中文标签与外部 taskType/action/参数名的对应，不把 UI 数字编码当参数。分支概要加到 `task-parameters.md`，结果和控制差异加到 `task-results.md`，事件差异加到 `mqtt-events.md`；入口只加必要路由。

离线验证覆盖合法请求、字段与目录边界、正式发送路径、重复请求及结果未知恢复；通过假响应验证POST，不拿生产动作探测规则。预检不发送POST，离线快照不能正式执行。接入时用授权GET核实新能力和目录。

## 现场 ID 配置

`CHARGE`/`SUPPLY` 指定目标及 `START_SCHEDULE` 计划 ID 由现场交付后登记；create 参数 `--site-config FILE` 按设备、任务类型、action 校验许可值。格式示例中的 ID 必须换成真实交付值：

```json
{
  "source": "现场验收表及生效日期",
  "robots": {
    "ROBOT_ID": {
      "CLEANING": {
        "CHARGE": {"targetPointId": ["CHARGE_STATION_ID"]},
        "SUPPLY": {"targetPointId": ["SUPPLY_STATION_ID"]},
        "START_SCHEDULE": {"scheduleId": ["EXISTING_SCHEDULE_ID"]}
      }
    }
  }
}
```

许可表不证明实时物理条件。不填 CHARGE/SUPPLY 目标时使用默认站，不需指定 ID 表；默认站仍须现场配置验收。不能拿返航点或 programId 替代站/计划。取卸用途、工装、交接和恢复流程保留在现场维护资料中，不添加 quantity、发布控制或自动物理重试。

复合任务按设备类别与 taskType 选择独立规则：AGV_JOB（仅抓取）使用非空 actions 数组，每项仅 destinationId/loadIndex；AGV_ORDER（抓取并转运）仅使用顶层 destinationId/loadIndex。loadIndex 均为抓取框数量，范围 1—100；AGV_JOB 的范围按每项校验，多项顺序和重复站点保持原意，不套用转运 steps。站点分别取本设备本 taskType 目录，同名或同 ID 也不互用目录。

扩展校验应覆盖单项数组、多项保序、重复站点、每项数量边界、整项拒绝非法输入及跨目录引用，不把每项上限改为任务合计上限。任务结果只证明整项状态，AGV_JOB 没有逐项完成状态；实际完成数量、部分失败和恢复仍需现场资料，不按进度百分比反推框数。控制规则按当前 allowedActions 与已登记契约判断，不因创建能力开放而推断控制能力。

## 正式执行记录

执行已开放，明确任务指令使用 `--execute`；查询及预检保持原意。请求与受理记录在state目录，接入方不变时保留记录及state_namespace；更换接入方才另设命名空间。新增功能先登记并验证参数，不能仅凭名称构造未公开字段。
