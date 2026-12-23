# 常规陆图长窗口诊断

[工具](../tools/host_long_window_diagnostics.py) · [测试](../tests/test_host_long_window_diagnostics.py) · [终局规则](../sim/endgame.md) · [脚本接入](script-host.md)

对两名参赛方逐个种子各跑两局：地图、规则和种子相同，只交换席位。每局在独立进程中运行，结束时恰有一个机器可读状态。工具仅供裁判诊断，不产生胜率、评分或训练标签。

## 状态

| `status` | `cause` | 含义 |
| --- | --- | --- |
| `finished` | `conquest`、`resign`、`wonder`、`objective` 等 | 对局规则作出的真实终局，含合法平局。只有此状态的 `result` 非空 |
| `unresolved` | `diagnostic_window` | 诊断窗口到期，对局仍在进行 |
| `unresolved` | `game_clock` | 局内时钟到期。即使规则配置了按积分决胜，也只记为到时，不保留胜者 |
| `engine_timeout` | `wall_clock` | 单局墙钟上限到期，进程被终止。`tick` 为最后一次采样，不是精确停止点 |
| `script_error` | `load`、`scan` | 脚本加载、扫描或回调失败，`error.seat` 指出席位 |
| `engine_error` | `setup`、`step`、`worker_lost` | 不能归因于脚本的内部失败，含进程异常退出 |

`engine_error` 是在四类必需状态之外单列的一类，避免把引擎故障误记成脚本错误。淘汰或投降得出的胜局还要与 `defeated` 事件核对，不一致时按 `engine_error` 处理。所有行的 `training_label` 恒为空，整份报告 `training_eligible` 恒为 `false`。

## 运行

```sh
python -E -S -B -m tools.host_long_window_diagnostics --a native:balanced --b native:rush --seeds 17 --window-s 600 --wall-s 120 --output data/long-window.json
python -E -S -B -m tools.host_long_window_diagnostics --a script:/local/a.per --b script:/local/b.zip!b.per --rules /local/rules.json --openings /local/openings.json --output data/long-window-scripts.json
```

- 参赛方可写 `native:内置策略`、`idle`、`script:文件.per` 或 `script:包.zip!入口.per`。脚本只能对脚本或空席。Python 接口 `diagnose(Contender(...), Contender(...), Plan(...))` 另支持可序列化的回调。
- `--window-s` 是模拟时间，`--match-limit-s` 是局内时钟，`--wall-s` 是真实时间，三者独立。墙钟从工作进程就绪后开始计，进程启动另有 120 秒上限。
- 种子最多 16 个，窗口最长 4 小时，各局依次运行。只用标准库和 CPU，不联网。
- 未显式配置 `endgame` 时自动接入空配置，以支持投降。它与原有结算唯一的差别见[终局规则](../sim/endgame.md#限制)。
- 退出码：`0` 仅有终局或未决，`1` 存在超时或错误，`2` 参数无效，`3` 缺少指定的本机规则、开局或脚本（`status` 为 `blocked`，列出 `missing`，不启动任何对局）。

## 读取结果

- 显式指定的外层文件缺失时整轮仍为 `blocked`。包存在但损坏、入口不存在或成员无法读取时，两场分别记为该脚本所在席的 `script_error/load`，不会记成引擎故障。
- 未达到停滞门槛且四类事件均未观测到时，`progress.state` 为 `no_progress_observed`，采样的 `last_progress_tick` 为空。静默达到门槛时为 `stalled`；这些标签均不判断胜负。
- `progress.channels` 按经济、生产、战斗、结算分别给出事件数和首末 tick。任一类有新事件即算推进。移动、发令、被拒命令不算推进。只有采集的对局因此仍属 `progressing`，应再看战斗与结算类的末次 tick。
- `first_block` 是首段持续达到 `--stall-s` 的无进展区间，记录起点、判定点、恢复点和当时各席的命令、库存、人口、拒单与寻路受阻次数。`signals` 是排查线索，不等于已证实的原因。
- `first_rejection`、`first_path_block` 是首次拒单与首次寻路受阻，不论是否停滞都保留。脚本席另有 `scripts` 汇总。
- `versions` 含提交号与实际源码摘要，`fingerprints` 含地图、规则、初始与最终状态、事件摘要。`summary.pairs[].same_map` 核对换边前后地图一致。
- 相同输入和源码应得到相同 `digest`。墙钟只写入 `wall`，不进入摘要。`reproducible` 为 `false` 的行取决于本机速度。
- 错误只报告固定的 `kind/code/phase`，以及可核实的席位 `seat`、失败决策拍 `tick` 和展开后的零基规则编号 `rule`。无可靠来源时为 `null`（未知），不从异常原文猜测。加载时尚未扫描，`error.tick` 为空。进程异常退出另有数值 `exit_code`。无原文调试日志；默认终端 JSON 和保存的 JSON 都不含异常消息、脚本文件名或报错中的文字。

## 测试与边界

```sh
python -E -S -B -m unittest tests.test_host_long_window_diagnostics
```

测试全部使用合成策略，覆盖投降、同时投降、征服、持续推进、停滞、恢复、局内时钟、各类错误与墙钟超时。它们只证明状态判定和复现，不代表真实脚本能自然打完整局。内置规则是未校准的参考参数，报告以 `inputs: bundled-reference` 标明。真实规则、机械数据和授权脚本须由使用者在本机提供。
