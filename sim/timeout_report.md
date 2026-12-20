# 整局超时归因与存活条件审计 (`sim/timeout_report.py`)

[入口](timeout_report.py) · [测试](tests/test_timeout_report.py) · [终局规则](endgame.md) · [验收入口](acceptance.md)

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

### 存活条件与产兵能力口径

1. **存活实体判定**：与 `Endgame._alive` / `World._settle` 逐条对齐：
   - `sandbox`：不启用淘汰，`survival.applicable = false`，`alive_entity_count = null`。
   - `last_standing`：任意残余实体均计存活（`alive_by_reason: {"any_entity": N}`）。
   - `conquest`：按 `alive.units`、`alive.garrisoned`、`alive.producers`、`alive.economy`、`alive.buildings`、`alive.foundations` 精确判定，并输出互斥分桶（`mobile_outside`、`garrisoned`、`completed_buildings`、`foundations`）与理由计数。
2. **产兵与经济标记**：按 `sim/economy.py` 的真实入队与出兵条件逐席核对：
   - 已在队列中的单位任务（`queued_unit_count`），并区分是否因住房被毁导致 `pop_blocked` 或因出口被堵导致 `spawn_blocked`。
   - 当前库存、人口上限（`pop + reserved + unit.pop <= limit`）、已完工生产建筑空位与时代/科技前置下可新排队的兵种（`queueable_units_now`、`queueable_workers_now`）。
   - 无法新排队时列出精确阻滞（`defeated`、`no_completed_producer`、`all_units_locked`、`queue_full`、`population_cap`、`insufficient_stock`），并在全兵种均受库存阻滞时给出最近缺口（`closest_unaffordable_unit`）。
   - 若挂载了 `exchange` 系统，额外以 `market_exchange` 标明是否存在已完工市场及按当前库存能否买卖一手货物；此项仅作规则层面的补充事实，不直接计为可排队产兵。
   - 明确布尔标记：`zero_pop`、`no_mobile_units`、`no_workers`、`only_buildings`、`only_producer_buildings`、`only_non_producer_buildings`、`only_garrisoned`、`only_foundations`、`has_garrisoned_units`、`has_foundations`、`has_queued_units`、`can_continue_producing`、`unable_to_produce_or_gather`。
3. **交战与未知项处理**：
   - `trace` 完整时，按近期窗口（默认 60 秒）与终局瞬态共同区分 `mutual_combat`、`one_sided_combat`、`shots_in_flight_only`、`combat_ceased`、`no_combat`。
   - `trace=False` 或 `world.events` 被截断/与 `world.counts` 不一致时：若整局 `fire`/`damage`/`death` 计数全为 `0`，仍可证明 `no_combat`；若整局存在过战斗，则近期交战、最后交战拍数、未挂 `Endgame` 时的出局拍数/原因及曾有过人口（`peak_pop > 0`）的零人口起始拍数均显式标为 `"unknown"` / `null` 并写入 `unknowns`，绝不静默填 `0`。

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
  - 终局仍处于**单方持续围攻**（`combat.status="one_sided_combat"`，`primary_category="active_combat_one_sided"`，`since_last_hostile_combat_s=0`）：全部 `22` 名作战单位对 1 号席建筑保持 `attack` 指令（`18` 名处于射程内），`tick=8400` 仍有 `4` 发弩箭飞向 1 号席；最后 60 秒（`ticks 8280..8400`）3 号席开火 `224` 次、造成 `1,242.15` 实际伤害（其中 `1,027` 落在 1 号席，`215.15` 清理已出局 2 号席残留建筑），1 号席造成伤害 `0`。
- **归因结论**：并非结算错误，而是规则与时限共同作用的结果——3 号席在 `4094s` 才清完 2 号席，随后正在围攻 1 号席总血量 `13,936` 的 8 座生产建筑，尚未拆除完毕即触达 `4200s` 时限；按现行规则，超时不推断胜者。

## 命令行复现与测试

```bash
# 1. 复现第 4 个 open 三方局公开规则种子 17（支持 --reverse、--recent-s、--no-trace、--output）
python3 -E -S -B -m sim.timeout_report skirmish --case 4 --seed 17 --seconds 4200

# 2. 自定义常规对局诊断
python3 -E -S -B -m sim.timeout_report match --teams 1,1,2 --terrain open --seed 3 --seconds 120

# 3. 声明式 JSON 场景诊断
python3 -E -S -B -m sim.timeout_report scenario path/to/scenario.json

# 4. 运行小型对照与回归测试
python3 -E -S -B -m unittest sim.tests.test_timeout_report -v
```

## 局限

- 本模块仅解释离线模拟器的公开状态与已记录事件，不代表实机表现或 AI 强度。
- 引擎中存在不写事件的静默转闲置路径（见 [accounting.md](accounting.md)），因此仅报告终局瞬时闲置单位数，不估算整局累计闲置时长。
- `market_exchange` 仅检查规则与库存是否允许买卖一手货物，不推断控制器策略是否会执行市场交易。
