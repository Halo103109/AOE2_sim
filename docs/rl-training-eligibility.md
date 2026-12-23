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
| `inputs-seat<N>.json` | 决策编号、席位、时刻、当时的本席 `View` | 唯一可以交给模型编码的文件 |
| `referee.json` | 命令、回执、付款、分叉状态、来源、终局、对账、拒绝原因 | 仅供裁决，不得进入模型输入 |

在可信父目录下导出。POSIX 新建的证据目录至多为 `0700`，每个新文件至多为 `0600`，不会覆盖已有目录或文件。Windows 请另用受限 ACL；同一系统账号内不能靠这组模式隔离裁判与模型。给模型的进程或账号只交它对应的输入文件，不要给整个目录或原始存档。

裁判文件用摘要绑定各席输入。每个决策记下重放前的状态 `state`，由开局和此前全部联合帧逐步计算，所以两份存档的共同祖先可以直接比对，不依赖声明。

`family` 与 `origins` 无法从存档重放得出，由主机声明，`verify` 时须另行给出可信值。外部命令的席位须声明控制器摘要、输入来源、辅助、近似和是否仅供诊断。`script_evidence(ScriptMatch)` 自动生成这些声明，并始终标为仅供诊断。

## 付款

只认引擎扣款后写出的事件：训练和研究为 `queued`，建造为 `foundation`，重播农田为 `reseeding`。事件须紧接在同一命令的 `accepted` 之前，且执行者和物品一致。报价、接单和库存变化都不算付款证明。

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
| 分叉组（Q） | `fork_missing` `fork_undecided` `fork_incomparable` `fork_duplicate_action` `fork_no_executed_difference` `payment_refunded` 以及上述来源、接单和付款代码 |
| 多份存档 | `match_duplicate` `opening_crosses_families` `family_mixes_seeds` `engine_mixed` `rules_mixed` |

- `terminal.status/winners` 保留引擎原判；`reason` 来自重放结算。到时按积分判胜（`score`）、到时判和（`time`）和普通到时（`timeout`）的 `decided` 都是 `false`，两席的 V/Q 都拒绝。一条这种分支就足以拒绝整个 Q 组。不能拿原始胜者代替这个判断。
- `verify: MATCH` 只表示与存档重放一致，不表示有训练资格。`fork` 只比较可信的裁判文件，不代替逐份重放校验。旧导出缺少终局原因，不能直接作已决分支；请从原始存档重新导出。未知的终局原因按 `terminal_unverified` 拒绝。
- π 与胜负无关，未决局的有效决策没有终局拒绝码。`no_decision` 表示该席当时无人决策，只在延续旧命令。
- 任一席位来源有问题，整局的 V、Q 都带上该代码，因为每席都会影响终局。
- 分叉组须同父状态、只改一席、续打控制方式相同、命令全部接单且实际扣款不同。不付款的对照分支有效。任一分支未决则整组拒绝。

## 与 AOE2_BOT 的契约

核对对象为 AOE2_BOT `a0a56f91`。

| sim 代码 | BOT 的对应行为 |
|---|---|
| `terminal_timeout` | 普通超时的 `protocol.outcome` 返回 `unresolved`。到时计分和判和必须先按裁判原因拒绝，不能把原始 `win/draw` 直接转成标签 |
| `terminal_truncated` | `protocol.outcome` 抛错 |
| `fork_undecided` | `branches.paired_labels` 返回 0 条标签，审计为 `censored` |
| `fork_missing` | `branches.paired_labels` 抛错 |
| `opening_crosses_families` `family_mixes_seeds` | `splits.check` 抛错 |
| `paid` 的时刻、价格和完工 | 与 `trace.Ledger` 一致 |

```sh
AOE2_BOT_ROOT=/path/to/AOE2_BOT python -S -B -m unittest tests.test_rl_training_eligibility.HandoffTests
```

未设置 `AOE2_BOT_ROOT` 时这组测试跳过。BOT 的子模块钉在 `472b7a85`。公开场景的 6 份存档在该版本与本仓库 `61c98d51` 的内核上逐字节相同，可互相重放，导出内容除内核指纹外一致。其他地图、规则和模块未核对。

## 尚未完成

- BOT 目前没有读取本格式的入口。样本构建、正式拟合和留出评估是跨仓待验项，`smoke` 固定报告 `cross_repository: BLOCKED`。
- 引擎只裁定已提交的命令，不枚举全部合法动作，`legal_menu` 恒为 `null`。
- 保留种子和封存数据由 BOT 判断，本工具不复制该名单。
- `smoke` 使用公开参考规则下的小场景，只证明证据可导出、可重放。其胜负不反映真实游戏。
