# 多文明开局适配与升代依赖推进

[实现](progression.py) · [测试](tests/test_progression.py) · [文明与科技](profiles.md) · [模拟器](README.md)

`sim/progression.py` 为扩展规则和自定义文明提供完全数据驱动的开局册适配与运行时前置规划。模块仅使用 Python 3.10+ 标准库与 `sim/` 既有接口，不写死任何文明或兵种名称，不读取裁判内部状态，也不修改输入规则或原始开局配置。

## 核心 API

### `prepare(rules, book, civ="") -> dict`

返回指定席位文明 `civ` 在 `rules` 下可直接执行的深拷贝开局册（兼容 `sim.openings.v1`）：

- **不可变性与旧配置兼容**：始终深拷贝 `book`，绝不修改原始字典或 `rules`。当 `civ == ""` 且规则不含文明、效果或 `requires_any`/`bypass_any`/`producers` 扩展（如内置 `reference.json`）时，直接返回与原配置完全一致的深拷贝。
- **替换与禁用**：先通过 `rules.profile(civ)` 解析 `replacements`（别名链）与 `disabled`，再按可达性处理 `base`、`worker`、`house`、`port`、`fisher`、`field`、`depots`、`start`、`develop`、`upgrades`、`plans` 和可选岛屿 `crossing`。
- **不同占地的可交付建筑**：当 `mill`、`lumber_camp`、`mining_camp` 等被禁用且无法写入同占地 `replacements` 时，自动按 `accepts`、陆地建筑、时代、成本和占地筛选可替代交付建筑（如占地 3 的粮仓或合并仓），同步更新 `depots` 与 `develop`。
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

## 在 `setup` 与 `Decisions` 中接入

以下示例展示主控或后续主线整合时如何分别在开局阶段与单步决策阶段调用本模块，且保持席位之间完全隔离：

### 1. 在 `match.setup` 中按席位准备开局册

```python
from sim.match import _validate, openings
from sim.progression import prepare

base_book = openings(book)
for slot, plan in zip(slots, plans):
    # 每个席位单独深拷贝并适配，不污染 base_book 与其他席位。
    seat_book = prepare(rules, base_book, slot.civ)
    _validate(seat_book, rules, [plan])

    k = slot.id
    x, y = homes[k]
    orient = slot.facing
    w.spawn(k, seat_book["base"], (x, y))
    for name, dx, dy in seat_book["start"]:
        w.spawn(k, name, (x + orient * dx, y + dy))
    # ... 布置资源点后，将 seat_book 交给本席位控制器：
    control[k] = policy(grid.rows, rules, seat_book, plan, homes[k], rivals, cfg.cap, orient)
```

### 2. 在 `Governor` / `Decisions` 中调用 `next_actions`

```python
from sim.progression import next_actions
from sim.settlement import Decisions, Governor


class ProgressionDecisions(Decisions):
    def __init__(self, gov, view):
        super().__init__(gov, view)
        # 仅传入公开 View、规则、本席位开局册与策略名；shore 可作为可选提示。
        self.suggestions = next_actions(
            view,
            gov.rules,
            self.book,
            gov.name,
            naval=bool(gov.shore),
        )

    def build(self):
        # 将建议中缺失或被击毁的建筑前置并入当前时代候选。
        extra = [n for n in self.suggestions if n in self.types and n not in self.book["develop"][self.age]]
        if extra:
            self.book = {**self.book, "develop": list(self.book["develop"])}
            self.book["develop"][self.age] = [*self.book["develop"][self.age], *extra]
        super().build()

    def produce(self):
        # 优先尝试队列建议中的升代科技与单位解锁科技（已包含升代资源保护）。
        for name in self.suggestions:
            if name in self.techs:
                self.queue(name)
        super().produce()


class ProgressionGovernor(Governor):
    def __call__(self, view):
        return ProgressionDecisions(self, view).orders()
```

## 验证与已知限制

运行专项离线测试（独立于私有目录与训练代码）：

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_progression*.py' -v
```

已知边界：
- 本模块只负责数据驱动的开局适配与建筑/科技前置规划，不改变建筑选址寻路、战斗微操或物理内核。
- 当自定义规则把全部陆地升代路径禁用且仅保留昂贵石料 `bypass_any`（如 `castle`）时，规划器会如实选择该唯一可达路径，但是否额外调整 `labor` 的石料采集权重仍由调用方开局策略决定。
- `next_actions` 只读取单帧公开 `View`，无法预知对手隐藏动作，也不会读取裁判回执。
