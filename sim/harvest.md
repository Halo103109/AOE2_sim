# 独立采集来源、腐败与可替换资源规则

[模块](harvest.py) · [系统分派](systems.md) · [测试](tests/test_harvest.py) · [整合测试](tests/test_integrated_economy.py) · [模拟器](README.md)

`sim/harvest.py` 提供可插拔的采集来源规则与守恒核账模块，用于区分同资源（如多种 `food` 来源）的单位准入、初始准备工时、采集速率倍率及随开采启动的腐败损耗。模块已通过 `World(..., systems={"harvest": ...})` 接入 `World`、`economy` 与 `Session`，同时不修改既有 `Node` 结构，未注册节点保持原有行为。核心仅依赖 Python 3.11+ 标准库与 `sim/` 既有模块。

## 成熟速度、可采量与总余额

可在任意一个采集来源中单独配置 `growth`。下面的合成例子演示怎样限制单位时间能收的粮食。`farm_sources` 仍控制新造的资源建筑绑定到哪个来源。

```python
from sim.harvest import default_config

harvest = default_config()
harvest["farm_sources"] = {"farm": "farm"}
harvest["sources"]["farm"]["growth"] = {
    "rate": 0.4,
    "capacity": 15,
    "initial": 0,
    "civilizations": {"agrarian": 1.1},
}
```

- `rate` 表示每模拟秒从现有余额中变成可采的数量。`capacity` 是同一地点最多能留存的成熟数量，`initial` 是刚注册或付费续种时的可采量，缺省为零。它们均不改变这块地的总量和工人的携带量。
- 工人离开时继续成熟，最多积到容量或剩余总量。工人回来后能按自身任务速度收走积攒的部分。若成熟量不足，工作进度上限也随之降低。只有整单位收走时才从总量扣除，只有交付后才增加库存。
- `civilizations` 可按生产建筑的所有者乘算产出速度。无主的公共资源点不继承采集者的文明。多个工人共享同一个节点的时钟。腐败、耗尽、拆毁均限制可采量，付费续建从新的初始可采量开始。
- 使用有理数记录成熟进度。已有来源不配置 `growth` 时不改变行为、指纹或存档字段。`ripe` 存档值依次为最后一拍、当前成熟数量的分子和分母。

以上是可替换的离线规则。初始可采量、田内行走和真实首批交货时间仍需游戏校准。见[实现](growth.py)和[真实订单测试](tests/test_growth.py)。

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
| `yield_ratios` | [资源消耗与装载比例](work-yield.md) | 按工种配置 `consumed`、`carried` 和劳动口径 `labor`。不可与 `growth` 同用。缺省按 1 比 1 结算 |
| `gatherer_capacities` | 可选的按采集者覆盖携带上限字典 | 缺省为空（沿用单位 `capacity`）；键须在 `gatherers` 允许范围内，值须为正整数（拒绝 `bool`）；给出该来源的绝对携带上限，为空时导出省略，不改变旧配置导出值与指纹 |
| `decay_start` | 腐败起点 | 默认 `"none"`，可选 `"none"`、`"on_register"`（注册即开始）、`"on_harvest"`（首次有人开工）、`"after_prep"`（准备工时完成） |
| `decay_rate` | 腐败速率（单位/秒） | 默认 `0`，须 `>= 0`；`decay_start == "none"` 时必须为 `0`，非 `"none"` 时必须 `> 0` |

通过 `World(..., systems={"harvest": settings})` 挂接时由 `Harvest.from_settings(settings)` 解析。`settings` 须为内联 JSON 字典或 `null`（不接受文件路径字符串，不读文件），传入 `null`、`{}` 或只含 `farm_sources` 时自动采用 `default_config()`。可选键 `farm_sources` 为 `{供给建筑名: 来源名}` 映射，在 `World` 建立席位后由 `Harvest.bind(w)` 核对键名须属于 `w.rules.supplies` 且对应来源接受该建筑的资源与介质，非法时抛出 `ValueError`。

## 公开接口与 World 接线

### 核心方法

- `Harvest(config)`、`Harvest.load(path)` 与 `Harvest.from_settings(settings)` 校验并冻结配置，生成 `fingerprint`，外部修改原 `config` 字典不会影响实例。配置不合法时抛出 `ValueError`。
- `bind(w)` 与 `check(source, kind, medium)` 分别核对 `farm_sources` 与单个节点的来源、资源种类及介质兼容性，无副作用，非法时抛出 `ValueError`。
- `register(w, node, source)` 在节点创建后将其与来源绑定，校验节点存在于 `w.nodes`、未重复注册且种类与介质兼容，非法时抛出 `ValueError`。不向 `Node` 添加字段，也不修改视野或玩家记忆。
- `source(node_id) -> str | None` 供裁判侧按内部 `node_id` 查询来源标识，未注册返回 `None`。
- `allowed(w, u, node) -> bool` 判断单位 `u` 是否可采集 `node`。未注册节点等价于既有规则（非建筑、未装载、已完工、`node.kind in spec.gathers` 且 `node.medium == spec.medium`）。已注册节点按配置的 `kinds`、`medium` 与 `gatherers` 判定，不检查场外动态余量 `node.amount`，避免下单阶段泄露隐藏信息。`economy.command` 中被本方法拒绝的 `gather` 命令返回 `"unknown_resource"`。
- `capacity(u, node, base) -> int` 返回单位 `u` 采集 `node` 时的正整数携带上限，`base` 须为正整数（拒绝 `bool`）。未注册节点或来源未配置该单位的 `gatherer_capacities` 时返回 `base`，否则返回来源配置的绝对上限。`economy._collect` 仅通过 `_tracked(w, n)` 对已注册节点接入该上限用于回仓判定与本拍最多开采量；换岗到更低上限来源时不会修剪或丢弃已超上限的整数货物，而是先将现有货物完整交付（仍遵循交付占一拍契约）。
- `work(w, u, node, base) -> int` 返回本拍贡献的非负整数微单位，`base` 为原有 `round(rate * 1_000_000)` 整数。未注册节点返回 `base`（若 `node.amount <= 0` 或不可采返回 `0`）。已注册节点按精确有理数扣减准备工时（每名在场采集者每拍扣 `1/hz` 人·秒），在准备完成的同一拍只给完成那名采集者按剩余比例折算有效工作量，并按 `decay_start` 激活腐败。**本方法不扣减 `node.amount`，也不修改 `u.work` 或 `u.cargo`，由 `economy._collect` 统一换算与记账。**
- `finish(w) -> tuple[dict, ...]` 在每拍末尾由 `Systems.settle` 调用，按 `node_id` 升序结算已激活节点的腐败与枯竭事件（同拍幂等，不重复扣减，遇到负余量抛出 `AssertionError`）。腐败扣减以 `min(node.amount, whole)` 截断，绝不产生负数，余量变化时标记 `w._dirty = True`（仅视野内席位在下次 `observe` 时更新）。在 `w.event(...)` 中记录裁判事件 `harvest_decay`（负载含 `source`、`resource`、`amount`、`remaining`）与 `harvest_depleted`（负载含 `source`、`resource`、`cause`、`collected`、`decayed`）。

### 核账回调、守恒与 World 接线

`World(..., systems={"harvest": ...})` 已在 `sim/world.py`、`sim/systems.py` 与 `sim/economy.py` 中完整接入下列钩子（独立单测仍可直接调用）。

- `World.resource(..., source=None)` 与场景 `nodes` 的 `"source"` 字段在创建节点前先经 `Harvest.check` 校验，未启用采集系统或校验失败时抛出 `ValueError` 且不改动 `w.nodes` 与节点序号。农田未显式指定 `source` 时取 `farm_sources[建筑名]`。
- `on_collect(w, u, node, units)` 在 `economy._collect` 扣减 `n.amount` 并增加 `u.cargo` 后调用，登记 `collected` 及分席位 `collected_by_owner`，绝不重复扣减 `node.amount`。
- `on_renew(w, node, added)` 在 `economy.plan` 完成已注册农田续种后调用，累计 `renewed` 并重置枯竭、准备工时与腐败状态。建成农田与续种自动分配采集时同时更新 `u.mine` 并清零小数 `u.work`（续种时清除旧作物进度），保留整数货物。
- `on_destroy(w, node, lost)` 在 `economy.on_death` 清零已注册供给建筑库存处调用一次（不经 `on_removed`，避免与投降清除重复记账），累计 `destroyed` 并标记枯竭。
- `audit(w)` 已接入 `economy.audit(w)`，核对全部世界节点 `node.amount >= 0` 并校验已注册节点守恒等式 `initial_amount + renewed == node.amount + collected + decayed + destroyed`，不符时抛出 `AssertionError`。
- `World.observe(owner)` 在 `SystemsView.harvest_sources` 中暴露经 `observed_sources(w, owner)` 过滤的 `(本席资源句柄, 来源名)`，`World.checksum()` 包含 `Harvest.state()`。

### 快照、序列化与视野安全辅助

- `state() -> dict` 返回全新、纯 JSON 原语的完整状态字典（schema 为 `sim.harvest.state.v1`，含 `config_fingerprint`、精确有理数分子分母对、每节点统计及拍内暂态），修改返回值不影响内部状态。
- `Harvest.from_state(config, state)` 与 `load_state(state)` 严格校验指纹、schema、每项字段及字段间一致性（剩余准备工时不超过配置、腐败余数小于 1、激活和枯竭标记与起始拍成对等）后原子恢复状态，失败时抛出 `ValueError` 且不破坏现有状态。
- `fork()` 与 `deepcopy((w, harvest))` 支持内存分支复制，互不污染。
- `checksum() -> str` 返回 `sim.rules.digest(self.state())` 摘要。
- `observed_sources(w, owner) -> dict[int, str]` 仅返回 `owner` 已在 `w.players[owner].resources` 见过的节点来源，键为本席本地负整数句柄（`-1, -2, ...`），绝不暴露内部 `node.id` 或雾中未见资源。

## 边界与限制

- 区域移动、寻路与下单路由仍由 `World`、`economy` 与 `combat` 负责，本模块不向 `Node` 增加字段。可采伐树木的动态阻挡与清除已由 `World` 与 `sim/passage.py`（`Passage`）接入：通过 `World.resource(..., blocks=True)` 经 `Passage.validate` / `Passage.register` 写入物理 `w.grid.forest`；每拍 `World.step` 在 `_finish()` 之后调用 `Passage.harvested(w)`，当阻塞树木余量清零时发出 `tree_cleared` 并调用 `w.grid.set_forest` 释放物理通行；各席寻路图 `w.routes[owner].forest` 由 `World._refresh` 调用 `Passage.update` 按本席观测记忆同步，实际移动由 `combat.travel` / `combat._sidestep` / `combat.move` 经 `World.travel_grid(owner)` 判定。`Harvest` 本身仍不直接修改 `Grid.forest`。
- 准备工时与腐败累计均以精确有理数 `Fraction` 表示，配置数值按 `1e-6` 量化。在采集者于同一拍边界开工、经过相同时间时，各节点的剩余量、采集量、腐败量和余数跨 `hz` 一致（测试覆盖 1、2、4、5、8、10 Hz）。
- 多人同拍完成准备时，节点总工作量精确，但完成那一拍的折算工作量按主控遍历单位的确定顺序归给跨过零点的那名采集者；`after_prep` 腐败按全员并行折算起点。若各人倍率不同，个人产出可能因 `hz` 有微单位级差异，节点守恒不受影响。
- 腐败只在拍末 `finish(w)` 结算；同拍被采走与腐败竞争时以 `min(node.amount, whole)` 截断，不产生负数。
- `source(node_id)` 与 `state()` 属于裁判侧接口，控制器只应读取 `View` 或经视野过滤的 `observed_sources(w, owner)`。
