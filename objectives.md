# 地图据点与圣物目标模块

[实现](objectives.py) · [测试](tests/test_objectives.py) · [模拟器](README.md)

离线可配置的地图目标模块，负责地图据点占领与争夺、圣物拾取/运送/存放/放下与丢失，以及持续控制计时和可选被动资源收入。普通胜负、奇观与最终结局优先级由外层 `World` / 裁判模块决定；本模块永不改写 `w.outcome`，仅在 `finish(w)` 返回本拍达标的 `slot.side` 集合。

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

- `Objectives(config)`：校验并深拷贝 JSON 配置字典；外部后续修改原字典不影响实例。
- `command(w, u, order) -> str`：校验并安装目标订单，接受返回 `""`，拒绝返回非空拒因：
  - `Order(actor, "take_relic", target=relic_id)`：`relic_id` 为正整数。仅接受本席当前可见或地面记忆中的圣物；未见圣物与不存在编号均返回 `"unknown_relic"`，避免探测泄露。
  - `Order(actor, "store_relic", target=building_id)`：`building_id` 须为**本方已完成**（`owner == u.owner` 且 `builders_needed == 0`）且属于 `depositories` 的建筑 ID。
  - `Order(actor, "drop_relic", point=None)`：放下当前所持圣物；`point` 为 `None` 时原地放下，给出坐标时先通过 `combat.travel` 走到目标点再放下。
- `plan(w, u, moves)`：在移动规划阶段调用，对 `take_relic`、`store_relic`、`drop_relic` 基于 `w.grid` 与 `combat.travel` 规划真实位移。对于仅在战争迷雾记忆中的圣物，单位只朝上次记忆位置移动，直到视野重新覆盖该点确认遗失后才转 `idle`。
- `on_death(w, u, source=0)`：载体或存放建筑阵亡/损毁时，将其所持全部圣物确定性放下到附近开放陆地格（含运输船沉没时回落至最近陆地）。支持幂等重复调用。
- `finish(w) -> set[int]`：每拍在移动、战斗结算与生产之后调用。结算放下/交付/同拍争抢拾取、更新据点归属/争夺与持续计时、按需发放被动收入，并刷新各席目标记忆。返回本拍达标的 `slot.side` 集合（支持同拍多阵营同时达标；无则空集），**绝不修改 `w.outcome`**。
- `state() -> dict` 与 `Objectives.from_state(data)`：返回全量纯 JSON 可序列化状态字典（含规范化配置、据点与圣物实时状态、计时器、定点收入累计器、各席迷雾记忆与行进目标），并支持反序列化完整恢复。配合 `deepcopy` 与 `World.snapshot()`/`fork()` 可多世界独立分支演化。
- `observe(w, owner) -> ObjectiveView`：返回冻结只读的 `ObjectiveView`（嵌套 `SiteView`、`RelicView` 与元组）：
  - 不泄露未观察的地面圣物、未观察的敌方/盟友运输者、装入运输船内的隐蔽圣物、未观察的敌方存放建筑，以及未观察据点上的敌方动态。
  - 当前可见的其他席位运输者与存放建筑只暴露本席 `p.handles[uid]`（与 `World.observe(owner).visible` 的 `Contact.id` 一致），绝不暴露裁判原始 ID。

## World 与 audit 接线说明

主控接线时无需改动本模块接口，按如下 5 处接入即可（可参考 [测试桩 ObjectiveWorld](tests/test_objectives.py)）：

1. **挂载与快照**：在 `World.__init__` 可选接收 `objectives: Objectives | None = None` 并存为 `self.objectives`。由于 `Objectives` 内部只含纯数据与可深拷贝结构，`World.snapshot()` / `World.fork()` 自动同步快照；若需纳入 `World.checksum()`，将 `self.objectives.state()` 加入摘要字典即可。
2. **命令分发（`World._install`）**：
   ```python
   from .objectives import OBJECTIVE_VERBS

   if kind in OBJECTIVE_VERBS:
       return self.objectives.command(self, u, order) if self.objectives else "unknown"
   ```
3. **移动规划（`World.step`）**：在 `economy.plan` 与 `combat.plan` 分支之间加入：
   ```python
   elif self.objectives and u.order.verb in OBJECTIVE_VERBS:
       self.objectives.plan(self, u, moves)
   ```
4. **死亡回调（`World.kill`）**：在 `economy.on_death(self, unit, source)` 后调用：
   ```python
   if self.objectives:
       self.objectives.on_death(self, unit, source)
   ```
5. **每拍结算与审计算术（`World._finish` 与 `economy.audit`）**：
   - 在 `World._finish()`（`self._dirty = True` 之后）调用 `objective_winners = self.objectives.finish(self)`，由主控按既定胜负优先级与歼灭/奇观/超时逻辑统一写入 `self.outcome`（例如多阵营同拍达标可判 `draw` 或按主控规则仲裁）。
   - 若开启被动供金（`income` 非零），本模块在入库时同时调用 `p.log_cost("objective_in", delta)`；主控在 `sim/economy.py` 的 `audit(w)` 库存守恒式中增加 `+ metric("objective_in")` 即可保持复式账平。默认不供金时不写该项，现有 `economy.audit(w)` 无需改动即可通过。
