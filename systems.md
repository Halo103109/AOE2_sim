# 系统分派：终局、交换与关系

[入口](systems.py) · [测试](tests/test_world_systems.py) · [终局](endgame.md)（其中关于 `kill` 模式不调用回调的说法已由本页取代）· [交换](exchange.md) · [关系](relations.py)

`World(..., systems=None)` 的默认值保持原有引擎不变。传入非空字典后，World 会为字典中的每个键挂接一个模块实例。目前接入三个真实模块：

| 键 | 模块 | 子配置 |
| --- | --- | --- |
| `endgame` | `sim.endgame.Endgame` | [endgame.md](endgame.md) 中的 JSON |
| `exchange` | `sim.exchange.Exchange` | [exchange.md](exchange.md) 中的 JSON |
| `relations` | `sim.relations.Relations` | `locked_teams`、`shared_vision`、`offer_s`、`truce_s`、`gates` |

子配置为 `null` 或 `{}` 时使用该模块的默认值。出现未知键、非字典值或非法子配置时，构造 World 会直接抛出 `ValueError`。依赖规则的终局配置在第一拍检查，同样会抛出异常。所有异常都不会被吞掉。

```json
{"endgame": {"detail": true, "time": {"limit_s": 1800, "tiebreak": "score"}},
 "exchange": {"lot": 100},
 "relations": {"locked_teams": false, "shared_vision": true, "truce_s": 60}}
```

`sim.systems.SYSTEMS` 是从配置键到构造函数的有序字典，主控以后可以在这里登记新模块。World 只调用 `Systems` 的一组小接口：`victory`、`limit_s`、`allied`、`partner`、`vision`、`command`、`replaced`、`plan`、`on_removed`、`finish`、`view`、`audit`、`state`、`report`。

## 入口

- `match.setup` 读取开局书中的 `book.get("systems")`。
- 场景 JSON 读取顶层的 `"systems"` 键。
- `Arena` 增加可选字段 `systems`。为 `None` 时，`arena.play` 的 `settings` 和 Session 规格中都不写入这个键，因此已有记录的摘要不变。
- `Session` 把这些配置原样嵌入规格，跨进程保存和读取时会重建相同的系统。决策间隔和冻结时钟的行为不变。

## 唯一的胜利模式与时间上限

挂接了终局模块时，`endgame.victory`（如果设置）决定 `World.victory`，`endgame.time.limit_s`（如果设置）决定 `World.limit`。否则使用 World 构造参数中的值。这样 World、Session 的步进上限和终局判定只有一个有效上限，终局模块在第一拍检查两者一致。

## 每拍流程

1. `World.issue`：模块动词交给 `Systems.command` 处理，其余命令仍由原有逻辑处理。命令被接受后，如果某个商队的 `trade` 命令被别的命令替换，会调用 `Exchange.cancel` 作废这条商路，未送达的货物随之丢失。
2. `World.step`：命令为 `trade` 的单位由 `Exchange.plan` 移动，其余单位不变。
3. `World.kill` 在 `economy.on_death` 之后调用 `World.on_removed(u)`。终局模块清除单位时也调用这个方法。它再分派给 `Exchange.on_death` 和 `Relations.on_death`。也就是说，死亡和投降清除共用同一个对象移除回调。
4. `World._finish`：挂接了终局模块时由 `Endgame.finish` 处理投降、淘汰和判定，否则走原有结算。之后，如果对局尚未结束，调用 `Relations.finish` 提交外交和城门变更。结成同盟或临时休战时，`Relations` 会清除双方之间的攻击命令和瞄准状态。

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

## 审计与校验和

- `economy.audit` 的库存守恒公式增加了 `trade_in - trade_out`，并要求这两项不为负。挂接了交换模块时，还会调用 `Exchange.check` 核对明细账。
- `World.checksum` 在挂接系统时会包含 `systems`，内容为配置和各模块的完整状态。未挂接时，校验和的输入字典与原来完全相同。
- `run.report` 在挂接系统时增加 `systems` 字段：终局积分榜、交换价格与明细，以及外交条约与邀约。

## 兼容性

- `systems=None` 或 `{}` 时，逐事件结果、校验和、观察、报告和 Session 存档摘要都与接入前相同。
- 旧的交换模块测试中有自定义 `w.partner` 的情况，语义保持不变：没有关系模块时，`World.partner` 等价于同队判断，子类重写的版本优先。
- `World.kill` 通过类方法分派 `on_removed`：子类重写会生效，只在实例上替换的属性只能收到终局模块的清除，收不到死亡事件。
