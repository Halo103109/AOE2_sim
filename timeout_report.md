# 整局超时归因与存活条件审计 (`sim/timeout_report.py`)

[入口](timeout_report.py) · [基础测试](tests/test_timeout_report.py) · [回归对照](tests/test_timeout_controls.py) · [终局规则](endgame.md) · [验收入口](acceptance.md)

`sim/timeout_report.py` 为已结束的 `World` 提供只读、严格可 JSON 序列化的终局说明（`schema: "sim.timeout_report.v1"`）。模块仅依赖 Python 3.11+ 标准库与 `sim/` 现有公开状态，不挂接 `World.step`，不引入常驻开销或循环导入，不改变任何对局规则与结果，也不会把零人口或超时推断为胜负。

## 接口

```python
import json
from sim.timeout_report import summarize

report = summarize(world, endgame=None, recent_s=60.0)
json.dumps(report, allow_nan=False)
```

- **输入要求**：`world` 必须是已结束的 `World`（`world.outcome is not None`），否则分别抛出 `TypeError` 或 `ValueError`；`recent_s` 须为正有限数（默认 `60.0` 秒）。
- **只读保证**：仅读取 `World`、`Endgame`（`world.systems.endgame` 或脱离 `Systems` 时显式传入的 `endgame`）与 `world.events`/`world.counts`，不触发 `world._refresh()`，不修改 `world.checksum()` 或 `endgame.state()`。
- **任意席数与队伍**：按实际 `world.players` 与 `side_label(slot)`（`team:<id>` / `solo:<id>`）汇总，不硬编码席数、队伍结构或连续席位号。

## 审计内容

| 顶层字段 | 说明 |
| --- | --- |
| `world` | 种子、`hz`、结束拍数/秒数、时限、规则标签与指纹、席数与阵营数 |
| `outcome` / `ended_reason` | 原样保留引擎写入的终局结果（`timeout` 时 `winners` 恒为空列表，绝不推断胜者） |
| `rules` | 生效的 `victory_mode`（`conquest`/`last_standing`/`sandbox`）、`alive_config`、`await_shots`、`time_tiebreak` 及规则中的生产建筑集合 |
| `trace` | 事件日志完整性校验（`enabled`/`complete`/`reason`/`event_count`/`counted_events`） |
| `combat` | 终局在途炮弹、攻击/突击指令、射程内交战单位、整局事件计数、近期窗口交战/消耗及最后交战拍数 |
| `diplomacy` | 是否启用 `relations`，以及当前仍存活阵营间的敌对/同盟对数 |
| `attribution` | 纯事实归类（`primary_category`、`active_sides`、`defeated_sides`、`factors`） |
| `sides` | 按阵营聚合的存活状态、同队部分出局（`partially_defeated`）、计存活实体数、人口、生产与条件标记 |
| `players` | 按席位输出出局状态/拍数/原因、计存活实体分类、全部实体存量、驻军宿主、产兵能力与阻滞、无移动单位时间线与诊断标记 |
| `unknowns` | 当追踪信息缺失、截断或事件缺少归属时集中登记的未知项清单 |

### 存活条件、产兵能力与交战归因口径

1. **存活判据与物理实体分离**：
   - `survival` 与 `Endgame._alive` / `World._settle` 逐条对齐：`sandbox` 不启用淘汰（`applicable = false`）；`last_standing` 任意残余实体均按 `any_entity` 计存活；`conquest` 按 `alive.units`/`garrisoned`/`producers`/`economy`/`buildings`/`foundations` 输出互斥分桶与理由计数（`alive_by_reason`）。
   - `flags.only_producer_buildings` 与 `flags.only_non_producer_buildings` 按实体物理类型判定（建筑本身是否属于规则中的生产建筑），`flags.kept_alive_by_producer_rule` 则标明当前存活判据是否**仅**因 `producer_building` 规则保活。例如 `last_standing` 下仅剩兵营时：`only_producer_buildings=true`、`only_non_producer_buildings=false`、`alive_by_reason={"any_entity": 1}`、`kept_alive_by_producer_rule=false`，而物理产能受 `pop_limit=0` 阻滞（`can_continue_producing=false`、`blockers=["population_cap"]`）。
2. **可入队与可交付分离（含队首阻塞传播、码头与超人口上限对齐）**：
   - 按 `sim/economy.py` 的真实规则区分**可入队**（`_queue`：`has_slot`、库存与 `pop == 0 or pop + reserved + unit.pop <= limit`）与**可交付**（`produce`：队首无阻塞、`projected_pop + item.pop <= limit` 且存在可用出兵格；水体码头按 `adjacent_berths` 校验相邻水域泊位）。
   - 既有人口已超过上限（`pop > limit`）时严格对齐 `economy`：0 人口单位可入队（`queueable_units_now`），但在 `produce` 中因 `pop + 0 > limit` 无法交付（`deliverable_units_now` 为空、`pop_blocked=true`）。
   - 同一建筑队列按先进先出传播队首阻塞（`blocked_by_head`、`queued_units_head_blocked`、`queued_techs_unblocked`）：任一前置任务受人口或出兵格阻滞时，其后的单位与科技均不可交付（`deliverable=false`、`eta_ticks=null`）；`ticks_to_next_queued_unit` 仅取可交付队列任务的最小预计拍数，无可交付任务时恒为 `null`。
   - `can_continue_producing` 与 `can_deliver_any_unit` 一致（存在可交付队列单位或可新入队且可交付单位）；无法入队时在 `blockers` 列出入队阻滞，无法交付时在 `delivery_blockers` 列出交付阻滞（含 `spawn_blocked`、`queue_head_blocked`、`population_cap` 等）。全队队列均受阻时不再计为 `production_queue_active`，而标记 `production_queue_blocked`。
   - 若挂载了 `exchange` 系统，`market_exchange` 仍仅作规则层面的补充事实，不直接计为可排队或可交付产兵。
3. **有向攻击边、实际事件证据与时间窗口边界**：
   - 交战归因严格以已记录事件（`fire`/`miss`/`damage`/`death`）和在途投射物为证据，**绝不把攻击/警戒指令或射程内姿态当作已开火**（终局姿态仅记录在 `combat.end_state.attack_intent_edges`）。
   - 近期窗口长度精确覆盖 `recent_ticks = max(1, world.ticks(recent_s))` 拍，即闭区间 `[max(0, world.tick - recent_ticks + 1), world.tick]`（例如 `recent_s = 1/hz` 时仅含终局同拍 `[tick, tick]`）。
   - 重放完整 `world.events` 时按 `pact_began`/`pact_ended` 顺序维护当时盟约/停火状态，并跟踪在途敌对投射物，**绝不用终局盟约倒推重写过去**：先交战后结盟/停火时历史敌对战斗仍如实保留（终局若全部存活方均已停火/结盟，`primary_category` 为 `diplomatic_truce_or_alliance` 且不再报告 `ongoing_*_combat`）；结盟期间的友军溅射即使事后解盟也不会被误算为敌对交战。
   - 按存活阵营间**有效伤害/战斗阵亡（`actual > 0` 或战斗击杀）的有向边** `active_damage_edges` 归类：存在有向环（含两方对射 `reciprocal_damage_pairs` 与三方以上环形/混战 `has_damage_cycle=true`）归为 `mutual_combat`（`active_combat_mutual`）；非空无环（如两方同打第三方 `1→3, 2→3` 或无回击链条）归为 `one_sided_combat`（`active_combat_one_sided`）；无有效伤害但有在途投射物归为 `shots_in_flight_only`；无有效伤害且无在途投射物但近期存在存活方间敌对开火（如全未命中或全 0 伤害溢出）归为 `no_effective_damage`（`combat_no_effective_damage`）；其余按历史是否发生敌对战斗区分 `combat_ceased` 与 `no_combat`。
   - `trace=False` 或 `world.events` 截断/与 `world.counts` 不一致时：若整局战斗计数全为 `0`，仍可证明 `no_combat`（若存在经济事件或无 `Endgame` 的出局计数，相应字段标记 `partial` 并登记未知项）；若整局存在过战斗，即使终局存在攻击指令，近期交战状态也严格保持 `"unknown"`/`null` 而不臆测 `mutual_combat`，同时对仍有移动单位但曾有移动单位损失的席位显式登记 `timeline.last_mobile_lost_tick` 未知项。

## 实证案例：`skirmishes(4200)` 第 4 个 `open` 三方局（种子 17）

使用公开规则 `sim/standard.json` + 综合开局 `sim/combined.json`，复现 `sim.acceptance.skirmishes(4200)` 第 4 局（`terrain="open"`、`teams=(None, None, None)`、`strategies=("balanced", "rush", "boom")`、`limit_s=4200`、`hz=2`、`seed=17`）：

```bash
python3 -E -S -B -m sim.timeout_report skirmish --case 4 --seed 17 --seconds 4200
python3 -E -S -B -m sim.timeout_report skirmish --case 4 --seed 17 --seconds 4200 --reverse
```

在正向（`reverse=False`）与镜像反向（`reverse=True`）两次独立运行中（`rules_fingerprint=24ddde3f958eca968e93975b2f2f37be3dfd255d7c7562459f721c00cb6d9583`，完整日志各 `43,753` 条事件，`unknowns=[]`），结果、归因、各席存活/实体/时间线与交战统计完全一致，实测证据如下：

- **终局与规则**：在 `tick=8400`（`4200s`）结算为 `status="timeout"`、`winners=[]`、`reason="timeout"`。生效模式为 `conquest`（`systems.endgame`，`alive.producers=true`、`alive.garrisoned=true`、`alive.foundations=false`、`time.tiebreak="timeout"`）。
- **1 号席（`solo:1`，`balanced`）人口为 0 仍未出局的具体原因**：
  - 峰值人口 `51`，在 **`tick=7933`（`3966.5s`）失去最后一名移动单位**，之后持续 **233.5 秒（467 拍）** 维持 `pop=0`、`mobile_total=0`、`workers_total=0`、`garrisoned=0`、`queued_unit_count=0`。
  - 未被淘汰是因为场上仍剩 **39 座已完工建筑**（总血量 `30,152`），其中 **8 座已完工生产建筑**（总血量 `13,936`）满足 `conquest` 的 `alive.producers=true` 存活条件：`town_center` ×2（`4,800 HP`）、`workshop` ×1（`1,536/1,800 HP`）、`monastery` ×1（`1,800 HP`）、`market` ×1（`1,600 HP`）、`range` ×1（`1,500 HP`）、`stable` ×1（`1,500 HP`）、`barracks` ×1（`1,200 HP`）。
  - **直接产兵受阻**：终局库存为 `food=7, wood=17, gold=66, stone=530`（`pop_limit=60`，时代 4），11 个已解锁可训练兵种全部无法直接入队（`blockers=["insufficient_stock"]`，最近缺口为 `crossbowman` 差 `8` 木；`villager` 差 `43` 粮），且无工人采集，因而 `only_producer_buildings=true`、`unable_to_produce_or_gather=true`。补充事实：本局启用了 `exchange` 且 1 号席保有 1 座市场与 `530` 石头（`market_exchange.can_sell_lot=true`），但内置 `Governor` 不执行市场买卖指令。
- **2 号席（`solo:2`，`rush`）**：在 `tick=7792`（`3896.0s`）失去最后一名移动单位，并于 **`tick=8188`（`4094.0s`）被淘汰**（距 4200s 上限仅剩 **106 秒 / 212 拍**）。
- **3 号席（`solo:3`，`boom`）与终局交战状态**：
  - 终局仍存活，`pop=60/60`（受住房上限 `60` 限制，`blockers=["population_cap"]`），拥有 `38` 名活跃村民与 `22` 名作战单位（`8` 骑士、`7` 弩手、`6` 长戟兵、`1` 冲车）。
  - 终局仍处于**单方持续围攻**（`combat.status="one_sided_combat"`，`primary_category="active_combat_one_sided"`，`active_damage_edges=[["solo:3", "solo:1"]]`，`reciprocal_damage_pairs=[]`，`since_last_hostile_combat_s=0`）：全部 `22` 名作战单位对 1 号席建筑保持 `attack` 指令（`18` 名处于射程内），`tick=8400` 仍有 `4` 发弩箭飞向 1 号席；最后 60 秒（精确 120 拍 `ticks 8281..8400`）3 号席开火 `224` 次、未命中 `18` 次、命中 `202` 次（其中有效伤害 `201` 次，实际伤害 `1,241`，`1,027` 落在 1 号席、`214` 清理已出局 2 号席残留建筑），1 号席造成伤害 `0`。
- **归因结论**：并非结算错误，而是规则与时限共同作用的结果——3 号席在 `4094s` 才清完 2 号席，随后正在围攻 1 号席总血量 `13,936` 的 8 座生产建筑，尚未拆除完毕即触达 `4200s` 时限；按现行规则，超时不推断胜者。

## 命令行复现与测试

```bash
# 1. 复现第 4 个 open 三方局公开规则种子 17（支持 --reverse、--recent-s、--no-trace、--output）
python3 -E -S -B -m sim.timeout_report skirmish --case 4 --seed 17 --seconds 4200

# 2. 自定义常规对局诊断
python3 -E -S -B -m sim.timeout_report match --teams 1,1,2 --terrain open --seed 3 --seconds 120

# 3. 声明式 JSON 场景诊断
python3 -E -S -B -m sim.timeout_report scenario path/to/scenario.json

# 4. 运行基础对照与扩展回归测试
python3 -E -S -B -m unittest sim.tests.test_timeout_report sim.tests.test_timeout_controls -v
```

## 适用边界与局限

- 本模块仅解释离线模拟器的公开状态与已记录事件，不代表实机表现或 AI 强度。
- 生产可交付性与队列预计时间按终局静态快照逐建筑推算，不模拟未来单位移动、战斗伤亡、跨建筑竞争同一人口余量或未完成科技对住房/人口上限的后续改动。
- 引擎中存在不写事件的静默转闲置路径（见 [accounting.md](accounting.md)），因此仅报告终局瞬时闲置单位数，不估算整局累计闲置时长。
- `market_exchange` 仅检查规则与库存是否允许买卖一手货物，不推断控制器策略是否会执行市场交易。
