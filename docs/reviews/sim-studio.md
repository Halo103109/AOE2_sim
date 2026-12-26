# 独立复查：Studio 统一转换档与缺档停止

- 基线：`1a6055459985c6581eb00af166b3e605643bf37d`（已合入版本），对应 Issue #14
- 范围：`sim/studio/{catalog,packages,scenes}.py`、`sim/tests/test_studio_{catalog,parity}.py`、`docs/studio.md`，并沿调用链读了 `sim/converted.py`、`sim/batch.py`、Studio 的启动、服务和逐拍驱动
- 性质：仅审查。本报告是唯一新增文件，没有修改功能代码或测试

## 结论

**重点验收项 PASS，附两项脚本绑定缺陷待处理。** 统一数据档、版本一致、缺档停止、换边和批处理对照均未发现缺陷，也没有发现回退到简化规则的路径。两项中等缺陷只影响常规局的可选本机 PER 脚本，不影响内置控制器和自由布兵。

真实联合转换档（Build 188329）**未验证**：没有读取私有档，正向路径用公开数据替身运行，见「局限」。

| 编号 | 严重度 | 位置 | 问题 |
| --- | --- | --- | --- |
| F1 | 中 | `sim/studio/packages.py:35` | 「标准」难度没有给脚本 `DIFFICULTY-EASY` 符号 |
| F2 | 中 | `sim/studio/packages.py:47,50-52` | 席位选「通用」时，脚本使用清单里的文明，世界仍为通用文明 |
| F3 | 低 | `sim/studio/scenes.py:68-92,140-157` | 另一模式的字段不校验也不提示，直接忽略 |
| F4 | 低 | `sim/studio/scenes.py:173-174` | 地图预算在完整建局之后才检查 |
| F5 | 低 | `sim/tests/test_studio_parity.py:172` 等 | 默认环境会跳过全部正向验收，对照用例偏窄 |

## 缺陷

### F1（中）「标准」难度的载入符号不匹配

`bind()` 把 `standard` 转成 `standard-difficulty`，得到 `difficulty-standard-difficulty`。[社区符号表](https://airef.github.io/tables/load-if.html)的检索摘要把 Standard 对应到 `DIFFICULTY-EASY`。该对应关系来自社区资料，未能与游戏自带文档核对。仓库内也有旁证：`sim/per/host_catalog.py:81,127` 中 `standard-difficulty` 与 `easy` 都是 3。

复现：脚本为 EASIEST、EASY、MODERATE、HARD、HARDEST、EXTREME 各写一个 `#load-if-defined DIFFICULTY-…` 分支，每支一条规则，再用六档难度分别调用 `LocalAI.bind()`。

| Studio 难度 | 结果 |
| --- | --- |
| easiest、moderate、hard、hardest、extreme | 各 1 条有效规则 |
| standard | `ScriptError: p: no active PER rules` |

如果脚本另有无条件规则，则不会报错，只会静默缺少该难度分支。运行期条件 `(difficulty == easy)` 在「标准」下正常成立，所以问题只在载入期。

建议：核对官方文档后发出 `difficulty-easy`，并加六档难度的载入分支测试。

### F2（中）脚本文明与世界文明可以不一致

清单可设 `civ`。席位文明为空时，`bind()` 把清单文明交给脚本，但建局使用的 `Match.civs` 仍为空。

复现（公开规则，清单 `civ="cavalry"`）：

| 席位文明 | 脚本侧 | 世界侧 |
| --- | --- | --- |
| 空（通用） | 定义 `cavalry-civ`，文明为 `cavalry` | 空 |
| `cavalry` | `cavalry` | `cavalry` |
| `agrarian` | 拒绝：`civilization differs from match` | 未开局 |

第一行没有提示，脚本可能按席位并不具备的文明加成和科技决策。`identity` 不含文明字段，只能从 `defines` 间接看出。界面仅在清单启用 `require_civ` 时自动填文明。`docs/studio.md:53` 的清单键也没有列出 `civ`。

建议：席位为空且清单指定文明时拒绝开局，或在建局前写入席位文明；同时记录该值并补文档。

### F3（低）无关字段静默忽略

以下输入都能成功开局：自由布兵带 `terrain="bogus"`、`stock="bogus"`，或席位带 `difficulty="bogus"`、`strategy="bogus"`；常规局带 `rows="junk"`、`units=5`，或席位带 `tactic="bogus"`、`techs=["bogus"]`。

网页表单在两种模式间共用一份结构，忽略可能是有意的，网页导入也会另行校验。风险限于直接使用控制协议的调用方：常规局的 `techs` 不生效且没有提示。建议至少在文档写明，或对非默认的无关值报错。

### F4（低）超预算地图先建局后拒绝

`match.setup()` 完成后才调用 `BUDGET.grid()`，上限为 250,000 格。按基础布局计算，开阔陆地 32 席、间距 50 为 544×544（295,936 格），24 席、间距 80 为 646×646（417,316 格），均在表单允许范围内但必然被拒。预览期间 `preview_lock` 一直被占用。

在负载较高的 2 核机器上，8 席、间距 80（242×242，未超限）的预览用了 17.0 秒。超限配置的完整耗时没有测得，探针在时限内未完成。建议在生成地形前按席位数和间距计算尺寸并提前拒绝。

### F5（低）正向验收默认不运行

没有 `AOE2_TEST_PROFILES` 时，`Joint`、`Live`、`Transport` 全部跳过；没有 aiohttp 时，缺档停止的真实启动测试也跳过。文档已说明 `skipped` 不算通过。

现有对照用例只有平坦地图、开阔陆地、默认难度、空文明和 6 秒时限。本次用更丰富的输入补查并通过（见下），建议把其中几例加入公开回归。

## 重点项核对

- **统一数据档与版本一致**：`__main__.serve` 为两种模式各载入一次并核对指纹，`metadata_for` 和每次 `build` 再核对。常规局配 `BOOK`，自由布兵配 `WEAPONS`，互换会被拒绝。
- **缺档停止**：见下表，错误输入均在监听前退出。
- **脚本失败**：绑定失败则不开局，运行失败则终止对局，没有换用内置控制器的路径。
- **换边**：两种模式的正反向都与批处理终态一致，且正反向摘要不同。
- **批处理**：已配置转换档时 `sim.batch` 会固定规则和机制。未配置时使用参考规则，退出码 0，标准错误为空。这是 `docs/studio.md:52` 写明的兼容行为，不计缺陷。需注意：只用 `--profiles` 启动 Studio 不会同时配置批处理，对照前应核对结果中的 `fingerprint`。

## 测试记录

环境：Linux、Python 3.12.3、aiohttp 3.14.5（装在仓库外的临时环境）。

### 未修改的基线

| 模块 | 通过 | 跳过 | 失败 |
| --- | --- | --- | --- |
| `test_studio_catalog` | 8 | 0 | 0 |
| `test_studio_parity` | 4 | 1 | 0 |
| `test_studio_live` | 2 | 12 | 0 |
| `test_studio_http` | 0 | 3 | 0 |
| `test_studio_inspection` | 15 | 0 | 0 |
| `test_studio_intervention` | 29 | 0 | 0 |
| `test_host_scenario`、`test_host_loader` | 11 | 0 | 0 |
| `test_batch_modes` | 4 | 0 | 0 |
| 合计 | 73 | 16 | 0 |

跳过的 16 项都需要真实联合转换档。

另对基线的 `sim.studio` 启动了 10 种缺档或错档情形：无目录、环境变量或 `.env` 指向不存在的路径、空环境变量、缺文件、指纹不符、JSON 截断或结构错误。全部非零退出且没有公布地址。其中「单位缺少 `hp`」以 `TypeError` 回溯退出（代码 1），其余为代码 2 和可读提示。

### 公开数据替身

在仓库外的基线副本中，用随仓库发布的 `standard.json`、`combined.json` 和示例机制组成 `live-v1`，并把副本 `converted.py` 的四个固定摘要换成对应值。这只验证代码路径，**不能证明真实转换档可用**。

- 启动检查：完整文件可到达监听步骤。`rules`、`openings`、`systems`、`lookup` 各自缺失或被改、机制文件互换、`civilizations.json` 被改、脚本清单不存在，共 11 种，均以代码 2 退出。监听调用用桩代替，其余为真实启动代码。
- 扩展对照：12 场全部与批处理终态一致。常规局 6 场覆盖三种地图、正反向、不同时代、文明、策略和自定义库存；自由布兵 6 场覆盖不对称水域与岩壁、初始生命、驻军、科技、阵型、战术、三种胜利条件和正反向。
- `Joint`：1 项通过，含真实服务进程、WebSocket 逐拍、批处理和回放读回。
- `Transport`：3 项中 2 项通过，1 项失败。
- `Live` 与 `Defaults`：14 项中 10 项通过，4 项未通过。

这 5 项未通过都来自替身与真实档的差异，不计为产品缺陷：两项断言真实档的单位数量，一项使用替身没有的 `britons`，一项把 `standard.json` 当作错误规则，`test_live_matches_headless_and_archive_contains_end` 要求经济配置含弹道机制，在常规局子用例和最后的回放计数处失败（同一测试，计 1 项）。

## 局限

- 真实 Build 188329 的五个固定摘要、数值、143 种单位的名称、55 份文明编号均未验证。
- 本机 PER + XS 包未运行，F1、F2 用最小脚本复现，对实际脚本包的影响未知。
- 没有做浏览器点击测试、前端构建、Windows `Studio.cmd`、完整时长对局或游戏内标定。
- 对照比较的是终态摘要，扩展用例最长 45 秒对局时间。
- 工作树中没有 `AGENTS.md`，因此按 Issue 与派单说明执行。

等待人工审核。F1、F2 建议另开工单处理。
