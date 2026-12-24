# 学习证据导出

`tools/rl_training_eligibility.py` 完整重放一份 `sim.session` 存档，从引擎结果推导学习所需的证据和拒绝原因。它只交证据：

- 不生成标签、分区或训练许可。`training_eligible` 恒为 `false`。拒绝列表为空只表示 sim 没发现缺陷。
- 编码、合法动作菜单、分区、样本裁决、拟合和评估都由 [AOE2_BOT](https://github.com/Halo103109/AOE2_BOT) 的 `training/loop` 负责。

```sh
python -E -S -B -m tools.rl_training_eligibility export --archive match.json --family open-17 --origins origins.json --output build/evidence-a
python -E -S -B -m tools.rl_training_eligibility verify --archive match.json --family open-17 --origins origins.json --evidence build/evidence-a
python -E -S -B -m tools.rl_training_eligibility fork build/evidence-a build/evidence-b
python -E -S -B -m tools.rl_training_eligibility smoke
```

退出码：0 成功且未发现拒绝；1 `verify` 不一致或 `smoke` 失败；2 输入损坏；3 `BLOCKED` 或分叉组被拒绝。没有存档时返回 `BLOCKED`。`export` 成功只表示已导出，仍须查看 `audit`。

## 两类文件

| 文件 | 内容 | 用途 |
|---|---|---|
| `inputs-seat<N>.json` | 头部含 schema、match、root、family、seed、seat、hz；每条 rows 含 decision、seat、tick、view | 仅所选席位、所选拍的 `rows[].view` 可以交给编码器 |
| `referee.json` | 命令、回执、付款、分叉状态、来源、终局、对账、拒绝原因 | 仅供裁决，不得进入模型输入 |

在可信父目录下导出。POSIX 新建的证据目录至多为 `0700`，每个新文件至多为 `0600`，不会覆盖已有目录或文件。Windows 请另用受限 ACL；同一系统账号内不能靠这组模式隔离裁判与模型。由可信读取方选择目标席位和时刻，只将实际本席 `View`（即 `rows[].view`，而非整行或整份输入文档）送入编码器。头部身份、决策编号和行封装用于绑定与核验，不能成为特征；尤其 `match` 包含全部录制（含未来终局）的摘要，`decision` 也依赖联合历史。不要让模型接触其他席位、整个证据目录、裁判文档或原始存档。

裁判文件用摘要绑定各席输入。每个决策记下重放前的状态 `state`，由开局和此前全部联合帧逐步计算，所以两份存档的共同祖先可以直接比对，不依赖声明。

`family` 与 `origins` 无法从存档重放得出，由主机声明，`verify` 时须另行给出可信值。外部命令的席位须声明控制器摘要、输入来源、辅助、近似和是否仅供诊断。`script_evidence(ScriptMatch)` 自动生成这些声明，并始终标为仅供诊断。

## 付款

只认引擎扣款后写出的事件：训练和研究为 `queued`，建造为 `foundation`，重播农田为 `reseeding`。事件须紧接在同一命令的 `accepted` 之前，且执行者和物品一致。报价、接单和库存变化都不算付款证明。未完工工地由战斗杀死（`death`）或结算清场移除（`removed`）时，均记录实际损失拍；已经完工或退款的付款不重复记损失。

| 状态 | 含义 |
|---|---|
| `paid` | 恰有一笔对应扣款，另记退款、完工或损失 |
| `not_charged` | 命令被拒，没有扣款 |
| `free` | 已知不花资源的命令 |
| `unknown` | 对不上，或该命令的价格未建模，例如修理和市场交易 |

## 拒绝码

| 范围 | 代码 |
|---|---|
| 单个决策（π） | `order_rejected` `payment_unknown` `no_decision` |
| 来源 | `origin_unknown` `hidden_information` `assisted_dispatch` `simulation_approximate` `script_diagnostic` |
| 终局（V、Q） | `terminal_timeout` `terminal_truncated` `terminal_unverified` |
| 整份存档 | `accounting_mismatch` `family_missing` |
| 分叉组（Q） | `fork_missing` `fork_undecided` `fork_incomparable` `fork_continuation_unverified` `fork_duplicate_action` `fork_no_executed_difference` `payment_refunded` `recording_history_unverified` 以及上述来源、接单和付款代码 |
| 多份存档 | `match_duplicate` `recording_history_unverified` `opening_crosses_families` `family_mixes_seeds` `engine_mixed` `rules_mixed` |

- `terminal.status/winners` 保留引擎原判；`reason` 来自重放结算。到时按积分判胜（`score`）、到时判和（`time`）和普通到时（`timeout`）的 `decided` 都是 `false`，两席的 V/Q 都拒绝。一条这种分支就足以拒绝整个 Q 组。不能拿原始胜者代替这个判断。
- `verify: MATCH` 只表示与存档重放一致，不表示有训练资格。`fork` 只比较可信的裁判文件，不代替逐份重放校验。旧导出缺少终局原因，不能直接作已决分支；请从原始存档重新导出。未知的终局原因按 `terminal_unverified` 拒绝。
- π 与胜负无关，未决局的有效决策没有终局拒绝码。`no_decision` 表示该席当时无人决策，只在延续旧命令。
- 任一席位来源有问题，整局的 V、Q 都带上该代码，因为每席都会影响终局。
- 分叉组须同父状态、只改一席、续打控制条件可比较、命令全部接单且实际扣款不同。比较的是由物品、扣款事件、费用构成的**多重集**：交换支付顺序不算差异；同样的费用发生两次与一次不同。组内任何一对的多重集相同就拒绝整个组（`fork_no_executed_difference`），因此最多一条未付款对照。任一分支未决则整组拒绝。
- 首个干预后，在仍同时运行的分支中核对共同决策时钟、步幅和席位控制安排。内置 match/arena 策略会在逐份重放中重新执行；同一固定引擎和开局的内置策略可能根据不同本席观察发出不同命令，这本身不是拒绝理由。scenario 中未接管的席位延续旧命令。自然终局之后不存在后续可比拍；若某分支先结束，其余分支可以继续相同固定步幅，无法再从双方记录核实的可变步幅则拒绝。
- 外部回调或人工命令不会在重放中重新计算。同一来源声明不证明同一策略、内部状态或随机流。只有首个干预后全部实际活动外部席的完整定时指令带相同（含空批次）时，才核实为相同的固定开环续打条件；不是证明同一个外部策略适用于不同局面。后续外部命令、时序或覆盖不一致（包含一支提前结束、其他支额外接受外部决策）即 `fork_continuation_unverified`，不能把后续外部选择导致的胜负归因于首个动作。自定义宿主 factory 的实现身份不在录制中，现有证据也不能证明其跨分叉可比较，按此码拒绝。单份 `verify: MATCH` 和自然终局事实仍独立成立。
- 多录制查重同时核对 `match`、原始历史链（`root`、`final_state`）及从逐份真实重放计算的裁判专用已执行历史身份（`played_history_version: 2`、`played_history`）。对内置 scenario/match/arena，独立查重链绑定引擎指纹、完整有效开局配置和已验证的初始检查点；仅忽略顶层会话默认 `interval` 及 Match/Arena 配置中的 `interval`（这两种字段只选择调度默认值，不进入内置世界和控制器）。实际步幅和决策边界均由逐帧重放绑定：若采用了默认值，实际步幅不同仍是不同历史。开局其余配置、种子、方向、规则、开局书、控制器配置及字段顺序均保留。每一联合帧的控制安排、命令、回执及检查点（状态、事件、观察）均进入摘要；仅将**终局最后帧**请求步数替换为实际终止拍减帧起点。改变尚未执行的最后控制分配、未生效的调度默认值或已经终局后未执行的时间，不是另一场比赛，按 `match_duplicate` 拒绝重复。已执行历史摘要本身绑定规范化开局，跨录制查重不再附加原始 `root`，否则不同默认值会再次隔离实际相同录制。
- 这不是按最终世界状态查重，也不尝试推断任意配置、外部策略及不同指令历史的语义等价。不同真实配置、控制安排或不同的实际历史即使偶然形成同一物理终局，也不会被这项规范化合并。自定义 factory 的实现身份当前无法从存档证明，`played_history` 为 `null`；旧版无版本摘要、不受支持的版本或缺可信摘要均按 `recording_history_unverified` 拒绝多录制比较。旧内置资料须重导出逐份核验。原始 `match`、`root`、`opening`、`final_state`、分叉的祖先/决策 ID、请求时长、输入文档和引擎事实均不改变；查重身份不能替代同父原始历史证据。单份 replay/verify 仍可独立验证事实，不等于分叉可比较或训练许可。

本次仍使用原 `sim.evidence.*.v1` 格式，只增添裁判侧版本化历史摘要，未增加模型输入字段、标签或训练资格；分叉与多录制拒绝语义比旧版严格。旧导出的未完工工地清场丢失字段可能与新重放不同，且缺少当前版本的历史摘要，重新导出并逐份验证后才能比较。跨仓消费者应明确更新到独立核准的新版模拟器提交后复验，而不把旧版本的空拒绝结果沿用为证明。

## 与 AOE2_BOT 的契约

核对对象为 AOE2_BOT `e85e187ffc9cbac90e5fad2ccaf9091443dc3a85`（保留其原 sim 子模块）。

| sim 代码 | BOT 的对应行为 |
|---|---|
| `terminal_timeout` | 普通超时的 `protocol.outcome` 返回 `unresolved`。到时计分和判和必须先按裁判原因拒绝，不能把原始 `win/draw` 直接转成标签 |
| `terminal_truncated` | `protocol.outcome` 抛错 |
| `fork_undecided` | 至少一个实际终局映射为 `unresolved`；`branches.terminal` 不给它分数 |
| 单份录制终局身份 | 用真实存档 checksum 和停止拍，`branches.consistent` 拒绝同一录制、同一席的矛盾终局 |
| 分叉候选（包括空拒绝列表） | 本格式不提供 BOT 合法菜单/干预编码；只有实际裁判事实，不能直接作为 `paired_labels` 的训练行 |
| `opening_crosses_families` `family_mixes_seeds` | `splits.check` 抛错 |
| `paid` 的时刻、价格和完工 | 与 `trace.Ledger` 一致 |

```sh
AOE2_BOT_ROOT=/path/to/AOE2_BOT python -S -B -m unittest tests.test_rl_training_eligibility.HandoffTests
```

未设置 `AOE2_BOT_ROOT` 时这组测试跳过。现行测试只检查真实重放事实与 BOT 的终局/归属/账本契约，不构造虚假的合法菜单、输入向量或模型标签。BOT 的子模块仍钉在 `472b7a85`。此前公开场景的 6 份存档在该版本与本仓库 `61c98d51` 的内核上逐字节相同，可互相重放，导出内容除内核指纹外一致。其他地图、规则和模块未核对。

## 尚未完成

- BOT 目前没有读取本格式的入口。样本构建、正式拟合和留出评估是跨仓待验项，`smoke` 固定报告 `cross_repository: BLOCKED`。
- 引擎只裁定已提交的命令，不枚举全部合法动作，`legal_menu` 恒为 `null`。
- 保留种子和封存数据由 BOT 判断，本工具不复制该名单。
- `smoke` 使用公开参考规则下的小场景，只证明证据可导出、可重放。其胜负不反映真实游戏。
