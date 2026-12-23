# 赶路期间改动托管，到场拒单后预留丢失

`sim/tests/test_host_deferred_receipts.py` 验收延迟施工时发现，基线 `99f0dce`。单独的延迟施工拒单已经正确。问题只在工人赶路期间又动用或修改同一种资源的托管时出现。世界账本没有错，未修改运行时代码。

## 复现

在仓库根目录把下面内容送入 `python -B -E -S -`。脚本预留 225 木材，请求 175 木材的靶场。工地一角有本席看不见的敌军，世界以 `occupied` 拒单。每组只改变工人的起点：`near` 当场下单，`far` 先走到场再下单。第 12 tick 起有一条不带托管的长矛兵请求，用来检查预留是否仍受保护。

```python
import sys
sys.path.insert(0, ".")
from sim import Grid, Slot, World
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.tests.test_host_vm import script

START = """
(defrule (true) => (set-goal 51 with-escrow) (set-goal 43 14) (set-goal 44 18)
  (set-strategic-number sn-placement-zone-size 0) (up-set-target-point 43)
  (up-modify-escrow wood c:= 225) (up-modify-escrow food c:= 35)
  (up-build place-point 51 c: archery-range)
  {middle} (disable-self))
(defrule (true) => (up-get-fact escrow-amount wood 60) (up-get-fact wood-amount 0 61))
(defrule (game-time >= 6) (can-train spearman) => (train spearman) (disable-self))
"""

def run(middle, worker):
    grid = Grid.plain(44, 32)
    w = World(grid, [Slot(1, age=2, stock=(200, 225, 0, 0), cap=40), Slot(2, age=2, cap=40)], hz=2)
    for owner, kind, pos in ((1, "town_center", (8, 10)), (2, "town_center", (36, 24)),
                             (1, "barracks", (3.5, 14.5)), (1, "barracks", (3.5, 6.5)),
                             (1, "villager", worker), (2, "spearman", (15.4, 19.4))):
        w.spawn(owner, kind, pos)
    seat = Seat(1, grid.rows, {1: (8, 10), 2: (36, 24)}, cap=40)
    ai = HostController(script(START.format(middle=middle)), seat, rules=w.rules, allow_approximate=True)
    refused = None
    for _ in range(16):
        orders = ai(w.observe(1))
        rows = w.issue({1: orders})
        ai.acknowledge(w.tick, rows)
        for order, row in zip(orders, rows):
            if refused is not None or row[2]:
                print("  tick", w.tick, order.verb, order.item, repr(row[2]))
            if row[2]:
                refused = w.tick
                print("  after receipt: wood", w.players[1].stock[1], "escrow", ai.state.memory["escrow"][1])
        w.step()
    print("  end: wood", w.players[1].stock[1], "escrow", ai.goals[60])

for name, middle in (("nothing else", ""), ("escrow-funded spearman", "(up-train 51 c: spearman)"),
                     ("lower the reserve by 25", "(up-modify-escrow wood c:- 25)")):
    for place, worker in (("near", (10.5, 16.5)), ("far", (5.5, 18.5))):
        print(name, "/", place)
        run(middle, worker)
```

## 基线结果

| 赶路期间的操作 | 起点 | 拒单后木材 | 拒单后托管 | 第 12 tick 的长矛兵 | 结束时木材 |
| --- | --- | ---: | ---: | --- | ---: |
| 无 | 近 | 225 | 225 | 未下单 | 225 |
| 无 | 远 | 225 | 225 | 未下单 | 225 |
| 用托管训练一名长矛兵，25 木 | 近 | 200 | 200 | 未下单 | 200 |
| 同上 | 远 | 200 | **25** | **接单** | **175** |
| 把预留调低 25 | 近 | 225 | 200 | 接单，花的是调低后可用的 25 | 200 |
| 同上 | 远 | 225 | **50** | 接单 | 200 |

- 预期：靶场没有成交，远近两种起点的托管应当相同，分别为 200 和 200。
- 实际：远处起点只剩 25 和 50，各少 175 和 150。这部分木材变成可用，第一种情况下被长矛兵花掉。
- 影响：工人赶路时仍在动用同种托管资源的脚本会受影响，被拒后不再保护建筑资金。赶路期间没有其他托管操作，或工地最终接单时，结果正确。

## 原因

`sim/per/host_placement.py` 的 `hold_site` 在每次扫描把工地价格从 `bank.budget` 扣除，另记入 `held_cost`。托管上限却直接取这个扣过的余额：

- `sim/per/host_economy.py` 的 `book_purchase` 对带托管的付款取 `min(budget, escrow)`。
- 同文件的 `escrow_op` 把 `up-modify-escrow` 的结果限制在 `budget` 以内。

托管因此在赶路时就被压低并写入长期状态。到场那次扫描的 `Journal` 以压低后的值为起点，回执结算只能恢复到这个值。占用本身不是付款，也没有记录可供回滚。

## 修复和验收

计算实际库存上限时，加回工人赶路期间临时占用的购买力。购买力仍受限制，不能让第二条购买指令花掉建造预算。只有真正发出且获准的建造命令才把余额压低。近处和远处的拒单结果均保留 200 木材的预留，脚本主动释放时保持为零。

`test_host_deferred_receipts` 覆盖额外付款、调低托管与主动释放，分别跟踪接单、拒单和工人改派。世界账本独立核查。

## 原验收建议

1. 上表远近两行的托管一致，接单对照不变。
2. 赶路中途因遮挡、改派或超时放弃时也恢复预留。这条路径同样没有付款，按代码推断受影响，没有单独复现。
3. 赶路期间的显式释放仍然有效，不能被恢复覆盖。

现有测试没有把错误现状写成断言。
