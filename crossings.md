# 运输船舱单与跨岛核验

`sim/crossings.py` 提供只读纯函数 `summarize(world)`。它重放 `trace=True` 的 `World.events`，为每名乘客配对其在运输船上的每次上下船，判断这次航渡是否真正换了岛。函数只在主机上运行，不修改世界，不读写真实游戏，也不导出任何外部数据。结果是可直接 `json.dumps` 的字典。

## 判定规则

- **载具**：`boarded` 和 `unloaded` 都用 `carrier` 键指明载具。只有有 `transport`、可移动 (`speed`)、并且 `medium == "water"` 的单位才算运输船。种类取自它的 `spawn` 事件，存活时取当前种类，再用所属席位的 `Spec` 判定。城镇中心、码头、箭塔等驻军建筑共用同样的事件，只计入 `excluded`，不算航渡。
- **起点**：`boarded` 事件没有 `pos`。起点取乘客最近一次已知陆地位置所在的连通分量，来源依次是 `spawn`、从运输船卸载 (`unload@拍号`)、走出驻军建筑 (`garrison_exit@拍号`)。陆上行走不会离开所在连通分量，所以这个起点是保守的。
- **陆地**：调用 `sim.islands.component`，只看公共静态地形行中的 `.`，不看占位层、建筑或森林。忽略障碍只会把连通范围估大，所以"异岛"的判定不会多报。分量以其最上、最左的格子作为标签。
- **结果**（每次航渡一条）：
  - `cross_island`：起点与落点属于不同分量。
  - `same_island`：同一分量。沿海同一片陆地上的登陆算作本岛。
  - `lost_at_sea`：在船上阵亡，例如沉船后 `death:carrier_lost`。
  - `aboard_at_end`：期末仍在该船内，并与 `world.units[...].inside` 核对过。
  - `unknown`：缺少起点 (`no_origin`)、落点不在 `.` 上、地图含 `=` 浅滩（浅滩可能连通两块陆地，换分量不足以证明跨海）、载具种类未知、重复登船或期末状态不符。
- 卸载时没有对应登船记录的，列入 `unpaired`，并计入该席的 `unpaired_unloads`。

## 拒绝

以下情况返回 `{"status": "unverifiable", "reason": ...}`，不做猜测：输入不是 World (`not_a_world`)、`trace=False` (`trace_disabled`)、`spawn/boarded/unloaded/death` 的事件条数与 `world.counts` 不符 (`incomplete_events`，附 `traced_vs_counted`)、拍号乱序 (`unordered_events`)。

## 输出

- `seats`：键为席位 id 字符串，列出各结果计数、`unpaired_unloads` 和 `passengers`。
- `trips`：每条航渡包括乘客、席位、兵种、载具及种类、登船与结束拍号 (`boarded` / `ended`)、`origin` / `landing` 分量标签、`landing_pos`、`outcome` 和 `evidence`。
- `carriers`：每艘运输船的舱单，包括 `boarded`、`unloaded`、`lost`、`aboard`、`crew`（生成时自带的乘员）、`capacity_used`、`sunk` 拍号和 `balanced`。守恒式为登船数 = 卸载数 + 阵亡数 + 在船数，在船数 + 自带乘员 = 实际占用。
- `excluded`：驻军上下的次数。`balanced` 表示所有舱单都守恒。

## 局限

只统计模拟器内的事件，不代表实机行为或胜率。浅滩地图上的异岛判定一律记为未知。所有权变更不改变已登记的席位。

测试：`python3 -E -S -B -m unittest discover -s sim/tests -p 'test_crossings.py'`
