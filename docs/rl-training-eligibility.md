# π/V/Q 学习样本资格

`tools/rl_training_eligibility.py` 在样本进入训练前逐条核验证据。任何一项缺失、矛盾或无法核实都拒绝，并给出稳定的拒绝码。只用标准库，不启动模拟器。

这里不含训练器。观测编码、π/V/Q 训练和评估都由 [AOE2_BOT](https://github.com/Halo103109/AOE2_BOT) 负责。

本仓库没有 `ROADMAP.md`、`docs/rl-screen-pilot.md`，也没有现成的样本资格或分区代码，因此这是独立工具。它复用现有的 `View`/`Own`/`Contact`/`Order`/`Receipt` 字段定义、引擎付款事件的字段，以及会话存档的严格 JSON 与 SHA-256 编码。

```sh
python -E -S -B -m tools.rl_training_eligibility smoke
python -E -S -B -m tools.rl_training_eligibility check --input samples.json
python -E -S -B -m tools.rl_training_eligibility synth --pairs 40 --output build/synthetic.json
python -E -S -B -m unittest tests.test_rl_training_eligibility
```

| 命令 | 退出码 |
|---|---|
| `check` | 0 三个头在各分区都有合格样本；2 文件损坏；3 `BLOCKED`，包括没有输入 |
| `smoke` | 0 合成导出与重放校验通过；1 失败 |

## 真实数据目前一律 BLOCKED

`origin: "engine"` 的对局固定返回 `provenance_unverified`。样本文件里的终局、付款和观测只是自述，摘要只能发现损坏，不能证明来源。接入真实数据前，需要另行实现从会话存档重放并逐项比对的核验器。封存的历史联赛标 `sealed: true`，返回 `source_sealed`。

合成 smoke 只证明资格校验和导出可以逐字节重复，没有训练或评估任何网络。

## 各头的资格

| 头 | 标签 | 额外条件 |
|---|---|---|
| π | 本席策略实际发出的命令 | 引擎接单。有价格的命令须恰有一笔付款。不使用胜负，所以未决局可用 |
| V | 本席终局：胜 1、和 0.5、负 0 | 终局为 `win` 或 `draw`。超时和未结束没有标签 |
| Q | 每个分支动作的本席终局 | 至少两个不同的付费动作，前缀、种子和后续策略相同，每支都已付款且分出终局。第一支必须就是原对局 |

所有头都要求：单席 `View`、无隐藏字段、无近似标记、无辅助派工或教师动作、完整的换边组、统一的版本和数据指纹、已分配且无泄漏的分区。同一局里只要有一条样本来自辅助或教师，全局的 V/Q 都拒绝。

输入不接受任何标签字段，标签只在核验通过后由终局推出。每条导出行只有样本编号、分区、原样的本席 `View` 和目标 `y`，编码由使用方完成。编号与分区不得当作特征。模块扩展视图（如 `SystemsView`）的额外字段目前按隐藏字段拒绝。

## 拒绝码

| 类别 | 代码 |
|---|---|
| 结构与来源 | `malformed` `game_malformed` `game_unknown` `game_duplicate` `sample_duplicate` `provenance_unverified` `source_sealed` `fingerprint_mixed` |
| 模拟与派工 | `simulation_approximate` `assisted_dispatch` `teacher_source` `executor_not_policy` |
| 观测 | `observation_source` `observation_seat` `observation_hidden_field` `observation_future` `observation_stale` `label_leak` |
| 终局 | `terminal_timeout` `terminal_pending` `terminal_invalid` `sample_after_terminal` |
| 接单与付款 | `action_actor_unseen` `action_not_payable` `receipt_missing` `receipt_rejected` `receipt_mismatch` `payment_missing` `payment_incomplete` `payment_duplicate` `payment_reused` `payment_foreign` `payment_mistimed` `payment_empty` `payment_unaffordable` `payment_refunded` |
| 分叉 | `fork_missing` `fork_single` `fork_undecided` `fork_incomparable` `fork_duplicate_action` `fork_unanchored` |
| 换边与分区 | `pair_incomplete` `pair_duplicate` `pair_mismatch` `split_unassigned` `split_leak_pair` `split_leak_seed` |

付款证据是引擎扣款后才写出的事件：训练和研究为 `queued`，建造为 `foundation`，重播农田为 `reseeding`。后续 `cancelled` 退款使该笔付款失效。

## 分区

`assign_splits` 把共用换边组或种子的对局连成整体，再按摘要分入 train、dev、calibration，比例约 6:2:2，不读取终局。核验时重新检查，不信任文件自带的分区。使用方须按此分区使用样本。

## 已知边界

- 分叉的 `prefix` 与 `continuation` 只比较摘要是否一致，未核对摘要本身来自哪个世界状态。
- 换边组的 `config` 摘要由导出方提供，工具不验证两局确实互换了席位。
- 共用种子的不同对局会并入同一分区。所有对局都用同一种子时，会有分区为空并返回 `BLOCKED`。
