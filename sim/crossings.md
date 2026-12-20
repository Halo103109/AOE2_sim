# 运输船舱单与跨岛核验

`sim/crossings.py` 提供只读纯函数 `summarize(world)`。它重放 `trace=True` 的 `World.events`，为每名乘客配对其在运输船上的每次上下船与去向核销，判断航渡是否真正跨岛。函数只在主机上运行，不修改世界，不读写真实游戏，也不导出任何外部数据。结果是可直接 `json.dumps` 的字典。

## 判定规则

- **载具**：`boarded` 和 `unloaded` 用 `carrier` 键指明载具。只有有 `transport`、可移动 (`speed`)、并且 `medium == "water"` 的单位才算运输船。种类取自 `spawn` 事件，存活时取当前种类，再用所属席位的 `Spec`（缺省回退 `world.rules.types`）判定。城镇中心、码头、箭塔等驻军建筑共用同样的事件，只计入 `excluded`，不算航渡。
- **起点**：`boarded` 事件没有 `pos`。起点取乘客最近一次已知陆地 (`.`) 位置所在的连通分量，来源依次是 `spawn`、从运输船卸载 (`unload@拍号`)、走出驻军建筑 (`garrison_exit@拍号`)。若卸载或出驻军落点不在 `.` 上，则清空旧起点。
- **陆地与浅滩**：调用 `sim.islands.component` 获取静态 `.` 分量（以最上、最左格子作为标签），不看占位层、建筑或森林。当地图含浅滩 `=` 时，进一步检查起点与落点在静态 `{'.', '='}` 四邻接（与 `Grid` 禁止斜角穿缝一致）中是否真实陆路连通：
  - 局部浅滩未连通两端 -> 仍可证明 `cross_island`；
  - 浅滩涉水通道实际连通两端 -> 不能证明跨岛，记 `unknown` (`connected_by_shallows`)；
  - 出生或卸载在 `=` 上 -> 不在 `.` 陆地分量内，记 `unknown` (`no_origin` / `landing_not_on_land`)。
- **结果**（每次航渡一条）：
  - `cross_island`：起点与落点属于不同 `.` 分量，且在静态 `{'.', '='}` 中不连通。
  - `same_island`：同一 `.` 分量。沿海同一片陆地上的登陆算作本岛。
  - `lost_at_sea`：在船上因作战或沉船阵亡（`death` 且 `reason` 为 `carrier_lost` 或 `combat`）。
  - `removed`：在船上因非作战移除离场（`removed` 事件，或认输/辞退/清场导致的 `death:resigned` 等非作战原因），不计入海损。
  - `aboard_at_end`：期末仍在该存活船只内，并与 `world.units[...].inside` 核对过。
  - `unknown`：缺少起点 (`no_origin`)、落点不在 `.` 上 (`landing_not_on_land`)、两端经浅滩连通 (`connected_by_shallows`)、旧日志缺失或无法识别的死亡原因 (`death_reason_unknown`)、载具种类未知 (`carrier_kind_unknown`)、重复登船、异船卸载或期末状态不符 (`final_state_disagrees`)。
- 卸载时没有对应登船记录的，列入 `unpaired`，并计入该席的 `unpaired_unloads`。

## 拒绝

以下情况返回 `{"status": "unverifiable", "reason": ...}`，不做猜测、不伪造日志：
- 输入不是 World (`not_a_world`)，或 `trace`/`tick`/`hz`/`grid`/`units`/`players`/`rules`/`counts`/`events` 类型或取值非法 (`invalid_world`)；
- `trace=False` (`trace_disabled`)；
- 事件列表包含非字典项、缺少必需字段或字段类型/取值错误 (`malformed_events`)；
- `spawn/boarded/unloaded/death/removed` 的事件条数与 `world.counts` 不符 (`incomplete_events`，附 `traced_vs_counted`)；
- 拍号非非负整数、超过 `world.tick` 或乱序 (`unordered_events`)。

兼容旧格式：若 `world.counts` 为普通字典且不含 `removed` 键，按 `0` 处理；若旧事件缺少 `pos`、`garrison`、`reason` 或 `world` 缺少可选 `rules`/`hz`，不报错，缺少判定依据的航渡记为 `unknown`。

## 输出

- `seats`：键为席位 id 字符串，列出 `OUTCOMES` 各结果计数、`unpaired_unloads` 和去重后的 `passengers`。
- `trips`：每条航渡包括乘客、席位、兵种、载具及种类、登船与结束拍号 (`boarded` / `ended`)、`origin` / `landing` 分量标签、`landing_pos`、`outcome` 和 `evidence`。
- `carriers`：每艘运输船的舱单，包括 `boarded`、`unloaded`、`lost`、`removed`、`unknown`、`aboard`、`crew`（生成时自带乘员）、`capacity_used`、`sunk`（战沉拍号）、`removed_at`（非作战移除拍号）和 `balanced`。守恒式为：
  `boarded == unloaded + lost + removed + unknown + aboard`，存活时 `aboard == 实测在船人数` 且 `aboard + crew == capacity_used`，已离场时 `aboard == 0` 且无存活单位声明在该船内。
- `excluded`：驻军上下的次数。`balanced` 表示所有舱单守恒、无未配对卸载且无未知载具航渡。

## 局限

只统计模拟器内已记录的事件，不代表实机行为或胜率。静态地形检查忽略建筑和森林障碍（只会把连通范围估大，不会多报跨岛）。所有权变更不改变已登记的席位。

测试：`python3 -E -S -B -m unittest discover -s sim/tests -p 'test_crossings.py'`
