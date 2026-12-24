# 突袭与建筑火力复盘（`sim/raid_report.py`）

[实现](raid_report.py) · [测试](tests/test_raid_report.py) · [采样归属测试](tests/test_raid_evidence.py) · [赛后对账](accounting.md) · [命令频率](cadence.md) · [战场扩展](battlefield.md)

只读、裁判侧的赛后突袭与攻城复盘入口，面向“追一个农民跑进镇中心送死、优势部队只打市场、冲车闲置”等常见失误，在不依赖 `tools/` 或 `training/`、不改动 `World` 任何状态（不触发 `_refresh()`、不推进随机数流、不向局中玩家 `View` 泄露裁判信息）的前提下，基于 `World.events` 与可选的显式外部采样输出严格可 JSON 序列化的复盘报告（`sim.raid_report.v1`）。仅依赖 Python 3.11+ 标准库与 `sim` 核心模块，可随 `sim/` 单独使用。

## 快速可复算用法

### 1. 纯事件流事后复盘（无外部采样）

```python
import json
from sim.match import Match, setup
from sim.raid_report import summarize
from sim.run import run

cfg = Match(teams=(1, 1, 2), strategies=("rush", "balanced", "rush"), limit_s=90, hz=2, interval=2.0)
w, bots = setup(cfg, seed=901, trace=True)
run(w, bots, interval=cfg.interval)

report = summarize(w)
json.dumps(report, allow_nan=False)
```

- 当 `trace=False` 或 `world.events` 与 `world.counts` 不一致（如被清空/截断/篡改）时，`summarize(w)` 默认抛出 `ValueError`，拒绝把缺失账目静默当成 `0`。
- 传入 `partial=True` 时，依赖完整事件流的区块显式输出 `null`，仅保留终局存活冲车/攻城快照与 `world.losses` 总死亡数，并在 `unknowns` 中注明 `event_trace` 缺失。
- 未传入外部采样时，`exposure_and_pursuit` 与 `rams.idle_duration` / `siege.idle_duration` 在 `tick > 0` 时显式保留 `status: "unknown"` 且 `requires_external_sampling: true`，**绝不用终局距离倒推全过程**。

### 2. 搭配显式外部采样 `RaidSampler`

```python
from sim.match import Match, setup
from sim.raid_report import RaidSampler, summarize
from sim.run import run

cfg = Match(teams=(1, 2), strategies=("rush", "balanced"), limit_s=60, hz=2, interval=2.0)
w, bots = setup(cfg, seed=802, trace=True)
sampler = RaidSampler()
run(w, bots, interval=cfg.interval, sample=sampler)

# 可直接传 RaidSampler，也可传 sampler.export()（sim.raid_sample.v1）离线复算
report = summarize(w, samples=sampler)
assert report == summarize(w, samples=sampler.export())
```

- **逐拍采样（`0..world.tick` 全覆盖）**：`sampling.coverage == "every_tick"`，报告 `status: "sampled_every_tick"` 及精确的 `unit_seconds_in_enemy_building_range`、`idle_unit_seconds`、`active_unit_seconds`、`blocked_unit_seconds`。
- **跨版本采样**：新采样记录分类版本、策略（名称、内置编号表或外部索引）和索引指纹。没有这些标记的旧采样不能凭相同的空指纹确认冲车分类。若世界、事件和终态校验通过，且独立的全攻城器采样覆盖相关单位，可按报告使用的分类重算（`sampling.ram_classification.status == "reclassified_from_siege"`）；无法确认则将冲车采样活动标为未知，而不清除可核对的终局和伤害。冲车与全攻城器的单位覆盖分别核对。缺少非冲车的采样只会使全攻城器的活动未知；缺失或不受支持的动作名不会算作活动。无绑定的手工记录只能证明列出的观察，不能以未列出证明零闲置。
- **间隔采样（如搭配 `run(..., interval=2.0, sample=sampler)`）**：`sampling.coverage == "periodic"`，报告 `status: "sampled_periodic"`，仅统计已采样拍计数，`*_seconds` 保持 `null`（不外推采样间隙内未观测的切换）。
- **采样归属绑定**：`RaidSampler` 首次调用时以弱引用绑定该 `World` 对象，之后传入其他 `World`（即使同种子、同席位）直接抛 `ValueError`，须先 `reset()`。首次调用只算一次静态配置摘要（`hz`、种子、时限、胜利条件、规则指纹、可选系统设置、各席 `Slot`、地图行与高程）；每拍只对新追加的事件做增量哈希，不做整局快照；`export()` 时才对当前拍读取一次只读终局状态摘要（单位、资源点、各席库存/人口/科技、终局与计数，不调用 `_refresh()`），并附带采样行摘要，写入 `binding`。
- **复算时的核验**：`summarize(w, samples=...)` 对 `binding` 逐项核对。配置不符、事件前缀不符（布局或命令不同）、终局状态不符或采样行被改动时抛 `ValueError`。无法核对的部分不判为通过，而是在 `sampling.binding` 中标为 `status: "unknown"` 并列出 `unverified`（`event_history`：事件流关闭、截断或采样中途被改写；`end_state`：采样止于 `world.tick` 之前，或导出时世界已不在该拍），同时在 `unknowns` 中写入 `sample_binding`。不带 `binding` 的手工采样行记为 `status: "unbound"`。事件流完整时，每条采样项还须在事件注册表中找到同 ID、同席位、同种类且在存活期内的单位，否则拒绝。
- **只读与零干扰**：`RaidSampler(world)` 仅只读检查存活单位的公开状态与 `combat.armed` / `combat.can_fire`，不调用 `_refresh()`；对同一随机种子，挂载与不挂载 `RaidSampler` 的 `World.checksum()`、`World.events` 与各席 `observe()` 完全一致。

## 核心指标与对应问题

| 关注问题 | 报告字段 | 判定口径与诚实边界 |
|---|---|---|
| 追农民跑进镇中心/塔/堡垒送死 | `building_fire_dealt` / `building_fire_taken`、`death_attribution`、`exposure_and_pursuit` | 从 `damage` / `death` 分清建筑火力伤害（实际 `actual`、溢出 `overkill`、原始 `raw`，按建筑种类与受害类别细分）及死亡归因：`building_direct_sole`（单一建筑独杀）、`building_direct_multi_building`（多建筑合杀）、`building_direct_multi_source`（单位与建筑混合且建筑补刀）、`building_assisted_unit_kill`（建筑削血后由单位击杀）、`carrier_lost`（载具被建筑击毁连带乘客折损）。另统计阵亡前最近一条已受理命令仍为 `attack <敌方工人>` 的建筑直杀数（`direct_enemy_with_active_attack_worker_order`）。射程暴露与追工过程需显式外部采样，无采样时保持 `unknown`。 |
| 优势部队只打市场等低价值目标 | `raid_damage_dealt` / `raid_damage_taken`、`classification` | 由当前加载规则（`world.rules.types` 及各席 `aliases`/`disabled`）自动分类目标，不硬编码单一规则表：`villager`、`water_worker`、`military_unit`、`other_unit`、`military_production_building`（训练军事单位的建筑，如兵营/马厩/靶场/攻城厂/船坞）、`worker_production_building`（城镇中心）、`other_production_building`（如 `standard.json` 下训练商车的市场、训练辅助僧侣的修道院）、`non_production_building`（如房屋、农田、伐木场、塔、墙、`reference.json` 下的市场）。提供合并项 `non_military_buildings`（`other_production_building + non_production_building`）与 `shares` 占比，在 `reference` 与 `standard` 规则下都能直接看清是否把输出全打在市场等非军事建筑上。 |
| 冲车/攻城器械闲置或无输出 | `rams`、`siege` | 按单位逐台汇总命令与输出，**不把 0 伤害等同于未下令**：区分 `damaged_enemy_building`（对敌方建筑造成实际伤害）、`damaged_other_only`（仅打到非建筑或友方目标）、`ordered_and_fired_no_damage`、`ordered_no_damage`（已下达非 `idle` 受理命令但未造成建筑伤害，如目标提前被毁或取消地基）、`rejected_only_no_damage`（仅有拒单记录）、`never_ordered_no_damage`（全流程未曾收到受理或拒单命令）。同时记录 `accepted_orders`、`attack_enemy_building_orders`、`rejected_orders`、`fire_events`、`miss_events`、`by_building_kind` 与 `end_snapshot`。连续闲置/阻塞时长因引擎存在静默转 `idle` 路径，无外部采样时保持 `unknown`。 |

## 边界条件处理

- **溅射与友伤**：优先读取引擎 `damage.splash` 布尔值区分直接命中与溅射，与[赛后对账](accounting.md)口径相同。以下推断只用于没有该字段的事件：未配置范围武器与移动弹体时只有直接命中，结果正确；启用移动弹体的旧版事件可能分错直接与溅射，总量不变。兼容 `sim/battlefield.py` 的范围溅射、显式 `splash` / `hits` / `targets` 载荷以及 `on_miss="splash"`（原目标躲出 `shot.radius` 触发 `miss` 后仍被溅射命中时，按 `fire.shots - miss` 预算识别为 `splash` 而非 `direct`）。友伤与敌伤严格分离；启用 `relations` 模块时按事件流中的 `pact_began` / `pact_ended` 还原发生当拍的同盟/休战关系。
- **消失目标与死后弹道**：目标飞行中驻扎/阵亡导致的 `miss` 记入 `vanished_target_misses.miss_on_vanished_target`；地基被 `cancel_build`（`build_cancelled`）或玩家投降清理（`removed`）不会产生幽灵报错；发射者在弹道飞行中阵亡后落地的命中与击杀仍通过事件注册表归属原席位，不退化为未知来源。
- **非连续席位与非 1v1 聚合**：`players` 使用字符串席位 ID 为键；`teams` 按 `team:<id>` 与独立席位 `solo:<id>` 聚合，支持 2v1、混战 FFA 与 8 人 4v4。多名同队盟友的建筑共同协助击杀同一敌方单位时，队伍层的 `assisted_enemy` 按受害者 ID 去重，不重复计数。
- **起始科技**：`_initial_techs` 与 `World.__init__` 一致：只计入有效果或被文明 `on_research` 触发的升代科技，再加 `Slot.techs`。回放结束时把重演出的科技序列与各席 `Player.techs` 逐一比对，不一致记为 `errors` 中的 `techs_mismatch`。
- **冲车兵线升级**：统一收集本档存在的 `ram`、`feudal_battering_ram`、`battering_ram`、`capped_ram`、`siege_ram` 及其科技 `convert`/`upgrades` 派生种类与席位 `aliases`，确保升级后的冲车在事件回放、`RaidSampler` 与 `end_snapshot` 中口径一致。对带本地目录的规则使用 `summarize(world, catalog=catalog)` 与 `RaidSampler(catalog=catalog)`，由实际绑定的编号识别自定义类型名。只有已知类型时也可不传目录；如已观察到无法分类的自定义攻城器械，则受影响席位和队伍的冲车总数与存活数返回 `null`，而非 0；所有攻城器械的总数仍可读取。

## 离线验证与微场景对照

`sim/tests/test_raid_report.py` 包含三组自研真跑微场景及逆向对照（追农民进 TC 送死 vs 撤离/改令对照、骑士只打市场 vs 打农民与兵营对照、从未下令闲置冲车 vs 已下令未造成伤害冲车 vs 有效攻城冲车对照），以及 trace 缺失/截断/错配、溅射友伤与 `on_miss="splash"`、多来源与 `carrier_lost`、消失目标与 `build_cancelled`、`relations` 动态外交、2v1/FFA/4v4、左右镜像对称、防终局距离倒推负例、只读不可变性与 `sim.accounting.summarize` 交叉核对。

单进程离线复算命令：

```bash
python3 -E -S -B -m unittest sim.tests.test_raid_report sim.tests.test_raid_evidence -v
```

`sim/tests/test_raid_evidence.py` 覆盖混合文明、起始时代与 `Slot.techs` 的起始科技对齐、真实研究回放与静默加科技负例，以及同种子同席位但布局、命令、规则、时限、胜利条件或终局不同的采样拒绝，无事件流时靠终局摘要拒绝，证据不足时的 `unknown`/`unbound`，采样器换绑与篡改负例，逐拍不取整局快照，三个种子与镜像席位对照。

## 适用范围与已知局限

1. **仅限离线模拟复盘**：所有数值基于当前加载的离线合成规则（`reference.json` / `standard.json` 或自定义 `Rules`），不读取游戏实机文件，也不宣称实机强度。
2. **自主索敌与过程轨迹需要外部采样**：`World.events` 不记录逐拍坐标与 `assault`/`guard` 自主切换的追踪目标，因此在未提供 `RaidSampler`（或等价外部采样）时，射程内暴露时长、追工暴露与冲车连续闲置时长明确保持 `unknown`。
3. **多弹同拍混合命中与 `on_miss="splash"`**：`sim/combat.py` 的 `damage` 事件本身不携带 `splash` 布尔字段；单发溅射武器（如投石车 `shots=1`）可通过同拍 `fire.shots - miss` 精确区分直击与溅射；若自定义多发溅射武器在同拍对同一目标同时产生直击与 `on_miss="splash"`，事件流本身不足以区分这两笔伤害的先后顺序。
4. **治疗/修理后的跨期助攻口径**：`assisted_by_enemy_building` 按受害者生命周期内是否曾受过 `actual > 0` 的建筑伤害判定；若目标中途曾接受 `heal` 或 `repaired`，报告会在 `recovery_signals` 中如实给出治疗/修理事件计数供复核，而不在缺少逐拍修理量事件时做武断清零。
