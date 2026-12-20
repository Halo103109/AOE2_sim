# CORE-04 · 多人施工、修理、取消与集结点

[模块](construction.py) · [系统分派](systems.md) · [测试](tests/test_construction.py) · [整合测试](tests/test_integrated_economy.py) · [模拟器](README.md)

可插拔的施工与修复子系统 `sim.construction.Construction(config)`，仅依赖 Python 3.11+ 标准库与 `sim/` 现有组件。已通过 `World(..., systems={"construction": config})` 接入 `World`、`economy` 与 `Session`（实例同时挂在 `w.construction`），提供多人递减施工、按时付费修复、按剩余工时取消地基或续种、任意队列位置取消以及陆地或港口出兵集结点，也可在独立测试中直接驱动。

## 推荐配置

`Construction(config)` 接受纯 JSON 字典（省略或传 `{}` 时使用默认值），字段名与取值范围做严格校验，未知字段会抛出 `ValueError`。

```json
{
  "extra_builder_rate": "1/3",
  "extra_builder_rates": null,
  "cancel_refund_ratio": 1.0,
  "allow_unregistered_cancel": false,
  "repair_cost_ratio": 0.5,
  "repair_building_hp_per_s": 12.5,
  "repair_unit_speed_ratio": 0.5,
  "repair_extra_worker_rate": 0.5,
  "repair_range": 0.9,
  "repairable_groups": ["building", "ship", "siege"],
  "repair_water_units": true,
  "rally_verb": "move"
}
```

| 参数 | 默认值 | 说明 |
|---|---|---|
| `extra_builder_rate` | `1/3` | 同拍第 2 名及以后施工工人的单拍增量效率（`[0, 1]`，支持小数或有理数字符串如 `"1/3"`）。首名工人固定贡献 `1`，默认总速率为 `(N + 2) / 3` |
| `extra_builder_rates` | `null` | 可选的逐位额外工人效率列表（如 `[0.5, 0.25]`），超出表长时沿用末项；为 `null` 时使用 `extra_builder_rate` |
| `cancel_refund_ratio` | `1.0` | 取消施工退款系数（`[0, 1]`），与 `remaining / total_ticks` 相乘后按资源逐项向下取整 |
| `allow_unregistered_cancel` | `false` | 默认拒绝取消未通过 `register()` 登记的场景预置免费地基；设为 `true` 时允许移除且退款恒为 `(0, 0, 0, 0)` |
| `repair_cost_ratio` | `0.5` | 修复 100% 满生命对应的总材料成本占 `spec.cost` 的比例（`>= 0`） |
| `repair_building_hp_per_s` | `12.5` | 首名修理工人对建筑的每秒回血量（`> 0`）；设为 `null` 时改用 `repair_unit_speed_ratio * hp / seconds` |
| `repair_unit_speed_ratio` | `0.5` | 首名修理工人对船只/器械单位的修复速率相对 `hp / max(seconds, 1)` 的倍率（`> 0`） |
| `repair_extra_worker_rate` | `0.5` | 同拍第 2 名及以后同时修理同一目标的额外工人速率倍率（`[0, 1]`） |
| `repair_range` | `0.9` | 允许执行修理的最大边缘间距（与 `economy.py` 施工间距对齐） |
| `repairable_groups` | `["building", "ship", "siege"]` | 允许修复的 `Spec.group` 集合（有 `footprint` 的建筑始终可修） |
| `repair_water_units` | `true` | 是否允许修复水上机动单位（覆盖 `group="worker"` 的 `fishing_ship`） |
| `rally_verb` | `"move"` | `trained()` 下发的集结移动动词，可选 `"move"` 或 `"assault"` |

## 模块接口

- `command(w, u, order) -> str` 返回 `""` 表示已接受，非空字符串为拒绝理由。行动者无效、驻扎或所属玩家出局返回 `"unavailable"`，未知动词返回 `"unknown"`。
  - `repair` 供陆地工人修理己方已完工且受损的建筑、船只或器械，不检查预付款，到位后按拍扣费，拒因包括 `"not_builder"`、`"unavailable"`、`"unfinished"`、`"not_repairable"` 与 `"full_hp"`。
  - `cancel_build` 供未完工建筑（含正在续种的农田）自身取消，拒因包括 `"not_structure"`、`"already_finished"` 与 `"unregistered"`。仅对经 `register()` 登记的实际付款记录按 `floor(paid * remaining / total_ticks * cancel_refund_ratio)` 通过 `economy._credit(..., "refund")` 退款。普通地基直接移除占位并删除单位（不调用 `World.kill()`，避免伪造战斗损失 `losses` 与 `death` 事件），在 `World(systems=...)` 下由 `Systems.command` 触发 `World.on_removed` 通知其余模块清理引用。续种农田仅清除 `builders_needed` 与 `renewing`，保留耗尽田体。
  - `rally` 供已完工的生产建筑设置集结点 `point`（`None` 清除），校验坐标位于地图内且公开地形（`Grid.rows`）匹配该建筑可产单位的介质（陆地 `.` 或水面 `~`），不读取战争迷雾内的敌方建筑，拒因包括 `"not_structure"`、`"unfinished"`、`"not_producer"`、`"invalid_destination"` 与 `"incompatible_terrain"`。
  - `cancel_job` 按零基下标 `order.target` 取消队列中的训练或科研任务，扣减 `Player.reserved` 并按 `Job.spent` 全额退款，不影响队首其余任务的剩余工时，拒因包括 `"unfinished"`、`"empty"` 与 `"invalid_index"`。
  - 在 `Session` 启用 `construction` 时，手工命令进入 `World` 前会先检查 `repair` 的 `target` 属于本方单位且 `cancel_job` 的 `target >= 0`，不合格直接抛出 `ValueError`。
- `plan(w, u, moves)` 处理 `repair` 订单。未在 `repair_range` 内时调用 `combat.travel` 接近且不扣材料，在范围内以有理数 `Fraction` 累计精确修复成本，每拍预付 `ceil(acc) - paid` 并经 `economy._pay` 原子扣款。余额不足时不回血、不扣款、发出 `repair_halted` 事件并将工人置为 `idle`。每次中断前已付金额恒不低于已修复血量的真实成本，避免反复启停免费修。
- `register(w, host, paid)` 在扣款创建新地基或发起农田续种后调用，记录实际支付成本 `paid`、初始总工时 `builders_needed` 与 `renewing` 标志。工地未知或 `builders_needed <= 0` 时抛出 `ValueError`。
- `contribute(w, worker, host) -> int` 在 `economy.plan` 确认工人到位后调用，返回 `0` 或 `1` 整拍工作量。同拍首名工人固定返回 `1`（单人速度与旧内核一致），额外工人按配置效率累加精确有理数余数，满 `1` 扣 `1` 并返回 `1`。同一工人在同一拍重复调用或目标已竣工时返回 `0`。
- `working(w, worker, host) -> bool` 为只读查询，返回本拍 `contribute` 是否已接受该工人在该工地施工（包含余数尚未满 `1` 的额外工人），供 `economy.plan` 决定是否记录 `work_seen`。
- `completed(w, host)` 在建筑完工或农田续种完成后清理对应工地的付款记录与施工余数。
- `trained(w, producer, unit)` 在新单位产出后，若生产建筑设置了集结点且地形介质匹配，为其分配 `Order(unit.id, rally_verb, point=point)`。
- `on_death(w, u)` 在单位或建筑移除后清理其工地登记、施工余数、修理账本和集结点，并将正在修理该目标的工人置为 `idle`。
- `state() -> dict` 返回完全可 JSON 序列化（`json.dumps` 往返无损）的完整内部状态，已纳入 `World.checksum()` 与回放比对。

## World 与 economy 接线现状

本模块已通过 [sim/systems.py](systems.py) 接入 `sim/world.py` 与 `sim/economy.py`（独立单测仍可直接构造并调用上述方法）。

1. **挂载与快照**。`World(..., systems={"construction": config})` 构造实例并暴露为 `w.construction`（`w.systems.construction` 的别名），`World.snapshot()`、`World.fork()` 与 `World.checksum()` 自动包含模块状态。
2. **命令分发与修理规划**。`World._install` 经 `Systems.command` 路由 `repair`、`cancel_build`、`rally` 与 `cancel_job`（取消未完工普通地基后会调用 `World.on_removed`），`World.step` 经 `Systems.plan` 为 `repair` 订单调用 `Construction.plan`。
3. **地基、续种与多工施工**。`economy._foundation` 先校验 `w.grid.buildable` 再扣款建基，并与 `economy._renew` 在扣款后调用 `Construction.register`。`economy.plan` 在工人到位后先调用 `Construction.contribute`，再依据 `Construction.working` 更新 `work_seen`（`View.building_workers`），竣工或续种完成时调用 `Construction.completed`。
4. **集结与移除清理**。`economy.produce` 产出新单位后调用 `Construction.trained`。`World.kill`、终局清除与取消地基统一经 `World.on_removed` 调用 `Construction.on_death`。

## 简化与边界

- **未做实机参数校准**：默认参数为可复现的研究抽象，未针对特定文明加成或决定版特例（例如城镇中心修理免石双倍木）做硬编码分支；统一按 `spec.cost * repair_cost_ratio` 计算。
- **修理权限与目标**：仅支持陆地工人修理本方已完工且受损的建筑、船只（含水上渔船）和器械，不包含盟友代修、未完工地基修理或步骑兵治疗。
- **集结点简化**：仅支持地图坐标集结并下发移动/进攻移动命令，不包含“集结到资源点自动采集”或“集结到建筑自动驻军”。
- **取消退款口径**：`cancel_build` 严格按剩余工时比例 `builders_needed / total_ticks` 计算原付价退款并向下取整，不把施工期间受到的战损血量折入退款；未登记的场景预置免费地基默认拒绝取消退款。
- **可见工作信号**：`View.building_workers`（`work_seen`）仍仅由 `economy.plan` 在施工与续种时记录，修理不写入该字段。

## 验证命令

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_construction*.py' -v
```
