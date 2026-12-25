# Post-Match Accounting (`sim/accounting.py`)

只读裁判侧赛后对账接口，用于在 `trace=True` 的完整对局后核对任意人数、任意席位 ID 与任意队伍组合的经济、兵力/建筑存量、实际伤害、运输载具折损、闲置与卡阻状态及阵营结算。

- **只读与隔离**：`summarize(world)` 仅读取 `World` 状态与裁判事件，不修改 `world`（也不触发 `_refresh()`），不向任何玩家控制器暴露视野外信息。
- **独立标准库**：仅依赖 Python 3.11+ 标准库与 `sim` 内部模块，返回结果严格可 JSON 序列化（`sim.accounting.v1`）。

## 接口

```python
import json
from sim.accounting import summarize
from sim.match import Match, setup
from sim.run import run

w, bots = setup(Match(teams=(1, 1, 2), limit_s=120), seed=7, trace=True)
run(w, bots, interval=3)
report = summarize(w)
json.dumps(report, allow_nan=False)
```

### `summarize(world, *, partial=False) -> dict`

- **完整 trace（默认 `partial=False`）**：校验 `world.trace` 为真且 `world.events` 的事件总数与各类事件计数同 `world.counts` 完全一致。若 `trace=False` 或 `world.events` 已被清空/截断（例如 `sim.batch` 分段清空），直接抛出 `ValueError` 明确拒绝，避免把缺失账目静默归零。
- **部分结果（`partial=True`）**：当 trace 关闭或被截断时，仍输出基于终局状态可核对的库存、携带、人口、剩余 HP、终局闲置/卡阻快照与世界累计计数；所有依赖完整事件流的字段（伤害、击杀、取消明细、分类支出、升级转化、事件计数、全量实体闭环）显式输出 `null`，绝不默认填 `0`，且 `reconciliation.ok` 为 `false`、`trace.complete` 为 `false`。

## 对账规则

1. **实体生命周期闭环**（按玩家及兵种/建筑分别核对）：
   `initial + trained + foundations + direct_spawn + upgraded_in - upgraded_out - deaths - removed = alive`（且不存在未记录事件的静默消失 `removed_without_death`）。
   - 科技兵线升级（`researched` 触发的 `convert`/`conversions`）记录在 `upgraded_in`/`upgraded_out` 与 `upgrades` 清单，不计为死亡；并同步更新在排队的兵种名称。
   - 合法的非死亡离场（如 `endgame` 的 `mode="remove"` 发出的 `removed` 事件、`construction` 的 `cancel_build` 取消普通地基发出的 `build_cancelled` 事件）计入 `removed` 并从存活预期中扣减，不计入 `deaths`/`losses`；未发事件即从 `world.units` 消失仍报 `removed_without_death`。
   - 地基（`foundation`）与建成（`constructed`）、补种（`reseeding`/`renewed`）分开统计；同时复核 `world.produced`、`world.constructed`、`world.renewed`、`world.losses` 与活跃队列（按 `(item, cost)` 校验，并支持 `cancel_job` 的 `index`）。
2. **经济与携带闭环**（每类资源 `food`/`wood`/`gold`/`stone` 与 `total`）：
   - 库存：`stock == initial_stock + delivered + refund + trade_in + objective_in - spent - trade_out`（且库存非负）。
   - 携带：`collected == delivered + carrying + cargo_lost`。
   - `trade_in`、`trade_out`、`objective_in` 作为 `player.totals` 的可选账目单独呈现（`optional_ledgers` 标注是否出现），未知账目键直接标为对账错误。
   - 完整 trace 下交叉核对 `spent`（按 `train`/`research`/`build`/`renew`/`repair` 分类，其中付费修理按裁判侧 `repair_paid` 事件逐笔核算付款席位实付开销并校验事件合法性，缺失或异常触发 `event_spent_mismatch` / `invalid_repair_event`）、`refund`（`cancelled` 与 `build_cancelled`）、`delivered`（`delivery`）与 `interrupted`；当启用 `exchange`/`objectives` 或存在对应事件时，同步核对 `trade_in`/`trade_out`（`market_buy`/`market_sell`/`tribute`/`trade_delivered`）与 `objective_in`（`objective_income`）。
3. **HP 分组、实际伤害与 Overkill**：
   - `hp` 按总计、`units`/`buildings`、`by_group` 与 `by_kind` 输出剩余 HP、最大 HP 与剩余资源价值。
   - `damage_dealt` / `damage_taken` 严格区分实际伤害 `actual`、溢出伤害 `overkill` 与原始伤害 `raw`，按 `units`/`buildings`、具体建筑（如 `town_center`、`castle`）、具体兵种（如 `ram`）、受害兵种与受害分组（如 `cavalry`、`building`）统计。
   - 配置了范围武器（`battlefield.weapons`）或移动弹体（`projectiles`）时，引擎的 `damage` 事件以布尔字段 `splash` 写明来源：直接命中、拦截和穿透为 `false`，范围波及为 `true`。对账优先采用该字段，数值取实际扣血 `actual`，不取 `impact` 中的结算前提议伤害。
   - 两者都未配置时只有对原目标的直接命中，事件不带该字段，格式与旧版一致，原推断结果正确。
   - 没有该字段的旧事件沿用原推断（同拍次要目标，或多命中列表 `hits`/`targets`）。移动弹体的实际接触拍可能不同于 `fire.impact`，因此旧事件的 `splash` 子项可能漏记或误记，报告不会补造缺失的来源；总伤害、溢出和击杀不受影响。
   - 单独汇总 `splash` 与 `friendly_fire`；启用 `relations` 时按事件流中的 `pact_began`/`pact_ended` 还原发生当拍的同盟关系判定友伤与友杀。
   - `deaths.loss_cost` / `loss_value` 是**终局替换价值**：阵亡数量乘以该席终局规则（含后续科技）下的单价，不是历史支付。之后研究降价科技会改变同一次阵亡的估值。历史实际投入与退款看 `economy.spent`、`economy.refund` 和 `economy.net_spent`，它们按付款与退款当时的金额记账，不随后续科技重算。
4. **载具与驻军**：
   - 跟踪 `boarded`/`unloaded`、`currently_inside`、沉船或被毁载具导致的 `carrier_lost` 伤亡及对应载具记录，并校验 `capacity_used`。
5. **闲置与卡阻（未知项明示）**：
   - 终局快照精确报告 `end_idle_units`（细分工人与军事单位）、`end_blocked_units`（含连续阻塞拍数/秒数 `blocked_ticks`/`blocked_s`）、无人继续施工的 `end_stalled_foundations` 和无可达交付点的 `end_stranded_gatherers`（及对应 `end_stranded_gatherer_ids`），完整 trace 下另附 `blocked`/`sidestep`/`depleted`/`rejected` 事件计数。
   - `end_stranded_gatherers` 仅统计当前席位、非在载具/驻军内、处于 `gather` 返程且 `cargo > 0` 的采集单位：在裁判侧只读物理通行网格（综合地形、浅滩 `=`、阻挡森林、实体建筑与当前席已生效的 `relations` 门禁授权）上，复用 `sim/dropoff.adjacent_berths` 与 `Grid` 连通性判断是否存在至少一座本席、同媒介、可收该携货品种且已完工的可达交付点；仅有跨岛、隔陆、隔墙完全封闭、未完工地基或他席仓库时均记滞留，而浅滩/获准门连通、可绕行、在船内乘员或仅短暂单位拥挤不误报。该检查仅在 `summarize()` 后验执行，不修改 `World` 状态也不向玩家泄露迷雾信息。
   - `end_unreachable_gatherers` 是去程无路的采集单位：命令为 `gather`、不在返程，且在本席已知地图上寻路失败。它与返程的 `end_stranded_gatherers` 互斥。`end_loads_without_depot` 是带货返程、但本席没有任何可收该货的已完工存放点的单位，这些单位在 `gather` 命令下同时计入 `end_stranded_gatherers`。两项各附编号列表，只在数量大于 0 时出现，没有该键即为 0；其他汇总因此逐字节不变，旧字段含义也不变。
   - 由于引擎存在不写事件的静默转闲置路径（如完工后工人转 `idle`、攻击目标脱离记忆、建筑目标消失）且 `blocked` 仅记录起阻时刻，整局累计 `idle_time` 与 `blocked_time_total` 在 `tick > 0` 时显式标为 `status: "unknown"`（数值为 `null`），并记入顶层 `unknowns`，绝不猜测。无法确定来源的伤害或死亡同理标为 `"unknown"`。
6. **阵营与队伍结算**：
   - `players` 以字符串席位 ID 为键；`teams` 按固定队伍 `team:<id>` 或独立席位 `solo:<id>` 聚合胜负、淘汰、经济、实体、HP、伤害、伤亡与终局闲置/卡阻，支持任意人数与非连续席位 ID。

## 局限

- 不直接读取或依赖游戏实机数据与未公开资产；规则参数与胜负结果仅代表当前加载的模拟规则。
- 若未来引擎新增改变库存的新账目键（非 `trade_in`/`trade_out`/`objective_in`），需同步扩展已知账目列表以免触发 `unclassified_total_ledger`。
- `repair_paid` 仅记录在裁判侧事件流（`World.events`），不进入玩家 `View` 或 `sim.perspectives` 导出；若旧录像或被截断/篡改的事件流缺少或损坏修理扣费事件，对账仍严格报错而不静默忽略或猜测。
