# 独立复查：直接版本化存档与分叉恢复

对应 issue #10。仅审查，未修改功能代码或测试，等待人工审核。

- **基线**：`1a6055459985c6581eb00af166b3e605643bf37d`（审查时与 `origin/main` 相同）
- **范围**：`sim/tests/test_host_snapshot.py`、`sim/tests/test_host_process_restart.py`，以及实际用到的 `sim/per/host_snapshot.py`、`sim/session/graph.py`、`sim/session/codec.py`、`sim/per/host_restart.py`、`sim/per/host_match.py`、`sim/session/core.py`
- **环境**：Linux x86-64，Python 3.12.3，纯 Python 引擎，2 核
- **输入**：仅仓库内的合成脚本、参考规则和公开开局。以下结论只涉及模拟器内部一致性，不代表与实机等价

## 结论

**状态一致性：PASS。版本拒绝：有一处中等缺陷，触发条件较窄。**

连续运行、同父分叉、直接快照、v1 重放和跨进程恢复在所测场景中完全一致，没有发现时钟、随机状态、PER/XS 状态、事件或队列丢失。正常情况下，版本、输入、摘要不符和截断都会被拒绝。例外是问题 1：源码在进程运行期间被更新时，存档可能标错版本并被另一版模拟器接受。

## 发现

### 1. 中：源码摘要延迟计算，旧进程可写出标为新版本的存档

位置：`sim/per/host_snapshot.py:52-63`（`engine_digest`），用于第 97 行写入和第 144 行核对。

`engine_digest()` 在首次调用时才读磁盘上的 `.py` 文件，而进程执行的是导入时载入的代码。若在导入之后、首次保存或读取之前更新了源码，摘要描述的就不是正在运行的版本。这与文件头注释“refused by any other version”及 `docs/script-host.md` 的说明不符。

在仓库外的源码副本中复现：

1. 进程 A 导入模拟器，运行到 tick 15。
2. 把磁盘上 `sim/per/host_vm.py` 的 `frame.state.passes += 1` 改为 `+= 2`，模拟版本更新。
3. 进程 A 首次调用 `host_snapshot.save`，再运行到 tick 30，第 1 席 `passes` 为 15。
4. 新进程 B 用更新后的源码读取该文件。

| 进程 A 首次计算摘要的时机 | 进程 B 的结果 |
|---|---|
| 源码更新之后 | **接受**。切分点 `passes` 为 8，运行到 tick 30 为 22，与进程 A 的 15 不同 |
| 源码更新之前 | 正确拒绝：`snapshot was written by another simulator version` |

读取方向使用同一个函数，按代码推断存在同样的窗口，未单独复现。目前仓库内除测试外没有代码调用 `host_snapshot`，受影响的是在长驻进程中直接使用它的操作者。

建议：在模块导入时就计算并固定摘要，并增加“导入后改源码再保存”的回归。导入期间更新源码仍有很小的窗口，应在说明中写明运行中不要原地更新。

### 2. 低：写入中途失败会留下残缺文件，并阻止重试

位置：`sim/per/host_snapshot.py:116-117`。`sim/per/host_restart.py` 的 `save` 写法相同，按代码推断行为一致。

模拟写入 1,000 字节后磁盘已满：`save` 抛出 `OSError`，1,000 字节的残缺文件留在目标路径，再次保存得到 `FileExistsError`。残缺文件读取时会被正确拒绝，不会产生错误状态。

建议：写入失败时删除本次新建的文件，或先写同目录临时文件，再以不覆盖的方式发布。

### 3. 低：存档不记录 Python 版本和原生加速状态

位置：`sim/per/host_snapshot.py:57-62`、`97-100`。

摘要只覆盖 `sim` 及其 `native`、`per`、`session` 目录中的 `.py`。实测修改 `sim/native/src/sight.rs` 或 `Cargo.toml` 不改变摘要，存档头也没有 Python 版本或是否启用原生库的字段。文档已说明只覆盖 Python 源码，因此这是边界而非违背承诺。未观察到由此产生的分歧，本机也没有条件验证。

建议：在存档头记录这两项供诊断，或在文档中说明跨 Python 版本恢复未经验证。

### 4. 提示：`Limits` 不属于输入身份

位置：`sim/per/host_snapshot.py:121-126`、`sim/per/host_match.py:205-210`。

用 `Limits(ticks=40)` 的模板可以读取默认预算下 tick 15 的存档，输入摘要相同，之后 `run(60)` 报 `tick budget exceeded`，而原局可以继续。v1 重放行为相同。`Limits` 被定义为本机工作预算而非玩法参数，这一设计可以接受，建议在文档中补一句。

### 已核对、不列为缺陷

- 重新签名后改动 `_Policy.scans`、`HostController.budget`、`Machine.budget` 等字段，读取时不会被发现。文档已写明摘要不能认证作者，只能读取可信文件。传入另行保管的 `expected` 摘要可以拦截此类改动。
- 恢复后部分集合的迭代顺序与原对象不同（如 `memory["seen"]`、`_makers`、`verbs`）。元素完全相同，查看的使用处是成员判断或与顺序无关的检查，续跑中未见影响。
- `host_cost` 的计时包装无法保存，会明确报错，与文档一致。
- `sim/reference.json` 和 `sim/openings.json` 不在源码摘要内，但规则与开局由输入摘要覆盖，实测更换任一项都会拒绝。

## 实际测试

### 仓库测试（未修改）

| 测试 | 通过 | 跳过 | 失败 |
|---|---:|---:|---:|
| `test_host_snapshot`、`test_host_process_restart` | 21 | 0 | 0 |
| 会话、回放、隔离、对局、记账、VM、XS、延迟回执、防御工事共 12 个相关模块 | 86 | 0 | 0 |
| 外层打包、独立运行、长窗口诊断、训练资格检查（不含 `tests.test_sim`） | 65 | 4 | 0 |

4 项跳过都在 `tests.test_rl_training_eligibility`，需要另一个项目的代码，本次不读取。该模块只检查数据资格，不启动训练。

```sh
python -B -m unittest sim.tests.test_host_snapshot sim.tests.test_host_process_restart
python -B -m unittest sim.tests.test_session sim.tests.test_session_continuity sim.tests.test_session_flights sim.tests.test_session_replay sim.tests.test_squad_session sim.tests.test_host_isolation sim.tests.test_host_match sim.tests.test_host_accounting sim.tests.test_host_vm sim.tests.test_host_xs sim.tests.test_host_deferred_receipts sim.tests.test_fortifications
python -E -S -B -m unittest tests.test_sim_bundle tests.test_sim_portable tests.test_host_long_window_diagnostics tests.test_rl_training_eligibility
```

### 附加检查（临时脚本，未提交）

| 检查 | 结果 |
|---|---|
| 独立结构比较：不使用 `graph` 或测试中的 `evidence`，逐对象比较值、类型、字典顺序和可变对象的共享关系 | 5 个场景共 133 个切分点，覆盖连续 tick，包括两次扫描之间。恢复后及再推进 1 tick 后均无差异 |
| 链式恢复：每 1 tick 都保存并换成恢复体 | 上述 5 个场景的终点与连续运行无差异，v1 记录逐字节相同 |
| 逐步替换：运行公开 ScriptMatch 测试，每次 `step` 后把对局换成恢复体 | 102 项通过，约 1,600 次恢复。其中 3 项首次失败，原因是检查脚本额外调用了 `fork`，干扰测试对调用次数的计数。修正脚本后通过，不改动时也通过 |
| 含人工席的直接快照跨进程续跑，两个不同的字符串哈希种子 | 证据与最终快照摘要均相同 |
| 输入不符：开局、规则、调度、人工席或留空席、嘲讽、玩家编号、地图 | 7 种全部拒绝 |
| 存档头字段缺失、多余、类型错误或版本不同，以及重复键、尾随数据、非法 UTF-8 | 全部以 `ReplayError` 拒绝 |
| 未重新签名的随机单比特翻转 | 120 次全部以 `ReplayError` 拒绝 |
| 防御工事的已付款城墙状态（现有快照测试注明未覆盖） | 人工席实际筑墙，`paid` 含 3 至 4 段，74 次恢复均无差异。城门替换命令在该场景中被拒绝，因此替换过程未覆盖 |

## 现有测试的缺口

建议后续单独补充，本次未改：

1. 源码在导入后变化时的版本核对（问题 1）。
2. 写入失败后的清理与重试（问题 2）。
3. 开局或规则不同的模板应被拒绝。
4. 含人工席的直接快照跨进程续跑。现有跨进程用例中，人工席只用于 v1 重放。
5. 启用防御工事时的快照。

## 未验证

- 原生加速库：本机没有 Rust 工具链，未测启用加速或在加速与纯 Python 之间切换的恢复。
- Windows 的 ACL 与文件行为、其他 Python 版本、其他处理器架构。
- `tests.test_sim` 会展开整个仓库约 1,800 项测试，超出本单范围，在 400 秒上限内未跑完，不计入结果。
- 长局：附加检查的切分点集中在前几十个 tick，未测数千 tick 存档的体积和耗时。
- 真实 PER/XS 脚本包、正式训练和游戏实机。未读取任何私有游戏资源或凭据。
