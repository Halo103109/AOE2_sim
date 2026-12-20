# 地图据点与圣物目标模块

[实现](objectives.py) · [系统分派](systems.md) · [测试](tests/test_objectives.py) · [目标整合测试](tests/test_integrated_goals.py) · [模拟器](README.md)

离线可配置的地图目标模块，负责地图据点占领与争夺、圣物拾取、运送、存放、放下与丢失，以及持续控制计时和可选被动资源收入。已通过 `World(..., systems={"objectives": config})` 接入 `World`、`Session` 与 `economy.audit`（未显式配置 `endgame` 时会自动挂接 `Endgame({})`）。普通胜负、奇观与最终结局优先级由外层 `World` 和 `Endgame` 决定，本模块永不改写 `w.outcome`，仅在 `finish(w)` 返回本拍达标的 `slot.side` 集合。

## 快速复现

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_objectives*.py' -v
```

仅使用 Python 3.10+ 标准库与 `sim/` 现有内核，不依赖外部服务、游戏本体或训练包，可随 `sim/` 整体复制独立运行。

## JSON 配置格式（`sim.objectives.v1`）

```json
{
  "schema": "sim.objectives.v1",
  "sites": [
    {
      "id": 1,
      "pos": [16.0, 12.0],
      "radius": 3.0,
      "capture_s": 5.0,
      "decap_s": 5.0,
      "income": [0, 0, 0, 0]
    }
  ],
  "site_rules": {
    "radius": 3.0,
    "capture_s": 5.0,
    "decap_s": 5.0,
    "required": 1,
    "hold_s": 30.0,
    "contest_mode": "pause",
    "loss_mode": "reset",
    "require_presence": false,
    "allow_buildings": false,
    "unit_kinds": [],
    "income": [0, 0, 0, 0]
  },
  "relics": [
    {
      "id": 1,
      "pos": [10.5, 12.5]
    }
  ],
  "relic_rules": {
    "carriers": ["villager"],
    "depositories": ["town_center"],
    "capacity": null,
    "pickup_reach": 0.9,
    "store_reach": 0.9,
    "pickup_tie": "id",
    "required": 1,
    "hold_s": 30.0,
    "loss_mode": "reset",
    "income": [0, 0, 0, 0]
  }
}
```

### 字段说明

- `schema`：可选；若提供必须为 `"sim.objectives.v1"`。顶层及各子节均拒绝未知键。
- `sites`：据点列表，每项必填正整数 `id`（唯一）与二维非负有限坐标 `pos`。`radius`（默认继承 `site_rules.radius`）、`capture_s`、`decap_s`（缺省等于 `capture_s`）与 `income` 可逐点覆盖。
- `site_rules`：
  - `required`：同一 `slot.side` 同时控制多少座据点才推进计时；缺省为全部据点数量，超过据点总数时报错。
  - `hold_s`：达标所需持续控制秒数；`null` 表示不触发据点达标。
  - `contest_mode`：`"pause"`（默认，争夺时暂停占领进度与持点计时）或 `"reset"`（争夺时清零未完成占领进度与持点计时）。
  - `loss_mode`：`"reset"`（默认，失点后清零计时）或 `"pause"`（保留已累计计时）。
  - `require_presence`：默认 `false`（占领后可离开并保持归属）；设为 `true` 时需持续驻留才计入持点。
  - `allow_buildings` / `unit_kinds`：默认仅机动单位可占领与争夺；`unit_kinds` 非空时限定兵种名（须存在于 `w.rules.types`）。
  - `income`：可选每秒被动供金向量 `[food, wood, gold, stone]` 或资源字典，默认全 0（不供金）。控制且未受扰动时按 `slot.side` 的存活席位逐拍定点累计，整格入库。
- `relics`：圣物列表，每项必填正整数 `id`（唯一）与二维坐标 `pos`（须位于 `w.grid` 陆地 `.`）。
- `relic_rules`：
  - `carriers` / `depositories`：配置圣物存在时均必填非空列表。`carriers` 须为 `w.rules.types` 中 `footprint == 0` 的机动单位，`depositories` 须为 `footprint > 0` 的建筑。
  - `capacity`：每座存放建筑的圣物上限，`null` 表示不限，或正整数。
  - `pickup_reach` / `store_reach`：拾取与交付距离阈值（格，须 `> 0`，默认 `0.9`）。
  - `pickup_tie`：多人同拍等距争抢时的裁决方式：`"id"`（默认，先比距离，完全等距按单位 ID 稳定裁决，与意图字典顺序无关）、`"rng"`（使用 `w.rng` 按种子确定性抽签）或 `"contest"`（不同阵营完全等距时本拍僵持不拾取）。
  - `required` / `hold_s` / `loss_mode`：同队（同 `slot.side`）合并统计已存放在本方已完成建筑内的圣物数，达到 `required` 后开始计时；仅携带在身上不计分、不推进计时。
  - `income`：每件已存放圣物对存放建筑所属席位的每秒被动供金，默认全 0（不供金）。

## 公开接口与订单协议

- `Objectives(config)` 校验并深拷贝 JSON 配置字典，顶层或子节出现未知键、越界值、非法类型或自相矛盾设置时抛出 `ValueError`，外部后续修改原字典不影响实例。
- `validate(w)` 对照规则与地图校验配置（`World(systems=...)` 在建立席位后由 `Systems.bind` 自动调用），若 `unit_kinds`、`carriers`、`depositories` 不合法，或据点、圣物越界，或圣物不在陆地 `.` 格上，则抛出 `ValueError`。
- `command(w, u, order) -> str` 校验并安装目标订单，非 `Order` 对象抛出 `TypeError`，接受返回 `""`，拒绝返回非空拒因。行动者无效或已出局返回 `"unavailable"`，未知动词返回 `"unknown"`。
  - `Order(actor, "take_relic", target=relic_id)` 中 `relic_id` 为正整数，仅接受本席当前可见或地面记忆中的圣物，未见圣物与不存在编号均返回 `"unknown_relic"`（避免探测泄露），其余拒因包括 `"not_a_carrier"`、`"already_carrying"`、`"relic_unavailable"` 与 `"immobile"`。
  - `Order(actor, "store_relic", target=building_id)` 要求 `building_id` 为**本方已完成**（`owner == u.owner` 且 `builders_needed == 0`）且属于 `depositories` 的建筑 ID，拒因包括 `"no_relic"`、`"invalid_depository"`、`"depository_full"` 与 `"immobile"`。
  - `Order(actor, "drop_relic", point=None)` 放下当前所持圣物，`point` 为 `None` 时原地放下，给出坐标时先通过 `combat.travel` 走到目标点再放下，拒因包括 `"no_relic"`、`"invalid_destination"` 与 `"immobile"`。
  - 在 `Session` 启用 `objectives` 时，手工命令进入 `World` 前会先检查 `take_relic` 的 `target > 0` 以及 `store_relic` 的 `target` 属于本方单位，不合格直接抛出 `ValueError`。
- `plan(w, u, moves)` 在移动规划阶段调用，对 `take_relic`、`store_relic`、`drop_relic` 基于 `w.grid` 与 `combat.travel` 规划真实位移。对于仅在战争迷雾记忆中的圣物，单位只朝上次记忆位置移动，直到视野重新覆盖该点确认遗失后才转 `idle`。
- `on_death(w, u, source=0)` 在载体或存放建筑阵亡、损毁或被清除时，将其所持全部圣物确定性放下到附近开放陆地格（含运输船沉没时回落至最近陆地），支持幂等重复调用。
- `finish(w) -> set[int]` 每拍在移动、战斗结算与生产之后仅运行一次，同拍重复调用会抛出 `ValueError`。本方法结算放下、交付与同拍争抢拾取，更新据点归属、争夺与持续计时，按需发放被动收入并刷新各席目标记忆，返回本拍达标的 `slot.side` 集合（支持同拍多阵营同时达标，无则空集），**绝不修改 `w.outcome`**。
- `sync(w)` 在拍末淘汰与外交提交后按最新视野幂等刷新各席目标记忆，确保后续 `observe` 不改变状态。
- `state() -> dict` 与 `Objectives.from_state(data)` 返回全量纯 JSON 可序列化状态字典（schema 为 `sim.objectives.state.v1`，含规范化配置、据点与圣物实时状态、计时器、定点收入累计器、各席迷雾记忆与行进目标），反序列化非法结构时抛出 `ValueError`。配合 `deepcopy` 与 `World.snapshot()`、`World.fork()` 可多世界独立分支演化。
- `observe(w, owner) -> ObjectiveView` 返回冻结只读的 `ObjectiveView`（嵌套 `SiteView`、`RelicView` 与元组）。
  - 不泄露未观察的地面圣物、未观察的敌方或盟友运输者、装入运输船内的隐蔽圣物、未观察的敌方存放建筑，以及未观察据点上的敌方动态。
  - 当前可见的其他席位运输者与存放建筑只暴露本席 `p.handles[uid]`（与 `World.observe(owner).visible` 的 `Contact.id` 一致），绝不暴露裁判原始 ID。

## World 与 audit 接线现状

本模块已通过 [sim/systems.py](systems.py) 接入 `World`、`Session` 与 `economy.audit`（独立单测仍可直接以 [测试桩 ObjectiveWorld](tests/test_objectives.py) 驱动）。

1. **挂载、校验与快照**。`World(..., systems={"objectives": config})` 挂载 `w.objectives`（指向 `w.systems.objectives`），并在建立席位后经 `Systems.bind` 调用 `validate(w)`。若未显式配置 `endgame`，系统自动挂接 `Endgame({})` 承接目标胜负（沙盒模式仍不提前结束）。`World.snapshot()`、`World.fork()` 与 `World.checksum()` 已自动包含目标状态，`World.observe(owner)` 返回的 `SystemsView.objectives` 即为 `ObjectiveView`。
2. **命令分发与移动规划**。`World._install` 经 `Systems.command` 路由 `take_relic`、`store_relic`、`drop_relic`，`World.step` 经 `Systems.plan` 驱动三类命令的位移规划。
3. **移除回调**。`World.kill`、终局清除与取消地基统一经 `World.on_removed` 与 `Systems.on_removed` 调用 `Objectives.on_death`，确保携带或存放中的圣物就地落下。
4. **每拍结算与审计算术**。`World._finish` 先经 `Systems.settle` 调用 `Objectives.finish(w)` 并把本拍达标阵营写入 `w.goal_sides`，再由 `Endgame.finish(w)` 按既定优先级裁决胜负，最后经 `Systems.finish` 调用 `Objectives.sync(w)` 刷新各席记忆。开启被动供金（`income` 非零）时入库记为 `objective_in`，`sim/economy.py` 的 `audit(w)` 库存守恒式已包含 `+ metric("objective_in")`。
