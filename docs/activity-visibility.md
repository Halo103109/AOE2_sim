# 工人动作阶段与单席迷雾投影回归说明

对应 [ROADMAP](../ROADMAP.md) 第二阶段 `C02`、`D03`、`D06`。本回归面向现有 Studio 纯 Python 活动投影（`sim/studio/activity.py`、`sim/studio/film.py`、`Battle.snapshot(seat)`、`Room.message()`），全部使用公开替身规则（`sim/standard.json` 与 `sim/combined.json`），不依赖浏览器或 `aiohttp`，不改生产代码，也不重复 PR #125 的原生后端统计隔离。

测试文件：`sim/tests/test_activity_visibility.py`。

## 与既有测试的分工

既有 `sim/tests/test_studio_activity.py` 与 `sim/tests/test_studio_film.py` 已覆盖基础伐木/采矿序列、建造者区分、射箭/受阻建造者、`site`/`depot`/`no_depot` 静态记录及单局键集过滤。`sim/tests/test_activity_visibility.py` 补齐以下未覆盖场景：

1. 工人采集全链路六阶段逐拍与内核状态/事件核对（含 `harvest` 备料拍、无仓库完工恢复、拒单 `drop`、带货改派移动、换资源先返程、枯竭节点交付后待机）。
2. 同席可见状态相同、不可见敌情或可见敌方私有状态不同的两分支差分对照，配裁判侧正对照防止空比较。
3. 暴露并保留两项既有生产代码缺陷的最小复现与未削弱断言（以 `@unittest.expectedFailure` 标注，不记作通过）。

## 工人动作六阶段核对

| 阶段 | 核对的内核真实状态或事件 | 核对的 Studio 投影（`snapshot` / `Film`） | 对应测试 |
| --- | --- | --- | --- |
| 1. 正在去工作 | `u.order.verb == "gather"`、`u.pos` 移向资源、`u.work == 0`、`u.cargo == 0`、`u.returning == False`、`node.amount` 不变、无 `delivery` | `act == "walk"`（非 `chop`/`mine`）、`on == 资源类`、`carrying == 0`、无 `why`；`Film.orders == "gather"`、`Film.acts == "walk"` | `test_six_stage_gather_cycle_with_harvest_prep_delivery_and_return_to_work` |
| 2. 受阻 / 满载等候 | (a) `u.blocked > 0`、`u.work == u.cargo == 0`；(b) `u.cargo == capacity`、`u.returning == True`、`u.blocked > 0`、`node.amount` 停止下降；(c) 仅未完工地基时 `u.cargo == capacity`、`u.returning == True`、`u.blocked == 0`；拒单 `drop` 使 `battle.failed[1]` 递增；营地 `constructed` 后恢复 | (a) `act == "wait", why == "site", on == "wood"`；(b) `act == "wait", why == "depot"`、无 `on`；(c) `act == "wait", why == "no_depot"`、无 `on`；拒单不伪造 `return`/`unload`；完工后清除 `why` 并转入 `return -> unload -> walk` | `test_blocked_states_no_depot_recovery_and_rejected_drop` |
| 3. 实际采集 | `harvest` 备料拍 `prep_left` 减少（`work == cargo == 0`）；产出拍 `u.work` 或 `u.cargo` 增长且 `node.amount` 等量减少 | `act == "chop"`/`"mine"`、`on == 资源类`、无 `why`、`carrying == u.cargo`；`Film.loads` 逐拍对齐整数载量变化 | `test_six_stage_gather_cycle_with_harvest_prep_delivery_and_return_to_work` |
| 4. 返程携带 | 满载自动返程（`order == "gather"`）或半载手动 `drop` / 换采集资源先交旧货：`u.returning == True`、`u.cargo > 0`、`u.pos` 移向仓库、库存未入账、无 `delivery` | `act == "return"`、`carrying == u.cargo`、`cargo == u.cargo_kind`、无 `on`、无 `why` | `test_six_stage_gather_cycle_...`、`test_revoke_orders_...`、`test_switch_resource_...` |
| 5. 交付清空 | 精确触发 `delivery` 事件（含 `target`/`resource`/`amount`），`player.stock` 等量增加，`u.cargo == 0`、`u.cargo_kind == ""`、`u.returning == False`；枯竭节点另含 `depleted` 事件且转 `idle` | 交付当拍 `act == "unload"`、`on == 仓库类型`、`carrying == 0`、`Film.acts` 仅记单拍瞬间；下一拍立即退出 `unload`（续采转 `walk`，`drop`/枯竭转 `idle`） | `test_six_stage_gather_cycle_...`、`test_blocked_states_...`、`test_switch_resource_...` |
| 6. 撤令 | 赶路/受阻（`site`/`depot`）/砍树/返程途中下达 `idle`：`u.order.verb == "idle"`、`u.returning == False`、`u.blocked == 0`、位置与工作量冻结；带货改派 `move` 时 `u.returning == False`、`u.cargo > 0` | 当拍即刻 `act == "idle"`，清除 `on` 与 `why`，保留真实 `carrying`；带货执行 `move` 投影为 `act == "walk"` 而非 `"return"`；`Film.orders`/`acts` 当拍无旧动作残留 | `test_revoke_orders_clears_active_waiting_and_returning_states_without_residue` |

## 单席迷雾差分对照与正对照

三条差分测试均构造同席可见状态完全一致的两条分支，并逐拍比较席位 1 的 `Battle.snapshot(1)`（含确定性 JSON 序列化）、`activity.rows(..., 1)`、`activity.fallen(..., (1,))`、`Film.news(1)`（增量与 `whole=True`）及 `Room.message()`：

| 测试 | 分支差异（不可见或私有） | 席位 1 不变量 | 裁判正对照（防空比较） |
| --- | --- | --- | --- |
| `test_unseen_enemy_economy_combat_missiles_deaths_and_production_leave_seat_view_identical` | 迷雾内敌方训练、伐木、弓手击杀第三席单位（`death`/`fell`）、投石车范围溅射（`impacts`）、额外单位/资源点；以及视野内静止敌方城镇中心研究 `wheelbarrow`、视野内敌方村民持有受阻 `gather` 命令 | `snapshot(1)`、`activity.rows`、`activity.fallen`、`Film.news(1)` 逐拍完全一致；无 `flights`/`impacts`/`arrivals`/`auras`/`fallen`；可见敌方接触点仅含 8 个公开键 | `World.checksum()`、裁判 `snapshot()`、`Film.news(None)` 均不同；裁判可见 `tc2_vis` 为 `produce` + `queue=["wheelbarrow"]`、`v2_vis` 为 `wait(site)`、迷雾内 `chop`/`flights`/`impacts`/`shots`/`hits` 与第 3 席 `fell` |
| `test_hidden_cargo_and_transport_passengers_never_leak_when_enemy_enters_sight` | 敌方村民先在迷雾中伐木带货、敌方骑士先在迷雾中登船，随后与空手/空船对照沿相同路线同拍进入席位 1 视野 | 两个敌方单位确实进入席位 1 视野，且 `snapshot(1)` 与 `Film.news(1)` 全程完全一致，接触点不含 `carrying`/`cargo`/`crew`/`act`/`order` | 裁判 `snapshot()` 明确区分带货分支 `carrying > 0, cargo == "wood"`、`crew == 1` 与对照分支 `0` |
| `test_room_single_seat_messages_stay_identical_and_switch_cleanly_to_referee` | 复用三席迷雾差异分支，经 `Room` + `Tape` + `Points` 在 `seat=1` 下逐拍推送消息 | `room.message()` 逐拍完全一致 | 通过 `op="view", seat=None` 切回裁判后，`frame` 与 `actions`（含 `shots`）立即分叉 |

## 发现的既有行为缺陷（已复现，未改生产代码）

以下两项缺陷在未改动任何生产代码的前提下稳定复现，已在 `sim/tests/test_activity_visibility.py` 的 `KnownDefectReproTests` 中保留未削弱断言并标记 `@unittest.expectedFailure`（不记作通过）。

### 缺陷 1：`Film` 共享 `RECENT` 环形缓冲导致迷雾内敌情泄漏至单席 `Film.news(seat)`

- **位置**：`sim/studio/film.py:169-204`（`Film._add` 与 `Film.news`）。
- **根因**：`Film` 对所有席位及裁判专用流（`aims`、`shots`、`hits`）共用一个 `self.recent` 队列与全局计数 `self.held > RECENT`（默认 `8000`）。当迷雾内敌方高频行为（如交战与齐射）使总行数越过 `RECENT` 时，全局 `self.lost` 与 `self.first` 前移，即使席位 1 自身仅产生极少行，也会触发：
  1. `Film.news(1, whole=True)` 的 `from` 前移、席位 1 较早的 `acts` 被截断并折叠进 `base`。
  2. 增量轮询 `Film.news(1)` 因 `self.sent < self.lost` 突然从增量结构切换为全量重同步结构（多出 `from`、`base`）。
- **基线证据**（未改 `standard.json`、未改默认 `RECENT = 8000`，推进 135 拍）：

| 分支 | `Film.held` | `Film.lost` | `Film.first` | 增量 `news(1)` 键集 | `news(1, whole=True)` 的 `from` / `len(acts)` / `len(base)` | `Battle.snapshot(1)` |
| --- | ---: | ---: | ---: | --- | --- | --- |
| 静默迷雾 | 52 | 0 | 0 | `['acts', 'loads', 'orders', 'to']` | `0` / `17` / `0` | 一致 |
| 迷雾内 64 弓手射击第 3 席城堡 | 7920 | 25 | 24 | `['acts', 'base', 'from', 'loads', 'orders', 'to']` | `24` / `11` / `2` | 一致 |

- **预期**：席位 1 在两条分支中的 `Film.news(1)` 与 `Film.news(1, whole=True)` 应完全一致，不得因不可见敌情行数溢出而改变 `from`、`base` 或历史截断位置。
- **最小复现**：直接运行 `KnownDefectReproTests.test_film_recent_eviction_must_not_leak_unseen_fog_activity_to_single_seat`，或在仓库根目录执行：

```sh
python3 -E -S -B -m unittest -v sim.tests.test_activity_visibility.KnownDefectReproTests.test_film_recent_eviction_must_not_leak_unseen_fog_activity_to_single_seat
```

### 缺陷 2：`activity.rows` 经 `held_up` 调用 `World.spec()` 写入光环缓存 `_aura_specs`

- **位置**：`sim/studio/activity.py:328`（`_held_up`）调用 `sim/reach.py:433-435`（`held_up`）。
- **根因**：`held_up` 在检查带货等待原因（`no_depot` / `depot`）时调用了 `w.spec(u)` 与 `w.spec(v)`。当世界启用 `systems={"auras": ...}` 且 `_aura_specs` 为 `None` 时，`World.spec()` 会惰性填充 `w._aura_specs`，违背 `activity.rows` 的严格只读约束（对照：`sim/studio/weapons.py:142` 与 `sim/studio/inspection.py:77` 均特意绕开 `w.spec()` 以免修改缓存）。
- **基线证据**：在带光环的公开地图上令村民满载无仓（第 61 拍，`cargo=10`，返回 `{'face': 0, 'act': 'wait', 'why': 'no_depot'}`），清空 `w._aura_specs = None` 后调用 `activity.rows(w, tracks, 1)`，`w._aura_specs` 从 `None` 变为非空字典，`frozen(w)` 前后不一致。
- **最小复现**：

```sh
python3 -E -S -B -m unittest -v sim.tests.test_activity_visibility.KnownDefectReproTests.test_activity_rows_must_not_mutate_world_aura_cache_when_gatherer_is_held_up
```

## 运行与限制

离线纯 Python 运行命令：

```sh
python3 -E -S -B -m unittest -v sim.tests.test_activity_visibility
```

适用限制：

- 仅使用公开替身规则（`standard.json` + `combined.json`），未验证本机私有 Build 188329 `live-v1` 转换档或外部 `.per` 脚本，不构成实机校准或训练准入证据。
- 仅验证纯 Python 活动与视野投影，不包含前端 Canvas/DOM 渲染或 `aiohttp` WebSocket 传输（本机无 `aiohttp` 时 `test_studio_film.py` 顶部导入 `sim.studio.server` 会报错，新增测试不依赖 `aiohttp`）。
- 未重复验证 Rust 原生六模块或 PR #125 的原生后端统计隔离。
