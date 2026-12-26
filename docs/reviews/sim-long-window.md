# 独立复查：长局诊断与终局分类

对应 issue #11。仅审查，未修改功能代码、测试或原文档。

- **基线**：`1a6055459985c6581eb00af166b3e605643bf37d`（审查时工作树与其完全一致）
- **范围**：`tools/host_long_window_diagnostics.py`、`tests/test_host_long_window_diagnostics.py`、`docs/host-long-window-diagnostics.md`。为核对调用约定，另读了 `sim/endgame.py`、`sim/session/core.py`、`sim/per/host_match.py`、`sim/per/sources.py`、`sim/per/host_loader.py` 的相关部分
- **环境**：Linux、Python 3.12.3、2 核 CPU，只用随仓库提供的参考规则和合成策略

## 结论

**胜负判定的核心要求：PASS。** 没有发现把计分截止、诊断窗口、墙钟超时或错误当成胜负的路径，换边后的胜者归属正确，报告 JSON 中未发现脚本文字、路径或异常消息泄漏。

**整体：有条件通过。** 发现 2 项中等、6 项低等问题，都不会伪造胜负，但会影响诊断结论或输入溯源。建议先处理 F1、F2，再把本工具用于指定文明的脚本对局或停滞统计。

## 发现

| 编号 | 严重度 | 位置（均为 `tools/host_long_window_diagnostics.py`） | 摘要 |
| --- | --- | --- | --- |
| F1 | 中 | 159–162、578–580、604 | 脚本席的文明只传给 PER，引擎席位和报告都没有 |
| F2 | 中 | 51、258–272 | 主动删除自己的单位算作“战斗推进”，会掩盖停滞 |
| F3 | 低 | 487–490 | 进程正常退出也会报告为 `exit_code: -9` |
| F4 | 低 | 493–502 | 超时行丢弃首次拒单、首次受阻和首段停滞 |
| F5 | 低 | 578–583 | 脚本不同，`config_digest` 仍相同 |
| F6 | 低 | 654–655 | 参数错误把异常原文写到 stderr，含路径和规则内名称 |
| F7 | 低 | 138–141、209–213 | 两种参赛方失败被记成 `engine_error`（仅 Python 接口） |
| F8 | 低 | 470–480、494 | 启动超时在竞态下会记成 `engine_timeout` |

### F1 · 脚本席的文明没有进入引擎，也没有进入报告（中）

`_contender` 把 `--civ-a/--civ-b` 只写进 `Package.civ`，而 `_Job.config` 和 `config.contenders` 读的是 `Contender.civ`。因此 PER 按该文明展开条件分支，引擎席位却没有文明。`host_scenario.symbols` 中“文明与对局不一致”的检查也因 `Match.civs` 为空而不触发。

复现：在参考规则副本中加入一个无效果的 `britons`，两席分别用脚本和内置策略启动：

```text
script  引擎席位 civ=''         PER civ='britons'
native  引擎席位 civ='britons'
```

命令行以 `--a script:ai.per --b idle --civ-a britons` 运行，退出码为 0，但报告中 `contenders[0].civ` 为 `""`，`match.civs` 为 `[]`。

影响：脚本按带文明加成的前提决策，实际对局没有加成，读报告的人也无从得知。建议把文明同时传给 `Contender` 与 `Package`，并补一个核对引擎席位的测试。

### F2 · 删除自己的单位算作战斗推进（中）

`combat` 通道统计所有 `death` 事件，不看 `reason`。`retire` 命令产生 `reason="retired"` 的死亡，因此没有任何交战也会计为推进，并重置静默计时。

复现：对手空席，60 秒窗口，`stall_s=35`。

| 策略 | `progress.state` | `combat.count` | `first_block` |
| --- | --- | --- | --- |
| 始终空闲 | `stalled` | 0 | 第 70 拍判定 |
| 第 60 拍删除一个村民 | `progressing` | 1 | 无 |

同理，配置 `resign.mode="kill"` 时，一次投降使 `combat.count` 变为 5，实际没有战斗。建议排除 `retired`、`resigned` 等非战斗原因，或在文档中写明此口径。

### F3 · `exit_code` 不可靠（低）

管道关闭后，`supervise` 先 `kill()` 再 `join()`，会抢在仍在退出的进程之前将其终止。

复现：回调抛出 `SystemExit(5)`，6 局全部报告 `-9`；改用 `os._exit(5)`，6 局全部报告 `5`。现有测试只覆盖后者。`-9` 容易被误读为内存不足。建议在收到 EOF 后先限时 `join`，仍未退出再终止。

### F4 · 超时行丢失首次拒单等证据（低）

文档第 39 行称首次拒单与首次寻路受阻“不论是否停滞都保留”。子进程只回传采样，因此 `engine_timeout` 行没有这些字段。

复现：策略从第 0 拍起持续被拒单，第 60 拍挂起。两局的 `first_rejection`、`first_block` 都为空，`samples` 只剩最后一条。最需要排查的行证据最少。建议随采样一并回传，或在文档中注明例外。

### F5 · `config_digest` 不区分脚本（低）

摘要只含参赛方名称、类型、内置策略和文明。

复现：`(resign)` 与 `(disable-self)` 两个脚本的 `config_digest` 相同，结果分别为 `finished` 与 `unresolved`。正常行可用 `scripts[].script` 区分，加载失败的行没有该字段，无法确认输入。建议加入脚本包摘要，或在文档中说明不能用它比对输入。

### F6 · 参数错误的 stderr 未脱敏（低）

`cli.error(str(exc))` 直接输出异常原文。以下均为退出码 2，stdout 为空：

- `--output` 指向已有文件：stderr 含完整路径。
- `--openings` 引用不存在的建筑：stderr 含该建筑名。

文档只承诺 JSON 脱敏，所以不违反现有约定。但若 CI 或调度日志会公开 stderr，私有规则中的名称和本机路径会外泄。建议改用固定文案，或在文档中写明。

### F7 · 两种参赛方失败被归为引擎错误（低）

- 回调抛出 `SystemExit`：`_Guard` 只捕获 `Exception`，结果为 `engine_error/worker_lost`，不带席位。
- 自定义脚本源的 `read` 抛出 `RuntimeError`：不在 `_READ_ERRORS` 内，结果为 `engine_error/setup`，不带席位。

两者只能通过 Python 接口触发，未发现命令行路径。

### F8 · 启动超时的竞态分类（低）

若启动期限到期后才从管道读到 `ready`，`started` 会被补上，该行变为 `engine_timeout/wall_clock`，而 `elapsed_s` 为 `0.0`。只用模拟管道复现，未在真实进程中观察到。建议在到期时就固定原因。

## 分类核对

| 情形 | 结果 | 依据 |
| --- | --- | --- |
| 征服、投降、同时投降 | PASS | 现有测试；窗口或时钟最后数拍内的投降仍为 `finished/resign` |
| 奇观获胜，原席位与换边 | PASS | 补充案例，胜者随参赛方换席 |
| 奇观同拍达标 | PASS | 补充案例，`draw` 且无胜者 |
| 局内时钟：`score`、`draw`、`timeout`，各两种席位 | PASS | 6 种组合均为 `unresolved/game_clock`，`result` 为空，JSON 中没有 `winner` |
| 诊断窗口到期 | PASS | 现有测试 |
| 停滞、恢复、无进展 | 见 F2 | 门槛与恢复的计算正确，事件口径有误 |
| 脚本错误 | PASS | 17 个 PER/XS 异常案例：16 个为 `script_error/scan` 且席位、拍数、规则编号正确；除以零不报错，对局继续 |
| 引擎错误、进程丢失 | 见 F3、F7、F8 | 都不产生胜负 |
| 换边地图一致 | PASS | 地图不同或缺失时 `settled` 为 `false` |

**失败分母**：`summary.games` 包含全部对局，五种状态计数之和等于总数，失败和未决不会被静默剔除。有两点使用限制：

- `summary.settled.wins` 按单局计数，包含另一局失败的不完整配对。例如一局 `script_error`、一局获胜，`wins` 仍加 1，而该配对的 `settled` 为 `false`。需要消除席位影响时，应只取 `pairs[].settled` 为 `true` 的配对。
- 汇总不按参赛方统计脚本错误，须用各行的 `error.seat` 与 `seats` 自行对应。

**脱敏**：在常量名、聊天文字和产线名中放入标记，分别关闭和开启近似模式，JSON 中均未出现标记。`first_blocked` 会给出操作名、引擎单位名或数字代码，这属于脚本行为信息，公开报告前应知悉。

## 测试记录

| 命令（前缀 `python3 -E -S -B -m unittest`） | 通过 | 失败 | 跳过 |
| --- | --- | --- | --- |
| `tests.test_host_long_window_diagnostics` | 22 | 0 | 0 |
| `discover -s sim/tests -p 'test_endgame*.py'` | 47 | 0 | 0 |
| `sim.tests.test_session` | 13 | 0 | 0 |
| `sim.tests.test_host_match` | 14 | 0 | 0 |

合计 96 项通过。补充边界案例由仓库外的临时脚本运行，没有提交。

现有测试的缺口：奇观与目标终局、脚本席文明、非战斗死亡、`os._exit` 以外的进程退出、启动超时、超时行的证据字段。

## 未验证范围

- 没有运行仓库的全部测试。
- 没有使用真实游戏规则、授权脚本或私有资源，也没有运行接近 4 小时上限的对局，长局的内存与耗时未知。
- 目标（`objective`）终局只用模拟的世界状态检查了原因映射，没有打完整局。
- 没有在 Windows、macOS 或其他 Python 版本上运行。
- `_play` 中地图摘要和最终报告的生成位于异常捕获之外（406–409、436–447 行）。若在此处失败，子进程可能向 stderr 输出原始堆栈。这是读代码得出的推断，没有复现。

以上建议等待人工审核，本次不提交修复。
