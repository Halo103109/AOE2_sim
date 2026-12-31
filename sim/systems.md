# 系统分派：终局、交换、关系、施工、采集、目标与战场

[入口](systems.py) · [测试](tests/test_world_systems.py) · [整合测试](tests/test_integrated_economy.py) · [目标整合测试](tests/test_integrated_goals.py) · [战场战斗测试](tests/test_field_combat.py) · [终局](endgame.md) · [交换](exchange.md) · [关系](relations.py) · [施工](construction.md) · [采集](harvest.md) · [目标](objectives.md) · [战场](battlefield.md)

`World(..., systems=None)` 的默认值保持原有引擎不变。传入非空字典后，World 会为字典中的每个键挂接一个模块实例。下表列出已接入的系统。

| 键 | 模块 | 子配置 | 实例 |
| --- | --- | --- | --- |
| `endgame` | `sim.endgame.Endgame` | [endgame.md](endgame.md) 中的 JSON | `w.systems.endgame` |
| `exchange` | `sim.exchange.Exchange` | [exchange.md](exchange.md) 中的 JSON | `w.systems.exchange` |
| `relations` | `sim.relations.Relations` | `locked_teams`、`shared_vision`、`offer_s`、`truce_s`、`gates` | `w.systems.relations` |
| `construction` | `sim.construction.Construction` | [construction.md](construction.md) 中的 JSON | `w.construction` |
| `harvest` | `sim.harvest.Harvest.from_settings` | `sim.harvest.v1` 配置，另可加独立的 `farm_sources` | `w.harvest` |
| `arrival` | `sim.arrival.Arrival` | `crowding_radii` 取 0 到 4，`building_edge` 为布尔值，详见[开局核验](../docs/script-host.md#较长开局的核验方法) | `w.systems.arrival` |
| `navigation` | `sim.navigation.Navigation` | 空字典或 `{"invalidation": "affected_v1"}`，见下文[路径失效](#路径失效navigation) | `w.systems.navigation` |
| `livestock` | `sim.livestock.Livestock` | 配合采集来源，见[羊群对象](../docs/script-host.md#一群牲畜与多个可选对象) | `w.livestock` |
| `wildlife` | `sim.wildlife.Wildlife` | [wildlife.md](wildlife.md) 中的 JSON，需要 `harvest`，不能与 `livestock` 同用 | `w.systems.wildlife`，同时是 `w.livestock` |
| `incoming` | `sim.incoming.Incoming` | 空字典。记录本席可见发射者向本席发射的弹道，见[来袭观测](../docs/script-host.md#来袭观测) | `w.systems.incoming` |
| `objectives` | `sim.objectives.Objectives` | [objectives.md](objectives.md) 中的 JSON | `w.objectives` |
| `battlefield` | `sim.battlefield.Battlefield` | [battlefield.md](battlefield.md) 中的 JSON | `w.battlefield` |
| `building_guard` | `sim.posture.BuildingGuard` | 空对象，默认关闭。已完工的固定火力建筑失去指定目标时恢复警戒，记录 `guard_resumed`。详见[同局面复核](../docs/stable-endgame-188329.md) | `w.systems.modules["building_guard"]` |
| `timing` | `sim.attack_clock.AttackClock` | 空对象，累计装填小数拍 | `w.systems.timing` |
| `projectiles` | `sim.projectiles.Projectiles` | `default`、`weapons` | `w.systems.projectiles` |
| `auras` | `sim.auras.Auras` | `effects` | `w.systems.auras` |
| `volley` | `sim.volley.Volleys` | `weapons`，逐类型设置权重和上限 | `w.systems.volley` |
| `bursts` | `sim.bursts.Bursts` | [bursts.md](bursts.md) 中的 JSON，`schema` 与 `weapons` 必填 | `w.systems.bursts` |

[战斗配置与复现](combat.md)包含发射间隔、射线相交、落点爆炸、驻军加箭及按席生效的科技和增益。

`w.construction`、`w.harvest`、`w.objectives`、`w.battlefield` 在未启用时为 `None`，启用后指向 `w.systems` 中对应实例。`World` 与 `economy` 仅经 `w.systems` 分派命令、规划、移除回调、结算、审计与视图，事后给 `w.construction`、`w.harvest`、`w.objectives` 赋值不会接入这些钩子。`sim.combat` 的地势修正与溅射直接读取 `w.battlefield`（要求为 `Battlefield` 实例），`heal` 命令和治疗规划仍经 `w.systems` 分派。

子配置为 `null` 或 `{}` 时尝试使用对应模块默认值。`volley` 仍须传入 `weapons`，`bursts` 仍须传入 `schema` 与 `weapons`。`harvest` 为空或只含 `farm_sources` 时使用 `harvest.default_config()`。出现未知键、非字典值或非法子配置时，构造 `World` 会直接抛出 `ValueError`。各模块子配置均须为内联 JSON 对象或 `null`，字符串（例如文件路径）一律拒绝，不读文件，不导入模块。依赖规则和地图的配置在 `World` 建立席位后立即经 `Systems.bind` 检查，`farm_sources` 的键须为规则中的专用供给建筑且来源接受其资源与介质，目标配置的兵种、建筑与坐标须与规则和地图相符。依赖规则的终局配置在第一拍检查，非法时同样抛出异常。所有异常都不会被吞掉。

只启用 `objectives` 而没有 `endgame` 时，系统自动挂接 `Endgame({})`（沿用 `World.victory`），保证目标达成一定有人结算；此时也就开放了 `resign` 命令。沙盒模式按惯例不因目标提前结束。

```json
{"endgame": {"detail": true, "time": {"limit_s": 1800, "tiebreak": "score"}},
 "exchange": {"lot": 100},
 "relations": {"locked_teams": false, "shared_vision": true, "truce_s": 60}}
```

`sim.systems.SYSTEMS` 是从配置键到构造函数的有序字典，主控以后可以在这里登记新模块。World 只调用 `Systems` 的一组小接口：`victory`、`limit_s`、`bind`、`allied`、`partner`、`vision`、`command`、`replaced`、`plan`、`on_removed`、`settle`、`finish`、`view`、`audit`、`state`、`report`。

## 入口

- `match.setup` 读取开局书中的 `book.get("systems")`。
- 场景 JSON 读取顶层的 `"systems"` 键。
- `Arena` 增加可选字段 `systems`。为 `None` 时，`arena.play` 的 `settings` 和 Session 规格中都不写入这个键，因此已有记录的摘要不变。
- `Session` 把这些配置原样嵌入规格，跨进程保存和读取时会重建相同的系统。决策间隔和冻结时钟的行为不变。

## 最小多席示例

在仓库根目录可直接运行以下三席（2 对 1）脚本，验证系统分派、市场买入、伙伴治疗、采集登记、据点结算与复式审计。

```python
from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit

slots = [Slot(1, team=1, stock=(300, 300, 300, 0), age=3),
         Slot(2, team=1, stock=(300, 300, 300, 0), age=3), Slot(3, age=3)]
cfg = {"endgame": {"detail": True}, "exchange": {}, "relations": {"shared_vision": True},
       "construction": {}, "harvest": {}, "battlefield": {"healers": {"monk": {"range": 2.0, "rate": 4.0}}},
       "objectives": {"sites": [{"id": 1, "pos": [16.0, 10.0]}], "site_rules": {"capture_s": 1.0, "hold_s": 2.0}}}
w = World(Grid.plain(32, 20), slots, rules=Rules.load("sim/standard.json"), victory="conquest", limit_s=30, systems=cfg)
for k, pos in ((1, (8, 4)), (2, (8, 16)), (3, (28, 16))):
    w.spawn(k, "town_center", pos)
m1, monk, ally = w.spawn(1, "market", (4, 4)), w.spawn(1, "monk", (12.5, 10.5)), w.spawn(2, "militia", (13.5, 10.5), hp=20)
w.resource("food", (10.5, 4.5), 50, source="berry")
w.issue({1: [Order(m1, "buy", item="food"), Order(monk, "heal", w.contact_id(1, ally))],
         2: [Order(ally, "move", point=(16.0, 10.0))]})
w.advance(until=10)
audit(w)
print(w.outcome, w.observe(1).modules, w.units[ally].hp)
```

## 唯一的胜利模式与时间上限

挂接了终局模块时，`endgame.victory`（如果设置）决定 `World.victory`，`endgame.time.limit_s`（如果设置）决定 `World.limit`。否则使用 World 构造参数中的值。这样 World、Session 的步进上限和终局判定只有一个有效上限，终局模块在第一拍检查两者一致。

## 每拍流程

1. `World.issue`：模块动词交给 `Systems.command` 处理，其余命令仍由原有逻辑处理。命令被接受后，如果某个商队的 `trade` 命令被别的命令替换，会调用 `Exchange.cancel` 作废这条商路，未送达的货物随之丢失。
2. `World.step` 阶段，命令为 `trade`、`repair`、`take_relic`、`store_relic`、`drop_relic`、`heal` 的单位分别由 `Exchange.plan`、`Construction.plan`、`Objectives.plan`、`Battlefield.plan` 移动（`Systems.planned`），其余单位不变。治疗只读本拍开头统一刷新的视野。随后的 `combat._launch` 与 `combat.resolve` 在 `w.battlefield` 为 `Battlefield` 实例时自动调用 `Battlefield.adjust`（读取 `Grid.elevation`）与 `Battlefield.splash`。
3. `World.kill` 在 `economy.on_death` 之后调用 `World.on_removed(u)`。终局模块清除单位时也调用这个方法；取消施工删除地基后同样调用（不产生死亡事件或战损）。它再分派给 `Exchange`、`Relations`、`Construction`、`Objectives` 的 `on_death`。也就是说，死亡、投降清除与取消地基共用同一个对象移除回调。采集模块不在这里结算，见下文“采集”。
4. `World._finish`：先调用 `Systems.settle`：`Harvest.finish` 结算腐败与枯竭，`Objectives.finish` 结算圣物、据点、计时与被动收入，并把本拍达标阵营写入 `w.goal_sides`。随后挂接了终局模块时由 `Endgame.finish` 处理投降、淘汰和判定，否则走原有结算。最后 `Systems.finish`：对局尚未结束时调用 `Relations.finish` 提交外交和城门变更（结成同盟或临时休战时清除双方之间的攻击命令和瞄准状态），然后 `Objectives.sync` 按本拍最终视野刷新各席目标记忆。之后的 `observe` 不再改变状态，因此是否观察不影响校验和。

## 命令与席位验证

| 动词 | target | 说明 |
| --- | --- | --- |
| `resign` | `0` 或本席席位号 | 必须由本席自己的单位发出（`World._install` 已保证），不能为其他席位投降，否则返回 `not_own_seat`。申请在本拍结束时生效。投降席位的生产队列被中断，人口预留释放，队伍按 `credit` 结算。 |
| `buy` / `sell` | — | 由本席已完工的市场发出，`item` 为非黄金资源。 |
| `tribute` | 其他在场席位的席位号 | 只能进贡给完全伙伴，即同队或结盟的席位；休战不算。 |
| `trade` | 本席视野中的站点句柄 | 使用原始裁判 ID 会被拒绝，返回 `no_visible_station`。 |
| `offer_*` / `accept_*` / `break_*` / `withdraw_offer` / `decline_offer` | 其他在场席位 | `locked_teams` 为真时返回 `teams_locked`。 |
| `gate_*` | `0` 或伙伴席位 | `gate_lock` 与 `gate_unlock` 取 `0`，`gate_allow` 与 `gate_revoke` 取在场伙伴席位。权限变更在拍末由 `Relations.finish` 提交后，`World._refresh` 调用 `Passage.update` 按本席可见或己方城门查询 `Relations.passable`（雾中城门保留既有记忆），分别更新寻路层 `w.routes[owner].walkable` 与物理层 `World.travel_grid(owner)`（`Passage.physical[owner]`），供 `combat.travel`、`combat._sidestep` 与 `combat.move` 判定实际通行。 |

`Session` 的人工命令在进入 World 之前还会做一次寻址检查，不合格时抛出 `ValueError`，整批命令都不会推进：`resign` 只能指向本席；`tribute` 和外交命令必须指向其他在场席位；`trade` 必须使用视野中的句柄或本席自己的 ID；`buy`、`sell`、`tribute` 必须带 `item`。

## 视图与可见性

挂接了系统时，`observe` 返回 `View` 的子类 `SystemsView`。未挂接时仍然返回原来的 `View`，因此旧记录中各席位观察的摘要不变。新增字段如下，只包含本席可见的信息：

- `allies`：战斗保护关系，包括同队、同盟和休战；`partners`：完全伙伴，包括同队和同盟。
- `vision`：本席共享哪些席位的视野。只共享直接伙伴的视野，伙伴的伙伴不算。`World._refresh` 按这个集合合并视野。
- `relations`：本席的 `RelationView`，只包含本席收到或发出的邀约，以及本席城门的许可。
- `quotes`：公开的市场价格；`routes`：本席商路的 `(商队 ID, 本席句柄, 阶段, 货值)`，不暴露其他席位的裁判 ID。
- `resign_pending`：本席是否有尚未生效的投降申请。

## 盟友进贡账本（aid）

在 `systems` 同时设置 `exchange`、`relations` 和 `aid`。三者均可使用空对象。旧的 `Order(market, "tribute", peer, item="wood")` 按固定批量从发送人扣费，税从批量内扣。

新增的 `Tribute(market, "tribute", peer, item="wood", amount=100)` 中，`amount` 是期望对方收到的正整数。费用按实际净额乘税率向上取整，发送人另付。默认税率下有 130 木材时对方可收到 100，只有 65 时最多收到 50。可通过 `aid.rates` 按本地科技名称配置更低税率，生效条件为出资席已研究该科技。未配置的科技不改变税率。进贡不消耗生产队列，按输入顺序执行。所有扣款、进账和税费由 `audit` 对照总账与双方明细。命令超过库存会缩减，余额不足以发送一个单位时拒绝。

`view.relations.received` 只含本席累计净收款，按出资席编号排序，资源顺序为食物、木材、黄金、石头。收款细节不进入其他席的视野。账本不依赖事件录制，支持分叉和命令回放。两类订单的计费方式不可混用。

## 施工（construction）

- 地基：扣款前要求覆盖格全部 `w.grid.buildable`（不能在浅滩 `=`、森林、任何建筑包括可通行农田上建造），否则返回 `occupied` 且不扣款。这一检查对未启用系统的引擎同样生效：原先这些位置会在扣款后由 `Grid.place` 抛异常，合法建造不受影响。
- `economy._foundation` 扣款并生成地基后、`economy._renew` 扣款并开始续种后调用 `Construction.register` 记录实付成本。
- 工人走到目标后，`economy.plan` 以 `Construction.contribute` 的整拍工作量代替固定减 1；`work_seen`（`View.building_workers`）只记录本拍被模块接受的真实施工工人，走在路上的不记录。竣工或续种完成时调用 `Construction.completed`。
- `economy.produce` 新单位出生后调用 `Construction.trained`，按集结点下发移动命令。
- 命令：`repair`（目标为本方单位）、`cancel_build`（由地基自身发出，按剩余工时退款并释放工人与占地）、`rally`（`point` 为空时清除）、`cancel_job`（`target` 为队列下标）。原有 `cancel`（取消队首）保留。

## 采集（harvest）

- `World.resource(..., source=None)`：`source` 为来源名，需要启用采集系统。农田未指定来源时取 `farm_sources[建筑名]`。来源名、资源种类与介质先经 `Harvest.check` 校验，全部通过后才创建并登记节点；失败时节点表、节点序号与模块状态都不变。场景 `nodes` 的记录可直接写 `"source"`。未登记节点保持原有规则。
- 下单：已登记节点由 `Harvest.allowed` 决定谁能采（例如岸边鱼群允许村民、深海鱼群只允许渔船）。判断只读节点的固定种类、介质与来源，不读裁判端的实时余量，不会泄露未见数量。
- 采集：基础量为席位自己的 `rates`，经 `Harvest.work` 调整后累加到 `u.work`；主控照旧换算整数、扣节点余量、加携带量，随后调用 `Harvest.on_collect` 记账。续种完成时调用 `Harvest.on_renew`。
- 农田被摧毁或随投降清除时，余量只在 `economy.on_death` 清零处由 `Harvest.on_destroy` 记一次，不经 `on_removed`，避免重复计数。
- 腐败与枯竭事件在 `Systems.settle` 中结算；`Harvest.audit` 进入 `economy.audit`，核对 `初始 + 补种 = 余量 + 采集 + 腐败 + 摧毁`。

## 目标（objectives）与胜负

- 命令：`take_relic`（`target` 为公开的圣物编号）、`store_relic`（本方已完工的存放建筑）、`drop_relic`。死亡、投降清除与取消地基都会经 `on_removed` 调用 `Objectives.on_death`，携带者的圣物就地落下。
- `Objectives.finish` 每拍只运行一次，同拍重复调用会抛出 `ValueError`，不会重复计时或重复发放收入。被动收入记为 `objective_in`，`economy.audit` 的库存守恒式包含这一项。
- 胜负优先级（`Endgame._decide`）：
  1. 投降或淘汰后只剩一个阵营（`await_shots` 时等在途弹丸落地）：该阵营胜，全部出局为平局。同拍有人达成目标也以此为先。
  2. 奇观或目标达标：只有一个阵营达标则胜；同拍多个阵营达标时，按各规则的 `tie` 判平局，或在全部规则都设为 `continue` 时继续。
  3. 到达时间上限：按 `time.tiebreak` 处理（默认超时无胜者）。
- 阵营按 `Slot.side` 计算：同队席位合并计时，`credit: "team"` 时同队已投降的席位也算胜者。外交同盟不合并阵营。已出局的阵营既不计时，也不会被判为达标。

## 视图

挂接系统后的 `SystemsView` 另有三项：

- `modules`：已挂接的模块名（公开对局设置）。
- `objectives`：本席的 `ObjectiveView`。它不包含未见的圣物、运输者、存放建筑或雾中据点动态；他席单位只给出本席句柄。
- `harvest_sources`：本席见过的节点的 `(本席资源句柄, 来源名)`。不含裁判 ID，也不含未见节点。

默认 `View` 不变。`Session` 对新动词的寻址检查只在视图的 `modules` 含有对应模块时进行：`repair`/`store_relic` 必须指向本方单位，`cancel_job` 下标不为负，`take_relic` 编号为正，`heal` 目标为本方单位或可见句柄。旧录像的回放不受影响。

## 战场（battlefield）

`World(systems={"battlefield": ...})` 已接入实例化（同步设置 `w.battlefield`）、`heal` 命令分派、`Battlefield.plan` 与状态校验和。`sim/combat.py` 已在 `_launch` 和 `resolve` 中接入 `Battlefield.adjust`（读取 `Grid.elevation` 高程）与 `Battlefield.splash`（配置在 `weapons` 中的兵种发射 `FieldShot` 冻结属性）。治疗资格优先使用 `World.partner`，未挂接关系模块时委托 `World.allied`，与同队判断一致，休战不算伙伴。

动态城门物理通行、可采伐树木动态阻挡与开局地形生成均已接入引擎：
- **动态城门通行**（`sim/passage.py`）：`World._refresh` 在更新视野与记忆后调用 `Passage.update(w, owner, mapped, seen)`，对本席己方或当前可见的城门查询 `Relations.passable(w, owner, uid)`，雾中已记城门保持原记忆不泄露远端权限变更；同步更新寻路层 `w.routes[owner].walkable` 并为持有可见许可门的席位缓存物理层 `Passage.physical[owner]`（经 `World.travel_grid(owner)` 返回）。`combat.travel` 先在 `w.routes[u.owner]` 上规划路径，再与 `combat._sidestep`、`combat._steering`（及原生 `sim.native.engine.steering`）一起按 `w.travel_grid(u.owner)` 做实际移动与直线通行校验。
- **可采伐树木动态阻挡**（`sim/passage.py`）：`World.resource(..., blocks=True)` 经 `Passage.validate` / `Passage.register` 将木节点登记进物理 `w.grid.forest`；每拍 `World.step` 在 `World._finish()` 之后调用 `Passage.harvested(w)`，当阻塞树木余量归零时发出 `tree_cleared` 并调用 `w.grid.set_forest` 开放物理格；各席寻路层 `w.routes[owner].forest` 由 `World._refresh` 调用 `Passage.update` 按本席资源记忆与已发现静态林地同步。
- **开局地形生成**：`match.setup` 在开局书配置了 `landscape` 时调用 `sim.landscape.layout(cfg, reverse, book, seed)` 生成高程、浅滩与林地资源点，并按需带 `blocks` 与 `landscape_sources` 写入 `World.resource`。

## 路径失效（navigation）

默认引擎把本席寻路层的 `revision` 写进路径键，所以任何已知建筑变化都会让本席所有路径重算。重算可能选中另一条等长路线，远处盖一座房也会改变军队走法。启用 `navigation` 后改为按影响处理：

| 本席已知变化 | 处理 |
| --- | --- |
| 新增障碍碰到剩余路径，含斜穿的转角两侧和单位所在格 | 只清掉这些路径，当拍重算 |
| 新增障碍没有碰到剩余路径 | 保留路径，也保留“不可达”结论，因为多一个障碍不会让它变得可达 |
| 任何格子开放（拆墙、开门、砍树、建筑消失） | 保守处理：本席该介质的路径和不可达结论全部重算。陆地和水域分开计 |
| 通行没有变化（可通行农田、同位置升级） | 不处理 |

- 只比较 `w.routes[owner]` 前后两次的阻挡格，不读物理地图。未侦察的变化不影响路径、寻路次数和模块状态。
- 是否碰到由 `Grid.straight` 判定，与寻路使用同一套转角规则和同一后端（Python 或 Rust）。寻路本来就不计单位半径，这里也一样。带射程的路径只看到终点为止，终点与目标之间可以盖房。
- 每步移动仍由 `World.travel_grid` 做实际通行检查，还没看到的障碍也不会被穿过。
- 路径键的末位由 `World.route_version` 提供，未启用时就是原来的 `revision`。启用后恒为 0，由模块直接清掉失效的路径和不可达结论。新代码要缓存路径时应使用它。
- 模块状态和配置都进入校验和，随命令回放、分叉、`sim.per.host_snapshot` 与 Studio 恢复点保存。

**状态身份**：下一拍清掉哪些路径，取决于上一拍各席已知的阻挡格，只看当前地图无法得知。因此 `Navigation.state()` 的 `known_blocked` 按席位列出排序后的全部阻挡格，陆地和水域都在内（格子属于哪种介质由固定地形决定）。

- 当前地图相同、但上一拍已知阻挡不同的两个世界，校验和不同。下一拍同步后，如果路径等其余状态也相同，校验和就重新一致。模块不保留累计次数。
- 校验和只读取这份记录，不会提前同步，所以取样不影响后续走位。
- 这份记录只供裁判和存档使用，不出现在任何席位的观察中。
- 早期候选版（PR #86）的摘要缺少这些阻挡格。用它启用 `navigation` 录下的对局和快照会在载入时报不一致，不会被改写，需要用新版重录。未启用的旧文件不受影响。

**启用策略**：默认关闭，旧录像、旧存档和冻结实验的结果不变，也不会自动迁移。新实验需在 `systems` 中显式写入，建议写全 `affected_v1`。以后若改变判定规则，应新增名称而不是改变它的含义。启用会改变走位，因此结果不能与未启用的训练或评估数据直接比较。

```json
{"navigation": {"invalidation": "affected_v1"}}
```

[测试](tests/test_path_invalidation.py)

## 审计与校验和

- `economy.audit` 的库存守恒公式增加了 `trade_in - trade_out`，并要求这两项不为负。挂接了交换模块时，还会调用 `Exchange.check` 核对明细账。
- `economy.audit` 的库存守恒式另含 `+ objective_in`；挂接采集系统时调用 `Harvest.audit`。
- `World.checksum` 在挂接系统时会包含 `systems`，内容为 `schema`、配置 `settings` 与各模块 `state()` 的完整状态（施工工地与修理账本、采集节点账、目标状态与记忆等，`Battlefield.state()` 返回空字典而其规则保存在 `settings` 中）。未挂接时，校验和的输入字典与原来完全相同。`w.goal_sides` 每拍由目标状态重新计算，不单独入校验和。
- `run.report` 在挂接系统时增加 `systems` 字段：终局积分榜、交换价格与明细，以及外交条约与邀约。

## 兼容性

- `systems=None` 或 `{}` 时，逐事件结果、校验和、观察、报告和 Session 存档摘要都与接入前相同。
- 旧的交换模块测试中有自定义 `w.partner` 的情况，语义保持不变：没有关系模块时，`World.partner` 委托 `World.allied`（默认即同队判断），子类或实例上重写的版本优先。
- `tests/test_integrated_economy.py` 固定了整合前合并提交 `10623b8` 上一段默认对局的校验和、事件、报告、各席观察与 Session 摘要，用来证明未设置系统时摘要不变。
- `World.kill` 通过类方法分派 `on_removed`：子类重写会生效，只在实例上替换的属性只能收到终局模块的清除，收不到死亡事件。
