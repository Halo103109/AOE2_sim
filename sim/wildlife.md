# 野生动物：独立个体、行为和生成

[实现](wildlife.py) · [公开演示参数](wildlife.json) · [测试](tests/test_wildlife.py) · [Studio 测试](tests/test_wildlife_studio.py) · [采集](harvest.md) · [系统分派](systems.md)

默认不启用。旧开局、旧存档和诊断配置的指纹与行为不变，[冻结记录](tests/wildlife_frozen.json)取自加入本模块之前的 main。

> **数值来源**　仓库自带的 `wildlife.json` 是公开演示参数，不是原版数值。行为是有界近似，不代表原版完整规则。

## 启用

```powershell
py -3.11 -E -S -B -m sim match --rules sim/standard.json --openings sim/combined.json --wildlife --seed 17 --seconds 900
```

`--wildlife`（不带参数）或 `--wildlife demo` / `--wildlife illustrative` 明确启用仓库自带的公开演示参数（`verified=false`）。`--wildlife converted` 要求绑定当前规则指纹、发布档与当前开局摘要均完整核验（`release_verified=true` 且 `opening_verified=true`），拒绝仅发布档核验的部分认证；`--wildlife release_only` 为显式研究模式（要求 `release_verified=true` 且 `opening_verified=false`，明确标示开局未核验，既不冒充 `illustrative` 也不冒充完整 `verified`）；`--wildlife <版本化发布目录>` 在联合转换档入口要求完整核验，在未配置联合转换档的独立研究命令行仍可用于合法替代基础开局（并明确分离 `release_verified=true` 与 `opening_verified=false`），独立研究命令行也接受显式独立的 `sim.wildlife.v1` 文件（仅校验规则指纹，`verified=false`）。`sim.preflight --require-verified-wildlife`（或 `preflight(..., require_verified_wildlife=True)`）要求完整核验，拒绝部分认证与演示模式。空路径、缺文件、其他规则版本、损坏或未核验的版本化发布目录在 `sim match`、`sim.viewer`、`sim.session new`、`sim.preflight`、`sim.batch`、Studio 和恢复入口统一拒绝。

Studio 在「常规对局」勾选「野生动物」后，默认有效模式（以及旧兼容参数 `wildlife: true`）与 catalog 展示完全一致：仅当发布档与当前开局均通过完整核验时默认为 `converted`，其余可用情形（无 pin、缺少目录、仅发布档核验或替代基础开局）一律默认 `illustrative`；当发布档已核验但当前开局未核验时，大厅和场景 JSON 显式提供 `release_only`（「仅发布档已核验（开局未核验 · 研究模式）」）选项，并明确拒绝 `converted`。默认不勾选。代码中使用 `wildlife.opening(book, profile, rules=rules)`，它返回一份新开局，摘要与原开局不同，原开局不被修改；传入 `require_verified=True` 或 `require_opening_verified=True` 时同样拒绝部分认证。开局必须已有 `harvest` 系统。来源为 `herd`、`hunt` 的通用食物点会被独立动物替代，浆果、鱼和农田不变。因此食物总量与原开局不同，两者的胜率和经济结果不能直接相比。

> **范围与资格边界**　W1（版本化配置选择与摘要核验）和 W7（可选权重、可证规模与放置约束）不改变未启用或旧档行为，也不包含 W2–W6 的进阶动物战斗/腐败/弹道行为或 W8 子模块升级。任何野生动物对局的 `calibrated` 与 `training_eligible` 均保持 `false`。

## 四类行为

| 行为 | 演示物种 | 规则 |
| --- | --- | --- |
| `herd` 可驯养 | 羊、山羊、火鸡 | 沿用[羊群对象](../docs/script-host.md#一群牲畜与多个可选对象)的归属、争夺和移动。不能被攻击，也不反抗 |
| `prey` 狩猎 | 鹿 | 先击倒才有食物。受击未死时背向猎人逃跑。给出 `alarm_radius` 时，有人靠近也会逃跑 |
| `defensive` 受击反抗 | 野猪、西猯 | 先击倒才有食物。受击前不动，受击后追咬攻击者，可以被引走。目标离出生点超过 `leash` 时放弃并返回 |
| `predator` 主动攻击 | 狼、美洲豹 | 看见 `sight` 内的陆地单位就追咬，同样受 `leash` 限制。没有食物，也不是资源点 |

- 采集单位对活的鹿或野猪执行 `gather` 时按 `hunters` 的射程和装填时间出手，所需次数由生命和攻击决定。击倒后由 `sim.harvest` 接管采集和腐败。食物只有这一本账。
- 有攻击力的单位在武器够得到猛兽时自动还手，占用自己的装填时间。
- 动物造成的伤害记为 `damage` 事件，`weapon` 是物种名，行为者编号为 0。阵亡原因为 `wildlife`。击倒和出手分别记为 `wildlife_killed`、`hunt_strike`、`wildlife_struck`。
- 报告的 `systems.wildlife` 按物种列出放置、存活、击倒、归属、出手、咬击、致死单位数，以及剩余、已采和腐败的食物。

## 参数文件 `sim.wildlife.v1`

| 字段 | 内容 |
| --- | --- |
| `provenance` | `kind` 为 `illustrative` 或 `converted`。后者必须给出与当前所选规则一致的 64 位小写十六进制 `rules_sha256`，可附 `build`、`note`；经已核验版本化发布档加载时由内核写入只读 `release` 绑定（禁止手写伪造或用于 `illustrative`）。`illustrative` 不得声明 `rules_sha256`。所有入口（直接 API、CLI、Studio、批处理、预检、会话/恢复与分支）统一校验规则指纹、发布摘要与未知字段 |
| `species` | 物种名到数值。`{"as": "sheep"}` 表示同数值的替代物种，画面仍显示自己的名字 |
| `hunters` | 单位名到 `range`，可选 `damage`、`reload`，缺省时用该单位规则里的攻击和装填 |
| `sources` | 每种动物沿用哪个已有采集来源的速率和腐败 |
| `replaces` | 被替代的通用来源 |
| `groups` | 必填 `species`、`count`、`distance`，可选 `spread`、`terrains` 及 W7 可选字段：`weights`、`repeats`、`seats`、`map_size`、`scale`、`min_group_separation`、`avoid_forest_zone`、`avoid_cliff_zone`、`min_distance_to_map_edge` |

各行为的必填数值：

| 行为 | 必填 | 可选 |
| --- | --- | --- |
| `herd` | `food`、`speed`、`capture_radius` | |
| `prey` | `food`、`speed`、`hp`、`flee_distance` | `armor`、`alarm_radius` |
| `defensive` | `food`、`speed`、`hp`、`attack`、`reload`、`reach`、`leash` | `armor` |
| `predator` | `hp`、`speed`、`attack`、`reload`、`reach`、`leash`、`sight` | `armor` |

未知数值写 `null` 或省略。载入时一次列出所有未知项并拒绝开局，不会代填。唯一的例外是羊的 `speed` 和 `capture_radius` 为 `null` 时，取原开局 `livestock` 里已有的值。

## 生成与 W7 放置约束

- 同一种子、地形、席位数和间距总是得到相同的动物。抽样使用独立的随机流，不改变世界其他抽样。
- **零漂移兼容**：省略所有 W7 可选字段时，随机抽样流、放置坐标、开局摘要与旧世界校验和保持完全不变。
- 优先给所有席位相同的相对偏移，按各席朝向镜像。地形不允许时，各席在相同距离上分别选角度。
- 每只动物都在从本席起始单位步行可达（4 邻接开放陆地，绕过水面、岩壁、阻挡树林与建筑）的干地 `.` 上，离自己的城镇中心比离别人的近，不落在水面、森林、障碍或其他资源上。
- 有一席放不下时，所有席位都不放这一组（或该次重复），不会为部分席位偷偷增加食物，并记入 `unplaced`（多重复时为 `<species>:<group>#<repeat>`）和 `wildlife_unplaced` 事件。
- 开局若预先在 `site_sources` 中包含已定义物种（如 `boar`、`deer`、`sheep`）且未被 `replaces` 移除，会通过同一套注册入口完成物种身份、`home`、血量、`placed` 计数、归属与采集账本初始化，并保持物种既定食物量；若食物量不符、误将猛兽或别名用作采集点，或用于 `landscape_sources` / `farm_sources`，会在开局前明确拒绝。
- 演示参数在海岸图不放狼，群岛图不放野猪和狼。

### W7 可选组字段

所有 W7 字段均为可选；显式写为 `null` 一律按 `UnknownParameter` 拒绝，未建模的 RMS 指令名（如 `actor_area`、`terrain_to_place_on`、`group_variance`、`set_scaling_to_map_size`）一律按未知字段拒绝，不猜测原版公式。

| 字段 | 规则 |
| --- | --- |
| `weights` | 与 `species` 等长的正数列表（或无重复物种时的物种到正数映射）。重复物种按首次出现顺序求和聚合，不去重为均匀分布；例如 `species: ["sheep", "sheep", "goat"]`、`weights: [34, 33, 33]` 聚合为 `67/33`，与 `["sheep", "goat"]` + `[67, 33]` 在同一种子下产生完全相同的确定抽样，同图同分布组保持同一物种 |
| `seats` | `[min_seats, max_seats]`，仅当本局席位数落在该闭区间内时启用该组 |
| `map_size` | 物理网格尺寸条件，可含 `min_width`、`max_width`、`min_height`、`max_height`、`min_area`、`max_area`（正整数，不硬猜原版图幅名称） |
| `repeats` | 每席放置该规格的独立组数（正整数，默认 1） |
| `scale` | 明确可证的规模表：`target` 为 `"count"` 或 `"repeats"`，且二选一给出 `by_seats`（席位数字符串到正整数映射）或 `by_area`（互不重叠的 `{"min_area", "max_area", "value"}` 列表）。同时给出两者视为冲突拒绝；当前席位数或图幅面积未在表中覆盖时以 `UnknownParameter` 拒绝，不代填原版缩放公式；`target="count"` 时每一项都须满足 `spread` 的整格点容量 |
| `min_group_separation` | 不同动物组（含不同席位之间及多次重复之间）任意两只动物的最小欧氏距离（格，非负数） |
| `avoid_forest_zone` | 避开阻挡树林（`Grid.forest`）的最小格距；正值 `N` 排除与任一树林格切比雪夫距离 `<= floor(N)` 的格子（实际地图存在树林时生效） |
| `avoid_cliff_zone` | 避开岩壁/不可通行地形（`#`）的最小格距；正值 `N` 排除与任一岩壁格切比雪夫距离 `<= floor(N)` 的格子（实际地图存在岩壁时生效） |
| `min_distance_to_map_edge` | 距地图四条边界的最小边距（格）；省略或为 0 时保持默认 `1` 格，正值按 `max(1, min_distance_to_map_edge)` 收紧边界范围 |

## 观测和显示

- 席位的 `View.wildlife` 只含当前视野内的动物。猛兽没有编号。走进迷雾的动物只留下最后见到的资源点。
- 裁判画面的 `views.*.wildlife` 每行有物种、行为、动作、位置，以及适用时的生命、食物和归属。相应的食物点带 `species`。
- 没有启用本模块的观测和画面不增加任何字段。

## 版本化转换档与发布清单接口（W1）

已核验的联合转换档 `live-v1/` 保持只读不变，**不再**通过覆盖写入 `live-v1/wildlife.json` 加载转换野生动物（检测到 `live-v1/wildlife.json` 时默认拒绝，仅允许显式选择公开演示模式）。版本化野生动物发布档存放在独立的写一次版本目录（例如 `releases/<Build>/wildlife-<rules_sha256前12位>/`），按以下三要素共同绑定：

1. 当前接受的规则指纹 `Rules.fingerprint`（64 位小写十六进制 SHA-256）。
2. 显式配置的版本化目录地址（CLI `--wildlife`、环境变量/`.env` 中的 `AOE2_WILDLIFE_DIR`，或已核验固定表登记的相对版本路径）。
3. `sim/converted.py` 中的 `WILDLIFE_DIGESTS[rules_sha256]`（`WildlifePin` 固定摘要表）。**公开仓库中该表默认为空**，绝不写入真实游戏数值或伪造固定哈希；候选发布档不会静默启用。

### 转换器 Release Manifest / Coverage 契约

对接 `AOE2_BOT` PR #143（`tools/sim_wildlife.py publish`）写一次发布目录。目录本身和其中文件均不得为符号链接，且必须**恰好**包含以下 4 个 UTF-8 严格 JSON 文件（禁止重复键、`NaN`/`Infinity` 或多余未登记文件）：

| 文件 | Schema | 必需核验项 |
| --- | --- | --- |
| `release.json` | `ab.release.wildlife.v1` | 精确字段集合、正整数 `build`、`calibrated=false`、`training_eligible=false`、64 位小写十六进制 `rules_sha256`/`source_sha256`/`dat_sha256`/`wildlife_sha256`，以及 `files` 中其余 3 个文件的原始字节 SHA-256 精确匹配磁盘字节 |
| `wildlife.json` | `sim.wildlife.v1` | 完整 8 字段、`provenance.kind="converted"`、`provenance.build=str(build)`、`provenance.rules_sha256 == release.rules_sha256 == Rules.fingerprint`、不得预填 `provenance.release`/`provenance.opening`、`sim.rules.digest(wildlife.json) == release.wildlife_sha256`、`sources`/`replaces`/非空 `groups` 与绑定规则一致 |
| `wildlife.coverage.json` | `ab.wildlife.coverage.v1` | 精确字段集合、`build` 一致、`publishable=true`、`version_matched=true`、`calibrated=false`、`training_eligible=false`、`meaning` 枚举精确匹配、`blockers=[]`、`missing_terrains=[]`、**必需** `supplement_rules_binding` 且 `status="matched"`/`matched=true` 与双边 `rules_sha256` 一致、`required_terrains` 中每个地形均在 `maps` 中有合法 `rms`/`table` 证据且无错误/未知来源；`source_kind="rms"` **必须**给出完整的 `file_digests`、`resolved_includes`（逐项核验 `directive`/`target`/`resolved`/`sha256` 及可选 `drs_id` 与 `file_digests` 的双向完全对应）、`resolved_defines`、`blockers=[]` 与匹配 `source_sha256`/`source_ref` 的组审计；`source_kind="table"` 须给出 `evidence` 且不得混入 RMS 引用字段；物种/猎手/地形生成组与 `wildlife.json` 严格交叉一致 |
| `wildlife.summary.json` | `ab.wildlife.summary.v1` | 从 `wildlife.coverage.json` 按确定性汇总规则完整重算并逐字段严格类型相等（包含 `coverage_sha256`、物种计数、来源统计、地图汇总、`covered_terrains`、`resolved_include_files`、`blocker_count=0`、`sim_verification` 与资格标记） |

只有上述全部校验通过 **且** 全部摘要（`rules_sha256`、`build`、`release_sha256`、三个文件原始字节 SHA-256、完整配置 `wildlife_sha256`、`groups_sha256`、`sources_sha256`、`replaces_sha256`、`coverage_sha256`、`dat_sha256`、`source_sha256` 与运行时参数摘要 `config_sha256`）精确匹配 `WILDLIFE_DIGESTS[rules.fingerprint]` 时，发布档本身才标记为已核验（`release_verified=true`）；即便已核验，`calibrated` 与 `training_eligible` 仍固定为 `false`。仅改动已解析配置的 `groups`（含清空）、`sources` 或 `replaces` 一律拒绝，不能保留原核验状态。

对包含 `source_kind="rms"` 的发布档，仅检查发布目录本身（未提供原始 `.rms`/include 源文件）时，`WildlifeRelease.rms_reference_audit` 明确标为 `"report_only"`（`rms_sources_verified=false`），不会声称已从源脚本独立核验全部外部依赖；新 pin 准入入口 `converted.pin_for_release(...)` 默认要求 `require_rms_source_check=True`，拒绝仅凭自封报告签发新的 RMS 固定摘要。在 `load_release(..., rms_sources=...)` 或 `converted.pin_for_release(..., rms_sources=...)` 提供原始 `.rms` 与 `includes_dir` 后，内核会对源脚本及递归 `#include`/`#include_drs` 文件重算摘要并与 `file_digests`/`resolved_includes` 精确比对，生成 `rms_reference_audit="source_verified"` 的 `WildlifePin`（运行时加载该固定摘要无需携带私有 `.rms` 源文件）。显式传入 `require_rms_source_check=False`（或手工构造省略该字段的 `WildlifePin`）仅能产出受限的 `rms_reference_audit="report_only"` 固定摘要，既不能固定 `derived_opening_sha256`，也不能通过 `require_verified=True` 晋升为完整已核验状态。缺失 `resolved_includes` 或 `file_digests` 的 RMS 证据一律拒绝，不会默认完整。无引用的合法 RMS（`resolved_includes=[]` 且 `file_digests={source_name: source_sha256}`）在提供源脚本后通过 `source_verified`，合法 `table` 来源无需 `rms_sources` 直接通过 `rms_reference_audit="table_only"`。

经 `wildlife.opening(book, release, rules=rules)` 派生开局时，内核严格区分 **发布档核验（`release_verified`）** 与 **当前开局核验（`opening_verified`）**，不得混用：

- 只有当 `WildlifePin` 独立固定了经审核的 `opening_sha256` 与确定性 `derived_opening_sha256`（由 `converted.pin_for_release(..., opening_book=...)` 离线计算写入固定表），且当前开局与之精确匹配时，`provenance.opening.verified`、`opening_verified` 与总标志 `verified` 才为 `true`。任何自封重签（例如追加 canonical boar 站点、修改采集倍率、增删资源点、将 `base_opening_sha256` 置零或修改 `derived_sources` 后重算 `harvest_sha256`/`sites_sha256`/`derived_opening_sha256`）均无法通过 `verify_opening`、`match.setup`、`preflight`、`batch`、CLI、`Session`、`host_snapshot` 或 Studio 核验。
- 对其他合法基础开局执行 `wildlife.opening(other_book, release, rules=rules)` 仍保留可用性，但 `provenance.opening.verified`、`opening_verified` 与 `verified` 固定为 `false`，仅 `release_verified` 为 `true`；持有独立原始开局时可调用 `wildlife.verify_opening(derived_book, rules, base_opening=other_book)` 重新执行确定性转换并逐字段核对。直接构造 `World` 或 `scenario.reset` 均不能绕过 `match.setup` 声称发布档绑定。未启用或演示/未核验开局不写入上述字段，保持原有摘要与校验和不变。

### 公开替身支持

`sim/tests/studio_standin.py` 提供 `write_wildlife_release()` 和 `pinned(wildlife_pin=...)`，仅在测试进程内合成公开替身发布目录并临时固定摘要，用于端到端验证 CLI、setup、preflight、批处理、会话保存恢复与 Studio 选择/预览/分支链路。未修改的生产入口不会接受替身目录，替身通过也不代表真实 Build 188329 已核验。

真实版本上线步骤：

1. 在本机合法环境运行 `AOE2_BOT` 转换器生成完整的写一次版本目录 `releases/<Build>/wildlife-<rules_sha前12位>/`（不得覆盖 `live-v1/`）。
2. 独立审阅 `wildlife.coverage.json`、`wildlife.summary.json` 并执行短局与长局实机核对。
3. 核对确认后，使用 `sim.converted.pin_for_release(folder, rules, opening_book=..., rms_sources=..., relative_path=...)` 计算真实 `WildlifePin`（默认 `require_rms_source_check=True`）登记到 `sim/converted.py` 的 `WILDLIFE_DIGESTS`，并补充对照记录。

## 已知近似和未实现

- 没有对猛兽的攻击命令，单位只会自卫。城镇中心、箭塔等建筑不射击动物。
- PER 脚本能分辨动物资源点的来源，但看不到猛兽，也没有对应的威胁事实。
- 狩猎不检查弹道和遮挡，不计散布。对动物的伤害只用基础攻击减单一护甲，不使用成对攻击类别。
- 腐败从第一次采集开始，不从击倒时开始。
- 动物之间、动物与单位之间没有碰撞。
- 内置策略不会按危险程度挑选猎物，可能派少数村民打野猪并受损。
- 视野内的猎物不会成群受惊，也没有繁殖、尸体外观变化和物种特有技能。
- Rust 内核没有本模块的专用实现，行为由 Python 执行。

## 验收记录

2026-12-25，公开参考规则 `standard.json`、综合开局 `combined.json` 和自带演示参数，开阔陆地、双方内置 AI、900 秒，Python 引擎。数值只说明行为确实发生，不代表原版平衡。

| 种子 | 物种 | 放置 | 击倒 | 出手 / 咬击 | 已采食物 | 单位阵亡 |
| --- | --- | --- | --- | --- | --- | --- |
| 17 | 羊 | 12 | 不适用 | 不适用 | 844 | 0 |
| 17 | 鹿 | 8 | 0 | 0 / 0 | 0 | 0 |
| 17 | 西猯 | 4 | 2 | 40 / 40 | 337 | 7 |
| 17 | 狼 | 4 | 0 | 0 / 0 | 无食物 | 0 |
| 3 | 山羊 | 12 | 不适用 | 不适用 | 750 | 0 |
| 3 | 鹿 | 8 | 8 | 16 / 0 | 518 | 0 |
| 3 | 野猪 | 4 | 2 | 40 / 20 | 239 | 4 |
| 3 | 美洲豹 | 4 | 0 | 0 / 0 | 无食物 | 0 |

- 两局的世界审计和资源对账都没有错误。每个物种的剩余、已采和腐败食物之和等于放置总量。
- 两局中没有单位走进狼或美洲豹的范围。它们的追咬、脱离、返回和被士兵击倒由[最小场景测试](tests/test_wildlife.py)覆盖。
- 三种地形、2 到 4 席、各 6 个种子的生成抽查没有放不下的组。
- 使用公开替身的真实 Studio 服务逐拍推进同一局，正向和镜像换边的初态、终态摘要都与无界面批处理一致。
