# 系统分派：终局、交换、关系、施工、采集、目标与战场

[入口](systems.py) · [测试](tests/test_world_systems.py) · [整合测试](tests/test_integrated_economy.py) · [目标整合测试](tests/test_integrated_goals.py) · [终局](endgame.md)（其中关于 `kill` 模式不调用回调的说法已由本页取代）· [交换](exchange.md) · [关系](relations.py) · [施工](construction.md) · [采集](harvest.md) · [目标](objectives.md) · [战场](battlefield.md)

`World(..., systems=None)` 的默认值保持原有引擎不变。传入非空字典后，World 会为字典中的每个键挂接一个模块实例。目前接入七个真实模块：

| 键 | 模块 | 子配置 | 实例 |
| --- | --- | --- | --- |
| `endgame` | `sim.endgame.Endgame` | [endgame.md](endgame.md) 中的 JSON | `w.systems.endgame` |
| `exchange` | `sim.exchange.Exchange` | [exchange.md](exchange.md) 中的 JSON | `w.systems.exchange` |
| `relations` | `sim.relations.Relations` | `locked_teams`、`shared_vision`、`offer_s`、`truce_s`、`gates` | `w.systems.relations` |
| `construction` | `sim.construction.Construction` | [construction.md](construction.md) 中的 JSON | `w.construction` |
| `harvest` | `sim.harvest.Harvest.from_settings` | `sim.harvest.v1` 配置，另可加独立的 `farm_sources` | `w.harvest` |
| `objectives` | `sim.objectives.Objectives` | [objectives.md](objectives.md) 中的 JSON | `w.objectives` |
| `battlefield` | `sim.battlefield.Battlefield` | [battlefield.md](battlefield.md) 中的 JSON | `w.battlefield` |

`w.construction`、`w.harvest`、`w.objectives`、`w.battlefield` 在未启用时为 `None`。它们只是指向 `w.systems` 中同一实例的别名：内核只经 `w.systems` 分派，事后给这些属性赋值不会增加任何钩子（独立模块测试中手工挂接的做法因此保持原样）。

子配置为 `null` 或 `{}` 时使用该模块的默认值；`harvest` 为空或只含 `farm_sources` 时使用 `harvest.default_config()`。出现未知键、非字典值或非法子配置时，构造 World 会直接抛出 `ValueError`。四个新模块的子配置必须是内联 JSON 对象或 `null`：字符串（例如文件路径）一律拒绝，不读文件、不导入模块。依赖规则和地图的配置在 World 有了席位后立即检查（`Systems.bind`）：`farm_sources` 的键必须是规则中的专用供给建筑，来源须接受其资源与介质；目标配置的兵种、建筑与坐标须与规则、地图相符。依赖规则的终局配置在第一拍检查，同样会抛出异常。所有异常都不会被吞掉。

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

## 唯一的胜利模式与时间上限

挂接了终局模块时，`endgame.victory`（如果设置）决定 `World.victory`，`endgame.time.limit_s`（如果设置）决定 `World.limit`。否则使用 World 构造参数中的值。这样 World、Session 的步进上限和终局判定只有一个有效上限，终局模块在第一拍检查两者一致。

## 每拍流程

1. `World.issue`：模块动词交给 `Systems.command` 处理，其余命令仍由原有逻辑处理。命令被接受后，如果某个商队的 `trade` 命令被别的命令替换，会调用 `Exchange.cancel` 作废这条商路，未送达的货物随之丢失。
2. `World.step`：命令为 `trade`、`repair`、`take_relic`/`store_relic`/`drop_relic`、`heal` 的单位分别由 `Exchange.plan`、`Construction.plan`、`Objectives.plan`、`Battlefield.plan` 移动（`Systems.planned`），其余单位不变。治疗只读本拍开头统一刷新的视野。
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
| `gate_*` | `0` 或伙伴席位 | 只修改关系状态，不接入通行寻路层，寻路由主控另行接入。 |

`Session` 的人工命令在进入 World 之前还会做一次寻址检查，不合格时抛出 `ValueError`，整批命令都不会推进：`resign` 只能指向本席；`tribute` 和外交命令必须指向其他在场席位；`trade` 必须使用视野中的句柄或本席自己的 ID；`buy`、`sell`、`tribute` 必须带 `item`。

## 视图与可见性

挂接了系统时，`observe` 返回 `View` 的子类 `SystemsView`。未挂接时仍然返回原来的 `View`，因此旧记录中各席位观察的摘要不变。新增字段如下，只包含本席可见的信息：

- `allies`：战斗保护关系，包括同队、同盟和休战；`partners`：完全伙伴，包括同队和同盟。
- `vision`：本席共享哪些席位的视野。只共享直接伙伴的视野，伙伴的伙伴不算。`World._refresh` 按这个集合合并视野。
- `relations`：本席的 `RelationView`，只包含本席收到或发出的邀约，以及本席城门的许可。
- `quotes`：公开的市场价格；`routes`：本席商路的 `(商队 ID, 本席句柄, 阶段, 货值)`，不暴露其他席位的裁判 ID。
- `resign_pending`：本席是否有尚未生效的投降申请。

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

## 治疗（battlefield）

只接入实例化、`heal` 命令分派、`plan` 与状态。治疗资格优先用 `World.partner`；未挂接关系模块时它委托 `World.allied`，与同队判断一致。射击、溅射与地势伤害修正由另一份工单接入 `combat.py`；城门权限、地形节点阻挡与开局地形配置由主控接入。

## 审计与校验和

- `economy.audit` 的库存守恒公式增加了 `trade_in - trade_out`，并要求这两项不为负。挂接了交换模块时，还会调用 `Exchange.check` 核对明细账。
- `economy.audit` 的库存守恒式另含 `+ objective_in`；挂接采集系统时调用 `Harvest.audit`。
- `World.checksum` 在挂接系统时会包含 `systems`，内容为配置和各模块的完整状态（施工工地与修理账本、采集节点账、目标状态与记忆、战场配置）。未挂接时，校验和的输入字典与原来完全相同。`w.goal_sides` 每拍由目标状态重新计算，不单独入校验和。
- `run.report` 在挂接系统时增加 `systems` 字段：终局积分榜、交换价格与明细，以及外交条约与邀约。

## 兼容性

- `systems=None` 或 `{}` 时，逐事件结果、校验和、观察、报告和 Session 存档摘要都与接入前相同。
- 旧的交换模块测试中有自定义 `w.partner` 的情况，语义保持不变：没有关系模块时，`World.partner` 委托 `World.allied`（默认即同队判断），子类或实例上重写的版本优先。
- `tests/test_integrated_economy.py` 固定了整合前合并提交 `10623b8` 上一段默认对局的校验和、事件、报告、各席观察与 Session 摘要，用来证明未设置系统时摘要不变。
- `World.kill` 通过类方法分派 `on_removed`：子类重写会生效，只在实例上替换的属性只能收到终局模块的清除，收不到死亡事件。
