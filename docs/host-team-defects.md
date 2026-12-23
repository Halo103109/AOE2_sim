# 多人同局验收发现的缺陷

基线 `e163d666af3afa3671dd2c32c096844e6abec25f`。只使用合成 PER 包和模拟器自带规则，没有对照实机。运行时代码未改动，等待主控决定处理方式。

## 同一 tick 的跨席争用总由编号较小的席位获胜

各席基于同一时刻的视图提交命令，但 `World.issue` 按席位编号逐条执行并立即改变世界（`sim/world.py` 中 `sorted(pending, key=lambda pair: pair[0])` 之后的 `_install`）。后处理的席位会遇到前一席刚造成的结果。已确认两处受影响：

| 争用 | 实际结果 | 影响 |
| --- | --- | --- |
| 敌对两席在同一 tick 对同一块空地下达 `build` | 编号小的席位扣费并得到地基，另一席收到 `rejected`，不扣费 | 抢占工地、封堵和前置建筑 |
| 多席在同一 tick 按同一公开报价 `buy` | 编号小的席位按原价成交并抬价，其余席位按新价结算。金额刚好等于报价时收到 `resources` | 共享市场的成交价和能否成交 |

2v2 场景里，交换席位编号而保持出生点、队友、脚本玩家号和脚本不变，赢家从脚本 4 号变成 7 号。只做左右镜像不会改变赢家的席位编号。因此常规换边对局如果不同时轮换席位编号，无法抵消这项偏差。

这不涉及信息泄露。败方回执不说明对手或阻挡物，其资源也没有损失。同 tick 的移动和近战不受影响：换号和镜像后，46 tick 内各席的位置、生命、命令和回执逐项一致。`sim/exchange.md` 说明了价格阶梯，但没有说明同 tick 的席位次序。

### 独立复现

在仓库根目录运行，不依赖测试文件。四席都站在相同位置下达相同命令，只轮换席位编号。

```python
from sim import Order
from sim.match import Match, openings
from sim.per.host_match import Package, ScriptMatch
from sim.per.sources import MappingSource

idle = Package(MappingSource({"idle.per": b"(defrule (true) => (do-nothing))"}), "idle.per")
book = openings()
book["systems"] = {"exchange": {}}
book["start"] = [*book["start"], ["market", 6, 6]]
for teams, rotation, west, south in (((1, 2, 1, 2), 0, 1, 2), ((2, 1, 2, 1), 1, 4, 1)):
    people = (west, south)
    game = ScriptMatch(Match(teams=teams, spacing=25, rotation=rotation),
                       {p: idle for p in range(1, 5) if p not in people}, humans=people, book=book)
    pick = lambda p, kind: next(u.id for u in game.observe(p).own if u.kind == kind)
    # 市场：两席都恰好持有 100 金，公开报价也是 100。
    game.step({p: [Order(pick(p, "market"), "buy", item="food")] for p in people})
    print("market", {n: game.frame(p).receipts[0].accepted for n, p in (("west", west), ("south", south))})
    # 工地：两名村民分别停在 (28, 44) 两侧，再同时下达建造命令。
    game.step({west: [Order(pick(west, "villager"), "move", point=(24, 44))],
               south: [Order(pick(south, "villager"), "move", point=(32, 44))]})
    while game.turn.tick < 40:
        game.step({p: [] for p in people})
    game.step({p: [Order(pick(p, "villager"), "build", point=(28, 44), item="house")] for p in people})
    print("site  ", {n: game.frame(p).receipts[0].accepted for n, p in (("west", west), ("south", south))})
```

当前输出：

```text
market {'west': True, 'south': False}
site   {'west': True, 'south': False}
market {'west': False, 'south': True}
site   {'west': False, 'south': True}
```

### 预期

前两行与后两行应相同，即结果不随席位编号改变。具体规则由主控选择，例如同 tick 冲突全部拒绝、按与编号无关的几何条件裁决，或用对局种子抽签并写入回放。市场也可以让同一 tick 的订单共用起始报价，再统一更新价格。

修改时注意：`Session.step` 按席位升序逐条核对 `World.issue` 的回执。若只改变执行次序而不恢复回执次序，会报 `inconsistent engine receipt`。改动裁决还会使既有回放的校验值变化。

### 对应测试

`sim.tests.test_host_team_flow.ContentionTests` 中有两个 `expectedFailure` 用例，分别覆盖工地和市场。修复后它们会变成意外成功，使测试运行失败，届时去掉标记即可。同类的两个普通用例检查当前结算的完整性：只有一个赢家，败方不扣费，回执不泄露对手。它们不要求赢家是哪一席。若选择“全部拒绝”或“共用报价”，需要同步修改这两个用例中“只有一个赢家”的断言，以及 `decided` 辅助函数。

## 未覆盖

同类争用还可能出现在最后一份资源的采集、单位出生格和圣物拾取。本次没有逐一验证，不能视为正常，也不能视为缺陷。
