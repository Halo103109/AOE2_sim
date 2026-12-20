# 可续资源科技按比例提升现有田地余量

[采集模块](harvest.py) · [经济时钟](economy.py) · [核账报告](accounting.py) · [专项测试](tests/test_supply_upgrade.py)

## 开关与兼容性

- `sim.harvest.v1` 配置新增可选全局布尔字段 `scale_existing_supplies`，缺省为 `false`（非法非布尔值抛出 `ValueError`）。
- 关闭或省略时，`Harvest.export()` 省略该字段，配置指纹、旧快照、旧存档与所有既有语义完全不变。
- `Harvest.from_settings(...)` 支持完整 `sim.harvest.v1` 配置，也支持在默认配置上仅附带 `scale_existing_supplies` 与 `farm_sources`。

## 生效规则

当 `scale_existing_supplies` 为 `true` 且某席位研发完成（`economy._complete_tech` 调用 `Harvest.on_supply_upgrade`）时，在同一拍内对比该席位升级前后的 `p.supplies`：

- 仅处理升级前后均存在、资源种类一致且新总量严格大于旧总量（`new_total > old_total > 0`）的同类供给建筑（如 `farm` 等可续资源）；无增加时不改。
- 仅作用于该席位**已在 `Harvest` 中登记**、所属建筑存活且已完工（非地基、非续种中）、未枯竭且当前余量 `node.amount > 0` 的节点。
- 对符合条件的节点，按新旧总量比例执行确定性整数四舍五入（**中点向上**，纯整数运算 `(2 * before * new_total + old_total) // (2 * old_total)`，无浮点误差）：
  - 若 `added = after - before <= 0`，不做修改也不发事件。
  - 若 `added > 0`，更新 `node.amount = after` 并标记 `w._dirty = True`（视野刷新仍遵循迷雾规则，不向他席泄露）。
- 不变量与边界：
  - 不重新播种，不递增 `world.renewed` 或节点 `renewed`；
  - 不重置准备工时（`prep_left`）、成熟时钟（`ripe`）与衰减状态（`decay_active`、`decay_started_tick`、`decay_acc`、`decayed`）；
  - 不转换已采集库存、单位携带货物或小数工时进度；
  - 不复活已耗尽（含同拍已采空）或已销毁节点；
  - 不影响其他席位（含同盟与敌方）或未登记农田，也不对升级后新建或续种完成的田重复加成。

## 资源守恒、独立事件与旧存档

- `_NodeState` 新增独立累计字段 `upgraded`（缺省 `0`），守恒公式更新为：
  `initial_amount + renewed + upgraded == node.amount + collected + decayed + destroyed`
  原有 `renewed` 继续专用于续种补量，不与科技增量混淆。
- `state()` 在 `upgraded == 0` 时省略该键以保持旧配置状态摘要完全一致；`load_state()` 将 `upgraded` 视为可选非负整数键（缺省按 `0` 恢复），并纳入成熟库存上限校验，旧版 `sim.harvest.state.v1` 存档可直接载入。
- 每次产生正增量时，在研发完成同一拍通过 `w.event("harvest_supply_upgraded", node.id, ...)` 记录独立可审计事件，包含 `owner`、`farm`、`kind_name`、`tech`、`source`、`resource`、`old_supply`、`new_supply`、`before`、`after`、`added`。

## 局限与待标定项

- 中点向上取整规则属于合成模拟约定，待实机标定。
- 仅覆盖已在 `Harvest` 登记的可续资源节点；未启用 `Harvest` 或未登记的农田保持原有规则。
- 本说明与测试均基于合成规则与离线单测验证，不包含实机胜率结论。
