# 多文明开局适配与升代依赖推进

[实现](progression.py) · [测试](tests/test_progression.py) · [对局集成测试](tests/test_progression_match.py) · [文明与科技](profiles.md) · [模拟器](README.md)

`sim/progression.py` 为扩展规则和自定义文明提供完全数据驱动的开局册适配与运行时前置规划。模块仅使用 Python 3.10+ 标准库与 `sim/` 既有接口，不写死任何文明或兵种名称，不读取裁判内部状态，也不修改输入规则或原始开局配置。

## 核心 API

### `prepare(rules, book, civ="") -> dict`

返回指定席位文明 `civ` 在 `rules` 下可直接执行的深拷贝开局册（兼容 `sim.openings.v1`）：

- **不可变性与旧配置兼容**：始终深拷贝 `book`，绝不修改原始字典或 `rules`。当 `civ == ""` 且规则不含文明、效果或 `requires_any`/`bypass_any`/`producers` 扩展（如内置 `reference.json`）时，直接返回与原配置完全一致的深拷贝。
- **替换与禁用**：先通过 `rules.profile(civ)` 解析 `replacements`（别名链）与 `disabled`，再按可达性处理 `base`、`worker`、`house`、`port`、`fisher`、`field`、`depots`、`start`、`develop`、`upgrades`、`plans` 和可选岛屿 `crossing`。
- **不同占地的可交付建筑与四资源覆盖**：当 `mill`、`lumber_camp`、`mining_camp` 等被禁用且无法写入同占地 `replacements` 时，自动按 `accepts`、陆地建筑、时代、成本和占地筛选可替代交付建筑（如占地 3 的粮仓或合并仓），并补全 `food`/`wood`/`gold`/`stone`（含石料）在 `depots` 与活跃 `labor` 对应 `develop` 中的可交付映射。
- **无房屋与免费人口**：若文明提供 `free_housing=True` 且禁用房屋，或存在替代人口建筑，自动替换或避免在开局中保留无效禁用建筑名，同时保持 `match._validate` 合法。
- **同类生产地与兵线回退**：若某兵种主生产建筑被禁用但 `producers` 中存在其他可达生产地，保留该兵种；若因升级科技被禁用导致高阶兵不可达，沿 `tech.upgrades` 逆向回退到可达基础兵线（如 `war_galley -> galley`）；若整个时代编成被清空，自动补入可达同介质作战单位。
- **禁用侦察兵与防高价赠兵**：当初始 `start` 中的非工人单位（如 `scout`）被禁用时：
  1. 优先遵循 `replacements`；
  2. 其次按 `book["fallbacks"]["start"]` / `book["fallbacks"]["types"]` 的配置顺序筛选；
  3. 未配置时仅自动匹配同组或具备高机动/高视野的廉价早期侦察单位；
  4. 所有回退候选均受时代、总成本、生命与攻击阈值保护，防止凭空赠予高价/高阶单位（如 `knight`）；若无合适候选则直接省去该初始单位。
- **升代前置补齐（`develop`）**：逐时代检查可达升代科技的固定 `requires`、去重后的 `requires_any`/`min_required` 以及 `bypass_any`。当别名折叠多个候选为同一建筑时严格按去重后的规范名计数；优先选择陆地可达、与 `labor` 采集权重匹配、总增量成本最低且拓扑有序的方案追加到对应 `develop` 槽位。若升代无可达路径，不崩溃也不追加无意义的半截前置。

### `next_actions(view, rules, book, plan=None, *, naval=None) -> tuple[str, ...]`

只读当前席位公开 `View`、规则、开局册和策略名 `plan`（缺省为 `book["default"]`），返回确定性的 `tuple[str, ...]`，列出当前最应该立刻补建的建筑名或立刻研究的科技名：

- **已完成与在途区分**：
  - `complete` 仅含 `view.techs` 与 `finished=True` 的己方建筑，用于判断某建筑/科技此刻是否真正解锁（含科技生产建筑已完工）；
  - `pending` 含未完工地基（`finished=False`）与已排入己方队列（`u.queue`）的科技，用于避免重复下达同一建筑/科技或在已有在途方案时额外建造冗余替代建筑。
- **优先级与覆盖范围**：
  1. 核心基地与工人生产前置（如被击毁时立即补建，仅返回当前时代合法可建建筑）；
  2. 人口缺口时的房屋（对 `free_housing=True` 文明与禁用无替代房屋自动跳过）；
  3. 升代缺失前置与升代科技本身（升代科技仅在工人达到 `plan["workers"][age]` 或无法继续造工时触发）；
  4. 当前时代 `develop` 与当前活跃采集资源对应的 `depots`（覆盖磨坊/伐木营/矿场等被击毁后的自动补建）；
  5. 海军转型：当 `naval=True` 或仅从 `view` 观察到水面资源、己方水体对象或可见/记忆中的水面单位时，规划港口、渔船、`fleet` 单位及其所需科技（如 `naval_drill`）和运输船；纯陆图不触发；
  6. 当前时代 `army` 单位的生产地与必需科技（含单位上的 `requires_any` 可选科技）；
  7. `book["upgrades"]` 中的可选升级。
- **不过早消耗升代资源**：当存在可达且未排队的下一代升代科技，且工人数量已达标（或处于 1–2 时代等待升代的可选升级阶段）时，先预留升代所需资源；与升代成本存在资源重叠的非前置动作，只有在 `view.stock` 扣除升代成本后的盈余仍能覆盖时才返回，纯木建筑（与食物/黄金升代成本无重叠）不受阻塞。
- **无可达路径与环路保护**：所有依赖搜索带访问环检测；若升代无可达路径，不阻塞当期军事/升级，也不预留无效升代预算。

## 稳定辅助 API

以下辅助符号均在 `__all__` 导出并保持稳定签名：

| 符号 | 用途 |
|---|---|
| `DependencyPlan` | 不可变数据类，包含 `target`、`steps`（全部缺失建筑/科技）、`actionable`（此刻可立即建造/研究的子集）、`cost`、`seconds` |
| `plan_step(view, rules, book, plan=None, *, naval=None, profile=None, cache=None)` | 控制器本地缓存版决策接口，返回 `(actions, age_target, age_ready_to_save, next_cache)`；缓存为纯不可变元组，仅存于控制器实例，不影响 `deepcopy` 与会话复现 |
| `progression_enabled(rules, book, civ="")` | 按 `book["progression"]["enabled"]`（若显式配置）或是否启用文明/扩展规则判断是否激活运行时推进逻辑 |
| `plan_target(target, rules, *, civ="", researched=(), disabled=(), complete=(), pending=(), max_age=1, allow_water=True, labor=None, stock=None, prefer=())` | 为任意建筑、兵种或科技求解最低成本的可达前置链；无路径或成环时返回 `None` |
| `next_age_plan(view, rules, book=None, *, naval=None, prefer=())` | 基于 `View` 求解下一时代升代科技的 `DependencyPlan`；已满时代、已在途或无可达路径时返回 `None` |
| `age_techs(rules, age, *, civ="", researched=(), disabled=())` | 按确定顺序返回从 `age` 升至 `age + 1` 的全部未禁用升代科技 |
| `reachable_items(rules, civ="", *, max_age=None, allow_water=True, base="town_center", start=())` | 计算指定文明在规则下不动点可达的全部类型与科技集合 |

## 可选配置化回退（`book["fallbacks"]`）

可在开局册中增加可选顶层字段 `fallbacks`（不破坏 `sim.openings.v1` 校验）：

```json
{
  "fallbacks": {
    "start": {
      "scout": ["eagle_scout", "spearman"]
    },
    "depots": {
      "food": ["granary", "mill"]
    },
    "types": {
      "stable": ["barracks"]
    },
    "roster": {
      "knight": ["swordsman"]
    },
    "start_cost_ratio": 1.1,
    "start_max_age": 2
  }
}
```

- 将某初始单位映射为 `[]` 或 `null` 表示显式省去该初始单位。
- `start_cost_ratio`（默认 `1.1`）与 `start_max_age`（默认原初始单位时代）约束 `start` 回退候选，防止赠予高价或高时代兵种。

## 常规对局接入与开关（`book["progression"]`）

`sim/match.py` 与 `sim/settlement.py` 已内置常规局接入，并保持原版 `openings.json` 与基础 `reference.json` 行为逐事件/摘要完全不变：

1. **逐席位开局适配（`sim/match.py`）**：`match.setup` 对每个席位独立调用 `seat_book = prepare(rules, book, slot.civ)` 深拷贝适配，校验后按 `seat_book["base"]` 与 `seat_book["start"]` 出生初始单位，并将 `seat_book` 传给该席位控制器（包括 `Governor` 与岛屿派生类 `IslandGovernor`）。原始 `book` 不被修改，不同席位互不串扰。
2. **运行时决策开关（`book["progression"]["enabled"]`）**：
   - 未配置 `progression` 时，仅在席位指定了 `civ` 或 `rules` 含文明/扩展依赖（`extended`、`requires_any`、`bypass_any`、`producers`）时自动启用；基础无扩展 `reference.json` 且 `civ=""` 时保持关闭并走原有逻辑。
   - 可在开局册中显式配置 `{"progression": {"enabled": true}}` 在基础规则上主动启用，或 `{"progression": {"enabled": false}}` 显式关闭。不写死任何文明名。
3. **控制器内缓存与低开销（`sim/settlement.py`）**：
   - `Decisions.__init__` 复用控制器已缓存的 `gov._profile`，并通过 `plan_step(..., cache=gov._progression_cache)` 在控制器实例内缓存结构化规划结果，仅在建筑完工/在建集合、科技/时代、工人达标、住房需求或未覆资源状态变化时重算，普通经济帧只做 O(候选数) 的预算过滤，避免每拍重算科技树。
   - 不使用全局缓存；缓存仅含不可变元组/集合，安全支持 `deepcopy`、`Session.save`/`load`/`fork` 与确定性重放，且不改动 `Governor.__init__` 签名与成员初始化。
4. **建造与研究优先级**：
   - `Decisions.build()` 启用时以 `progression` 替代初始 `develop` 列表，优先补齐缺失核心基地、紧急未覆资源交付点（木/食/金/石）、升代前置与当前时代建筑/营地，避免对已建、在建地基或前置未完工建筑重复下单。
   - `Decisions.produce()` 启用时按可达升代目标（而非仅按固定扫描首个升代科技）尝试队列升代并在前置就绪/在建时预留资源；按优先级尝试研究单位解锁科技与升级，不会因不可达升代阻塞当期升级或反复发出资源/前置不足的无效指令。

## 验证与已知限制

运行专项离线测试与完整模拟器测试（独立于私有目录与训练代码）：

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_progression*.py' -v
python3 -E -S -B -m unittest discover -s sim/tests -q
```

已知边界：
- 本模块与接入改动仅覆盖逐席位开局适配和建筑/科技前置规划，不改动建筑选址、海岸判定、营地扩张距离、战斗微操或物理内核。
- 当规则把全部陆地升代路径禁用且仅保留需石料的 `bypass_any`（如 `castle`）时，规划器会选择该唯一可达路径并保证石料交付建筑可用，但是否分配石料采集权重仍由开局册 `labor` 决定。
- `IslandGovernor` 的渡海编组仍沿用 `islands.py` 既有逻辑；若自定义文明禁用全部运输船且显式配置了 `crossing`，`prepare` 会自动关闭渡海以避免无效造船。
- `next_actions` / `plan_step` 仅读取单帧公开 `View`，不读取裁判内部状态或未见信息。
