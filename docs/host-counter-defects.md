# 托管与世界拒单的对账缺陷

HOST-04 整体验证 `sim/tests/test_host_counter_flow.py` 时发现，基线 `46a1668`。两项都来自同一处：宿主在扫描内先按“会成交”改写托管和余额，世界拒单后没有依据回执或下一次 `View` 撤销。世界账本本身正确，拒单不扣费，`audit` 通过。下表记录原有行为。修复后的验收结果见下文。

## 复现

在仓库根目录把下面内容送入 `python -B -E -S -`。地基右下角站着一名本席看不见的敌军，世界以 `occupied` 拒单。去掉这名敌军就是对照组。

```python
import sys
sys.path.insert(0, ".")

from sim import Grid, Slot, World
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.tests.test_host_vm import script

def run(rules, blocked, scans=4):
    grid = Grid.plain(44, 32)
    w = World(grid, [Slot(1, age=2, stock=(100, 175, 0, 0), cap=40), Slot(2, age=2, cap=40)], hz=2)
    for owner, kind, pos in ((1, "town_center", (8, 10)), (2, "town_center", (36, 24)),
                             (1, "barracks", (4.5, 16.5)), (1, "villager", (10.5, 16.5))):
        w.spawn(owner, kind, pos)
    if blocked:
        w.spawn(2, "spearman", (15.4, 19.4))  # hidden corner of the 3x3 site
    seat = Seat(1, grid.rows, {1: (8, 10), 2: (36, 24)}, cap=40)
    ai = HostController(script(rules), seat, rules=w.rules, allow_approximate=True)
    for _ in range(scans):
        orders = ai(w.observe(1))
        receipts = w.issue({1: orders})
        ai.acknowledge(w.tick, receipts)  # 在基线版本删去本行
        print(w.tick, [(o.verb, o.item, r[2]) for o, r in zip(orders, receipts)],
              "wood", w.players[1].stock[1], "escrow", ai.goals[60], "free", ai.goals[61],
              "spent", w.players[1].totals.get("spent", (0,)*4)[1])
        w.step()
    print(sorted(ai.state.approximations))

SITE = "(defrule (true) => (set-goal 51 0) (set-goal 43 14) (set-goal 44 18))"
READ = "(defrule (true) => (up-get-fact escrow-amount wood 60) (up-get-fact wood-amount 0 61))"
A = SITE + """
(defrule (true) => (up-modify-escrow wood c:= 175) (disable-self))""" + READ + """
(defrule (true) => (set-strategic-number sn-placement-zone-size 0) (up-set-target-point 43)
  (up-build place-point 51 c: archery-range) (disable-self))
(defrule (game-time >= 1) (can-train spearman) => (train spearman) (disable-self))"""
B = SITE + """
(defrule (true) => (set-escrow-percentage wood 100) (disable-self))""" + READ + """
(defrule (true) => (up-build-line 43 43 c: archery-range) (disable-self))"""
for name, rules in (("A", A), ("B", B)):
    for blocked in (False, True):
        print(name, "blocked" if blocked else "open")
        run(rules, blocked)
```

每行读数取自该次扫描中请求之前，所以变化出现在下一行。

## 缺陷 A：拒单后托管丢失

| 对照 | tick 0 | tick 1 | tick 2 |
| --- | --- | --- | --- |
| 可建 | 接单，扣 175 | 托管 0，可用 0 | 无命令 |
| 拒单 | `occupied`，实扣 0 | 托管 0，可用 175 | 长矛兵花掉 25，木材剩 150 |

- 预期：没有成交，木材仍为 175，托管也应仍为 175，长矛兵请求应因可用木材为 0 而不成立。
- 实际：`with-escrow` 请求在 `sim/per/host_economy.py:265` 把托管压到预扣后的余额 0。拒单后库存仍在，托管不恢复。
- 影响：只预留一次的脚本会失去预留，木材被其他兵种花掉，转兵所需建筑可能一直开不了工。每次扫描都重设托管的脚本会自行恢复，不易察觉。

`sim/per/host_placement.py:224` 的远处工人到场分支有相同写法，按代码推断同样受影响，没有单独复现。

## 缺陷 B：拒单金额被当成收入

此例设置 `set-escrow-percentage wood 100`，用不带托管的 `up-build-line` 下单，全程没有任何收入。

| 对照 | tick 0 | tick 1 |
| --- | --- | --- |
| 可建 | 接单，扣 175 | 托管 0，可用 0 |
| 拒单 | `occupied`，实扣 0 | 托管 175，可用 0 |

- 预期：没有交付，托管应保持 0，可用木材应保持 175。
- 实际：`sim/per/host_services.py` 的 `finish` 把预扣后的余额存入 `remaining`。`sim/per/host_economy.py:49-56` 在下一次扫描用当前库存减去它，得到 175 的假收入，再按比例转入托管。
- 影响：诊断模式下可用木材被错误锁死，后续不带托管的耗木请求会失败。严格模式会因 `escrow:net-receipts` 停止扫描，尽管此时没有收入。

## 修复后复测

宿主按本席回执结算，`sim/tests/test_host_accounting.py` 复测上述四个分支。地基可建时只扣一次 175 木材。拒单时 A 仍有 175 托管，后续长矛兵没有偷用这笔钱。B 仍有 175 可用，严格模式没有虚假的净收入近似。以 50% 比例重做 B，另一名工人在两次扫描间真实交付 10 木材，下一次只预留 5，可用 180。每步通过世界账本审计。

## 验收范围

1. 上述两组拒单结果与预期一致，可建对照不变。
2. 同时发生拒单和真实交付时，只有交付量按比例进入托管。
3. 训练、研究、远处施工到场后的拒单使用同一套对账。

整体场景的直接调用者也逐次传回本席回执。

## 保留的近似

以下两点没有依据判定对错，不列为缺陷。

- 取消退款在开启比例托管时也按收入计提。已有 `escrow:net-receipts` 近似标记。
- 库存 300、托管 175 时，用 `with-escrow` 支付 175 后剩余 125 全部仍算托管，即优先花未托管的部分。
