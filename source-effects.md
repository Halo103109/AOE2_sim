# 按来源的工种、文明与科技采集效果（`worker_effects`）

`sim/harvest.py` 在每个采集来源配置中支持可选字段 `worker_effects`，用于按**来源 + 工种 + 本席文明 + 已研究科技**调整采集速度与携带上限。未配置或为空时，导出结果、配置指纹与既有存档格式保持不变。

## 配置结构

```json
{
  "gatherer_capacities": {
    "villager": 15
  },
  "worker_effects": {
    "villager": {
      "civilizations": {
        "A": {"rate": 1.25, "add_capacity": 3}
      },
      "technologies": {
        "wheel": {"multiply_capacity": 1.25}
      }
    }
  }
}
```

## 校验与规则

- `rate`：严格为正有限数（拒绝 `bool`、`NaN`、`inf`、`<= 0`）。
- `add_capacity`：非负整数（拒绝 `bool`、浮点、负数）。
- `multiply_capacity`：严格为正有限数（拒绝 `bool`、`NaN`、`inf`、`<= 0`）。
- 拒绝未知字段、重复键、空修改项、空工种块、空字符串目标，以及不在 `gatherers` 允许集合内的工种。
- **载量修改约束**：`add_capacity` / `multiply_capacity` 仅允许配置在同来源已声明 `gatherer_capacities` 的对应工种上，用于防止在单位默认科技容量之上重复叠加。仅配置 `rate` 时保留单位原有 `capacity`。

## 计算顺序与边界

1. 先应用 `civilizations` 中当前席位文明对应的效果（若存在）。
2. 再按当前席位实际研究顺序依次遍历 `techs`，每项科技至多生效一次。
3. 速度倍率：`SourceSpec.multiplier_for(unit_kind, *, civ="", techs=())` 在来源基础倍率（或 `gatherer_multipliers`）上连乘各 `rate`，仅在 `Harvest.work` 中合并，不加速准备时间（`prep_seconds`）、自然损耗（`decay_rate`）与往返运送。
4. 携带上限：`SourceSpec.capacity_for(unit_kind, base, *, civ="", techs=())` 在该工种有 `gatherer_capacities` 时从该绝对值起步，逐步执行 `max(1, floor(value * factor + delta + 0.5))`，始终保持为正；否则返回 `base`。
5. 隔离与兼容：`Harvest.capacity(u, node, base, *, w=None)` 仅读取 `u.owner` 本席数据；`sim/economy.py` 在 `_collect` 中传入 `w=w`；`sim/settlement.py` 的 `_gather_capacity` 仅依据 `view.civ` / `view.techs` 与已见来源估算可见岗位，不跨席读数据、不泄漏未见来源，且既有方法位置签名保持兼容。
