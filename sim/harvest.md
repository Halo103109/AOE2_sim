# 独立采集来源、腐败与可替换资源规则

[模块](harvest.py) · [测试](tests/test_harvest.py) · [模拟器](README.md)

`sim/harvest.py` 提供可插拔的采集来源规则与守恒核账模块，用于区分同资源（如多种 `food` 来源）的单位准入、初始准备工时、采集速率倍率及随开采启动的腐败损耗，同时不修改既有 `Node` 结构，未注册节点保持原有行为。核心仅依赖 Python 3.10+ 标准库与 `sim/` 既有模块。

## 快速复现

从 `sim/` 上级目录运行离线单测（不依赖外部包、游戏或网络）：

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_harvest*.py' -v
```

## JSON 配置格式 (`sim.harvest.v1`)

`Harvest(config)` 接收满足 `sim.harvest.v1` 的 JSON 字典（也可通过 `Harvest.load(path)` 读取 JSON 文件，`default_config()` 返回下列示例的副本）。下列数值均为未做实机校准的演示参数，可按实验自由替换。

```json
{
  "schema": "sim.harvest.v1",
  "label": "research-harvest-1 (illustrative, uncalibrated)",
  "sources": {
    "berry": {
      "kinds": ["food"],
      "medium": "land",
      "gatherers": ["villager"],
      "prep_seconds": 0,
      "rate_multiplier": 0.9,
      "decay_start": "none",
      "decay_rate": 0
    },
    "farm": {
      "kinds": ["food"],
      "medium": "land",
      "gatherers": ["villager"],
      "prep_seconds": 0,
      "rate_multiplier": 1.0,
      "decay_start": "none",
      "decay_rate": 0
    },
    "herd": {
      "kinds": ["food"],
      "medium": "land",
      "gatherers": ["villager"],
      "prep_seconds": 1.0,
      "rate_multiplier": 1.05,
      "decay_start": "after_prep",
      "decay_rate": 0.25
    },
    "hunt": {
      "kinds": ["food"],
      "medium": "land",
      "gatherers": ["villager"],
      "prep_seconds": 2.5,
      "rate_multiplier": 1.28,
      "decay_start": "after_prep",
      "decay_rate": 0.4
    },
    "shore_fish": {
      "kinds": ["food"],
      "medium": "water",
      "gatherers": ["villager", "fishing_ship"],
      "prep_seconds": 0,
      "rate_multiplier": 1.25,
      "gatherer_multipliers": {"villager": 1.15, "fishing_ship": 1.35},
      "decay_start": "none",
      "decay_rate": 0
    },
    "deep_fish": {
      "kinds": ["food"],
      "medium": "water",
      "gatherers": ["fishing_ship"],
      "prep_seconds": 0,
      "rate_multiplier": 1.5,
      "decay_start": "none",
      "decay_rate": 0
    },
    "forest": {
      "kinds": ["wood"],
      "medium": "land",
      "gatherers": ["villager"],
      "prep_seconds": 2.0,
      "rate_multiplier": 1.0,
      "decay_start": "none",
      "decay_rate": 0
    },
    "gold_vein": {
      "kinds": ["gold"],
      "medium": "land",
      "gatherers": ["villager"],
      "prep_seconds": 0,
      "rate_multiplier": 1.0,
      "decay_start": "none",
      "decay_rate": 0
    },
    "stone_vein": {
      "kinds": ["stone"],
      "medium": "land",
      "gatherers": ["villager"],
      "prep_seconds": 0,
      "rate_multiplier": 1.0,
      "decay_start": "none",
      "decay_rate": 0
    }
  }
}
```

### 字段与校验规则

每个来源条目支持以下字段，任何未知键、越界值、布尔冒充数字、非有限数（`NaN`/`Inf`）或自相矛盾配置均抛出 `ValueError`：

| 字段 | 含义 | 约束与默认值 |
|---|---|---|
| `kind` / `kinds` | 允许绑定的资源种类 | 二选一必填，不可同写；值须属于 `("food", "wood", "gold", "stone")` 且去重非空 |
| `medium` | 资源点介质 | 默认 `"land"`，仅允许 `"land"` 或 `"water"` |
| `gatherers` | 允许采集的单位类型名列表 | 可选，默认 `None`（沿用单位 `gathers` 与介质匹配）；若提供则须为非空去重字符串列表 |
| `prep_seconds` | 初始准备工时（人·秒） | 默认 `0`，须为 `>= 0` 有限数；多人协作按总工时推进，中断后保留剩余工时 |
| `rate_multiplier` | 采集速度倍率 | 默认 `1.0`，须为 `> 0` 有限数 |
| `gatherer_multipliers` | 可选的按采集者覆盖倍率字典 | 键须在 `gatherers` 允许范围内，值须为 `> 0` 有限数 |
| `decay_start` | 腐败起点 | 默认 `"none"`，可选 `"none"`、`"on_register"`（注册即开始）、`"on_harvest"`（首次有人开工）、`"after_prep"`（准备工时完成） |
| `decay_rate` | 腐败速率（单位/秒） | 默认 `0`，须 `>= 0`；`decay_start == "none"` 时必须为 `0`，非 `"none"` 时必须 `> 0` |

## 公开接口与主控接入流程

### 核心方法

- `Harvest(config)` / `Harvest.load(path)`：校验并冻结配置，生成 `fingerprint`。外部修改原 `config` 字典不会影响实例。
- `register(w, node, source)`：在 `nid = w.resource(...)` 之后以已创建的 `Node` 对象 `w.nodes[nid]` 调用，校验节点存在于 `w.nodes`、未重复注册且 `node.kind` 与 `node.medium` 兼容配置。不向 `Node` 添加字段，也不修改视野或玩家记忆。
- `source(node_id) -> str | None`：裁判侧按内部 `node_id` 查询来源标识，未注册返回 `None`。
- `allowed(w, u, node) -> bool`：判断单位 `u` 是否可采集 `node`。未注册节点等价于既有规则（非建筑、未装载、已完工、`node.kind in spec.gathers` 且 `node.medium == spec.medium`）。已注册节点按配置的 `kinds`、`medium` 与 `gatherers` 判定，且不检查场外动态余量 `node.amount`，避免下单阶段泄露隐藏信息。
- `work(w, u, node, base) -> int`：返回本拍贡献的非负整数微单位，`base` 为原有 `round(rate * 1_000_000)` 整数。未注册节点返回 `base`（若 `node.amount <= 0` 或不可采返回 `0`）。已注册节点按精确有理数扣减准备工时（每名在场采集者每拍扣 `1/hz` 人·秒），在准备完成的同一拍只给完成那名采集者按剩余比例折算有效工作量，并按 `decay_start` 激活腐败。**本方法不扣减 `node.amount`，也不修改 `u.work` 或 `u.cargo`，由主控统一换算与记账，勿重复扣减。**
- `finish(w) -> tuple[dict, ...]`：每拍末尾调用，按 `node_id` 升序结算已激活节点的腐败与枯竭事件（同拍幂等，不重复扣减）。腐败扣减以 `min(node.amount, whole)` 截断，绝不产生负数；余量变化时标记 `w._dirty = True`（仅视野内席位在下次 `observe` 时更新）。在 `w.event(...)` 中记录裁判事件：
  - `harvest_decay(actor=node.id, source=..., resource=..., amount=..., remaining=...)`
  - `harvest_depleted(actor=node.id, source=..., resource=..., cause="harvest"|"decay", collected=..., decayed=...)`

### 核账回调与守恒检查（新增接口）

为在不修改 `Node` 且由主控负责扣库存的前提下完成复式核账，模块提供以下可选回调与审计方法：

- `on_collect(w, u, node, units)`：主控完成 `n.amount -= units` 与 `u.cargo += units` 后调用，登记 `collected` 及分席位 `collected_by_owner`。绝不重复扣减 `node.amount`。不调用时采集与腐败照常运行，但 `audit(w)` 会因缺少 `collected` 记录报守恒不符。
- `on_renew(w, node, added)`：已注册农田等可补种节点在主控补满后调用，累计 `renewed` 并重置枯竭、准备工时与腐败状态。
- `on_destroy(w, node, lost)`：已注册供应建筑被摧毁清零库存后调用，累计 `destroyed` 并标记枯竭。
- `audit(w)`：核对全部世界节点 `node.amount >= 0`，并对全部已注册节点校验守恒等式：
  `initial_amount + renewed == node.amount + collected + decayed + destroyed`
  与 `sim.economy.audit(w)` 联合调用即可验证从地图资源点到腐败、携带、遗失与入库库存的全链路守恒。

### 快照、序列化与视野安全辅助

- `state() -> dict`：返回全新、纯 JSON 原语的完整状态字典（schema `sim.harvest.state.v1`，含 `config_fingerprint`、精确有理数分子/分母对、每节点统计及拍内暂态）。修改返回值不影响内部状态。
- `Harvest.from_state(config, state)` / `load_state(state)`：严格校验指纹、schema、每项字段及字段间一致性（剩余准备工时不超过配置、腐败余数小于 1、激活/枯竭标记与起始拍成对等）后原子恢复状态；失败不破坏现有状态。
- `fork()` / `deepcopy((w, harvest))`：支持内存分支复制，互不污染。
- `checksum() -> str`：返回 `sim.rules.digest(self.state())` 摘要。
- `observed_sources(w, owner) -> dict[int, str]`：仅返回 `owner` 已在 `w.players[owner].resources` 见过的节点来源，键为本席本地负整数句柄（`-1, -2, ...`），绝不暴露内部 `node.id` 或雾中未见资源。

### 主控接入示意

```python
# 1. 下单阶段：先通过席位本地句柄查 p.resources，再调用 harvest.allowed(w, u, node)
# 2. 采集阶段（_collect 内）：
base = round(w.players[u.owner].rates[n.kind] * 1_000_000)  # 与 economy._collect 一致的分席速率
u.work += harvest.work(w, u, n, base)
units = min(n.amount, s.capacity - u.cargo, u.work // (w.hz * 1_000_000))
if units:
    u.work -= units * w.hz * 1_000_000
    u.cargo_kind = n.kind
    u.cargo += units
    n.amount -= units
    w.players[u.owner].log_cost("collected", _bundle(n.kind, units))
    harvest.on_collect(w, u, n, units)
# 3. 拍末阶段：
harvest.finish(w)
```

## 边界与限制

- 区域移动、寻路与下单路由仍由主控负责；本模块不修改 `sim/economy.py`、`sim/world.py`、`sim/model.py` 等公共文件。
- 准备工时与腐败累计均以精确有理数 `Fraction` 表示，配置数值按 `1e-6` 量化。在采集者于同一拍边界开工、经过相同时间时，各节点的剩余量、采集量、腐败量和余数跨 `hz` 一致（测试覆盖 1、2、4、5、8、10 Hz）。
- 多人同拍完成准备时，节点总工作量精确，但完成那一拍的折算工作量按主控遍历单位的确定顺序归给跨过零点的那名采集者；`after_prep` 腐败按全员并行折算起点。若各人倍率不同，个人产出可能因 `hz` 有微单位级差异，节点守恒不受影响。
- 腐败只在拍末 `finish(w)` 结算；同拍被采走与腐败竞争时以 `min(node.amount, whole)` 截断，不产生负数。
- `source(node_id)` 与 `state()` 属于裁判侧接口，控制器只应读取 `View` 或经视野过滤的 `observed_sources(w, owner)`。
