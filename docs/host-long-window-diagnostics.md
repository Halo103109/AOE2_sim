# 常规陆图长窗口诊断

[工具](../tools/host_long_window_diagnostics.py) · [测试](../tests/test_host_long_window_diagnostics.py) · [终局规则](../sim/endgame.md) · [脚本接入](script-host.md)

对两名参赛方逐个种子各跑两局：地图、规则和种子相同，只交换席位。每局在独立进程中运行，结束时恰有一个机器可读状态。工具仅供裁判诊断，不产生胜率、评分或训练标签。

## 状态

| `status` | `cause` | 含义 |
| --- | --- | --- |
| `finished` | `conquest`、`resign`、`wonder`、`objective` 等 | 对局规则作出的真实终局，含合法平局。只有此状态的 `result` 非空 |
| `unresolved` | `diagnostic_window` | 诊断窗口到期，对局仍在进行 |
| `unresolved` | `game_clock` | 局内时钟到期。即使规则配置了按积分决胜，也只记为到时，不保留胜者 |
| `engine_timeout` | `wall_clock` | 单局墙钟上限到期，进程被终止。`tick` 为最后一次收到的证据，不是精确停止点 |
| `script_error` | `load`、`scan` | 脚本加载、扫描或回调失败，`error.seat` 指出席位 |
| `engine_error` | `setup`、`step`、`worker_lost`、`startup_timeout` | 不能归因于脚本的内部失败，含进程异常退出和启动超时 |

`engine_error` 是在四类必需状态之外单列的一类，避免把引擎故障误记成脚本错误。淘汰或投降得出的胜局还要与 `defeated` 事件核对，不一致时按 `engine_error` 处理。所有行的 `training_label` 恒为空，整份报告 `training_eligible` 恒为 `false`。

## 运行

```sh
python -E -S -B -m tools.host_long_window_diagnostics --a native:balanced --b native:rush --seeds 17 --window-s 600 --wall-s 120 --output data/long-window.json
python -E -S -B -m tools.host_long_window_diagnostics --a script:/local/a.per --b script:/local/b.zip!b.per --rules /local/rules.json --openings /local/openings.json --output data/long-window-scripts.json
```

- 参赛方可写 `native:内置策略`、`idle`、`script:文件.per` 或 `script:包.zip!入口.per`。脚本只能对脚本或空席。Python 接口 `diagnose(Contender(...), Contender(...), Plan(...))` 另支持可序列化的回调。
- 脚本用采集比例指挥村民时，加 `--allow-approximate --script-shares`，按脚本写入的正比例派工，与 Studio 中允许近似、未启用辅助派工的登记一致。默认不执行这些比例，旧报告的配置摘要不变。
- `--window-s` 是模拟时间，`--match-limit-s` 是局内时钟，`--wall-s` 是真实时间，三者独立。墙钟从工作进程就绪后开始计，进程启动另有 120 秒上限。到期后才收到的消息一律不采用。
- 对局结束或到期后，等待进程退出和强制终止各限 5 秒，不会因残留线程或子进程无限等待。支持进程组的系统会一并终止回调遗留在同组的子进程。
- `--civ-a`、`--civ-b` 须是所用规则中已定义的文明，否则以退出码 `2` 拒绝。内置参考规则没有定义文明。同一名称绑定引擎席位、PER 条件和报告，换边时随参赛方移动。只给脚本加标签的用法仍由[通用脚本接入](script-host.md)提供。
- 开局前按两种席位各展开一次脚本，固定实际用到的入口、依赖及读取失败，所有对局只用这份内容。运行中修改文件不影响本轮。这一步受加载器的文件数和大小限制，不计入单局墙钟。
- 种子最多 16 个，窗口最长 4 小时，各局依次运行。只用标准库和 CPU，不联网。
- 未显式配置 `endgame` 时自动接入空配置，以支持投降。它与原有结算唯一的差别见[终局规则](../sim/endgame.md#限制)。
- 退出码：`0` 仅有终局或未决，`1` 存在超时或错误，`2` 参数或输入无效、报告无法保存，`3` 缺少指定的本机规则、开局或脚本（`status` 为 `blocked`，列出 `missing`，不启动任何对局）。

### 完整转换档上的脚本

需要文明专属编号时，将 `--profiles` 指向包含 `live-v1` 的父目录。Python 调用可传 `diagnose(a, b, plan, profiles=folder)`。例如，两席法兰克、交换席位各运行 30 秒，使用明确允许的近似操作和脚本采集比例。

```sh
python -E -S -B -m tools.host_long_window_diagnostics --profiles /local/profiles --a script:/local/a.per --b script:/local/b.per --civ-a franks --civ-b franks --seeds 771 --window-s 30 --allow-approximate --script-shares --stdout-only
```

- 转换档模式与独立的 `--rules`、`--openings` 互斥。后两项只指定规则和开局，脚本使用内置编号，不能从文件名推断完整目录。原有调用方式和配置摘要保留。
- 父进程按 `sim.converted` 的已知版本联合核对 `rules.json`、`openings.json`、`systems.json`、`lookup.json` 和 `civilizations.json`。版本不符、混用或缺少配套文件时拒绝启动，退出码为 2。单独指定的脚本文件缺失仍返回 3。
- 两次换边使用同一份已读取的表。子进程按本局规则建立脚本目录，不重新打开转换文件。脚本局将实际绑定的目录摘要记录在 `config.catalog`，并计入 `config_digest`。报告不含这两张表或其本机路径。
- 该选项不改变脚本的严格程度、派工方式、文明选择、难度或人口上限。脚本仍由指定入口加载。要复验 Studio 预设，另行核对其余席位和开局设置。实验对局没有训练资格。

## 读取结果

- 显式指定的外层文件缺失时整轮仍为 `blocked`。包存在但损坏、入口不存在或成员无法读取时，两场分别记为该脚本所在席的 `script_error/load`，不会记成引擎故障。
- 未达到停滞门槛且四类事件均未观测到时，`progress.state` 为 `no_progress_observed`，采样的 `last_progress_tick` 为空。静默达到门槛时为 `stalled`；这些标签均不判断胜负。
- `progress.channels` 按经济、生产、战斗、结算分别给出事件数和首末 tick。任一类有新事件即算推进。移动、发令、被拒命令不算推进。战斗只计攻击伤害和由攻击造成的死亡，含随载具被击毁的乘员；主动删除单位、投降清场及其乘员不计。只有采集的对局因此仍属 `progressing`，应再看战斗与结算类的末次 tick。
- `first_block` 是首段持续达到 `--stall-s` 的无进展区间，记录起点、判定点、恢复点和当时各席的命令、库存、人口、拒单与寻路受阻次数。`signals` 是排查线索，不等于已证实的原因。
- `first_rejection`、`first_path_block` 是首次拒单与首次寻路受阻，不论是否停滞都保留。超时或进程丢失的行保留终止前已收到的这些字段、`first_block` 和全部采样，`progress.state` 为 `unknown`。脚本席另有 `scripts` 汇总。
- 各行 `civs` 是引擎席位的实际文明，未指定为空。`config.contenders[].package` 是固定脚本输入的摘要，与席位无关，加载失败时也可比对；它不含脚本文字和文件名。Python 回调没有可靠的内容摘要，`config_digest` 不能区分不同回调。
- `versions` 含提交号与实际源码摘要，`fingerprints` 含地图、规则、初始与最终状态、事件摘要。`summary.pairs[].same_map` 核对换边前后地图一致。
- 相同输入和源码应得到相同 `digest`。墙钟只写入 `wall`，不进入摘要：`phase` 为 `startup`、`setup` 或 `play`，`limit_s` 是该阶段适用的上限，`worker_killed` 表示进程由监督方终止。`reproducible` 为 `false` 的行取决于本机速度。
- `wall` 的三个耗时均为真实秒数，分别取整到毫秒。`elapsed_s` 含义不变，只计 `limit_s` 约束的部分：进程就绪前到期或退出时从启动算起，否则从就绪算起，到监督方开始收尾为止。`cleanup_elapsed_s` 是随后等待工作进程退出、必要时强制终止并回收的时间，正常退出也会计入。`total_elapsed_s` 从启动进程到收尾结束，因此还包含就绪前的启动时间，通常大于前两项之和。估算批量运行时间应使用 `total_elapsed_s`；它不含开局前的脚本固定和写报告时间。
- 错误只报告固定的 `kind/code/phase`，以及可核实的席位 `seat`、失败决策拍 `tick` 和展开后的零基规则编号 `rule`。无可靠来源时为 `null`（未知），不从异常原文猜测。加载时尚未扫描，`error.tick` 为空。进程异常退出另有 `exit_code`，是进程自身的退出码；由监督方终止时为 `null`。无原文调试日志；默认终端 JSON 和保存的 JSON 都不含异常消息、脚本文件名或报错中的文字。参数和输入错误在 stderr 中也只用固定文案，不引用路径、规则内名称或输入原文；正常保存时仍会显示输出路径。

## 跨版本比较

只有 `versions.sources` 和 `config_digest` 都相同，才应期望逐行 `digest` 一致；`python` 版本不同时也应先核对。模拟器更新可能改变事件或初始局面的摘要，这不等于对局结论有变。本工具不读取会话存档，已知的存档兼容断点见[会话说明](../sim/session/README.md#跨版本读取)。

## 测试与边界

```sh
python -E -S -B -m unittest tests.test_host_long_window_diagnostics tests.test_session_compatibility
```

第二组从本仓库历史取出公开旧版 `3df69fa`，与当前版本双向读取小型合成存档。没有 Git 或缺少该提交（如浅克隆、源码包）时会跳过，跳过不算通过。

测试全部使用合成策略，覆盖投降、同时投降、征服、奇观、据点占领、持续推进、停滞、恢复、局内时钟、文明绑定、脚本固定、各类错误、启动与墙钟超时、进程清理及其实际耗时。它们只证明状态判定和复现，不代表真实脚本能自然打完整局，也不能据此宣称真实教师脚本的能力或完整局胜率。内置规则是未校准的参考参数，报告以 `inputs: bundled-reference` 标明。真实规则、机械数据和授权脚本须由使用者在本机提供。
