# 采集停滞：选点不看可达性，闲置者堵住同伴

`sim/tests/test_host_supply_flow.py` 审计“一处资源采完后能否转移并继续入库”时发现，基线 `61c98d5`。有两处可稳定复现的停滞，均未修复，也未改运行时代码。世界账本没有错。这里只比较本仓库内宿主与世界的结果，不推断真实游戏，也没有用原先那次长窗口对局核对它属于哪一种。

## 复现

在仓库根目录把下面内容送入 `python -B -E -S -`。1 号席只由脚本、采集管理和间隔管理下单。`clear` 是对照：第 401 tick 由裁判只把已闲置的村民移走，停住的村民不收到任何命令。

```python
import sys
sys.path.insert(0, ".")
from sim import Grid, Order, Slot, World
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.tests.test_host_vm import script

WOOD = "(defrule (true) => (set-strategic-number sn-wood-gatherer-percentage 100))"
HOME, AWAY = (8, 10), (50, 20)

def run(name, crew, nodes, *, cliff=False, wall=False, clear=False, seconds=600):
    rows = ["".join("#" if cliff and x == 14 and y != 10 else "." for x in range(60)) for y in range(30)]
    w = World(Grid(rows), [Slot(1, cap=40), Slot(2, cap=40)], hz=2, limit_s=1000)
    w.spawn(1, "town_center", HOME)
    w.spawn(2, "town_center", AWAY)
    for pos in crew:
        w.spawn(1, "villager", pos)
    if wall:
        w.spawn(2, "wall", (14.5, 10.5))
    for pos, amount in nodes:
        w.resource("wood", pos, amount)
    ai = HostController(script(WOOD), Seat(1, rows, {1: HOME, 2: AWAY}, cap=40),
                        rules=w.rules, auto_gather=True)
    last = refused = 0
    while w.tick < seconds * w.hz:
        view, scan = w.observe(1), w.tick % 4 == 0
        orders = ai(view) if scan else ai.allocate_idle(view)
        if clear and w.tick == 401:  # between scans
            idle = [u for u in view.own if u.kind == "villager" and u.order.verb == "idle"]
            orders += tuple(Order(u.id, "move", point=(4.5 + i % 4, 20.5 + i // 4)) for i, u in enumerate(idle))
        elif orders:
            last = w.tick
        receipts = w.issue({1: orders})
        refused += sum(bool(r[2]) for r in receipts)
        if scan:
            ai.acknowledge(w.tick, receipts)
        w.step()
    view, total = w.observe(1), w.players[1].totals
    busy = [u for u in view.own if u.kind == "villager" and u.order.verb == "gather"]
    print(f"{name}: known {[r[3] for r in view.resources]} collected {total['collected'][1]}",
          f"delivered {total['delivered'][1]} | tick {w.tick} last order {last} refused {refused}",
          f"blocked events {sum(e['event'] == 'blocked' for e in w.events)} | gather orders",
          [(tuple(round(c, 2) for c in u.pos), u.cargo) for u in busy])

four = [(11.5, 8.5), (12.5, 8.5), (13.5, 8.5), (11.5, 9.5)]
near, spent, spare = ((16.5, 10.5), 300), ((12.5, 6.5), 40), ((6.5, 18.0), 300)
run("A1 gap open", four, [spent, near, spare], cliff=True, seconds=200)
run("A2 gap walled", four, [spent, near, spare], cliff=True, wall=True)
run("A3 walled, no near site", four, [spent, spare], cliff=True, wall=True, seconds=200)

ten = [(13.2 + i % 4 * .5, 8.5 + i // 4 * .6) for i in range(10)]
pair = [((15.5, 10.5), 50), ((15.5, 11.5), 50)]
run("B1 site", ten, pair)
run("B2 site, idle moved away", ten, pair, clear=True, seconds=300)

twelve = [(18.2 + i % 2 * .6, 8.5 + i // 2 * .5) for i in range(12)]
grove = [((20.5 + i % 4, 8.5 + i // 4), 10) for i in range(12)]
run("B3 depot", twelve, grove)
run("B4 depot, idle moved away", twelve, grove, clear=True, seconds=300)
```

## 结果

频率 2 Hz。各组都没有拒单，“最后派工”之后宿主再没有发出命令。

| 组 | 条件 | 已知余量 | 采集 / 入库 | 结束 tick | 最后派工 | `blocked` 事件 |
| --- | --- | --- | --- | ---: | ---: | ---: |
| A1 | 近处站点的缺口开放 | 178、300 | 162 / 150 | 400 | 128 | 0 |
| A2 | 缺口被看得见的敌墙封住 | 300、300 | 40 / 40 | 1200 | 128 | 4 |
| A3 | 有墙，但没有那处近站点 | 180 | 160 / 150 | 400 | 128 | 0 |
| B1 | 10 人采两处各 50 木 | 10、10 | 80 / 80 | 1200 | 140 | 0 |
| B2 | 同 B1，移走闲置者 | 0、0 | 100 / 100 | 600 | 140 | 0 |
| B3 | 12 人各采 10 木后回城 | 0 | 120 / 100 | 1200 | 0 | 0 |
| B4 | 同 B3，移走闲置者 | 0 | 120 / 120 | 600 | 0 | 0 |

## 缺陷一：选点不看可达性，也不会改派

- 预期：本席已经知道近处站点走不到时，应改用可达的同类站点（A3 证明那条路通）。
- 实际：A2 的 4 人全部被派去墙后，各触发一次 `blocked` 后原地停留，直到对局结束。可达站点的 300 木无人采。
- 原因：`sim/settlement.py:706` 只按直线距离挑站点，不查已知路线。之后每次扫描，`sim/settlement.py:693` 又因为该站点有余量、有名额而保留原任务。命令仍是 `gather`，所以 `HostController.allocate_idle` 不当他闲置，`acknowledge` 也只看到接单成功。世界在 `sim/combat.py` 的 `travel` 里等已知路线变化，自己不会换目标。
- 影响：每处不可达站点最多吸走一处站点的名额，默认 8 人。12 人的同类布局里 8 人停住，只有 4 人去可达站点。木、金权重各半时，去墙后采木的 3 人停住，采金的 3 人正常。缺口换成永久悬崖时结果相同，因此与墙的归属无关。
- 墙打开并被看见后，这些人会自行恢复。这一点由测试覆盖，不属于缺陷。

## 缺陷二：闲置者的软接触把同伴顶在工作距离之外

- 预期：余量或货物还在时，最后几名村民应能走完最后一步。
- 实际：B1 两人停在离各自资源 1.03 和 1.06 格处，采集要求不超过 1 格，两处各剩 10 木。B3 两人满载停在城镇中心外约 1.38 格处，入库要求不超过 0.85 格，20 木一直没有入库。
- 原因：站点余量减少时，`Decisions.assign_sites` 按 `ceil(余量 / 载量)` 收缩名额，向多余者就地发 `idle`。最后一次入库后，世界也让村民在仓库边就地闲置。闲置者不会让位。`sim/combat.py` 的 `_steering` 用邻近单位的互斥力修正每一步，前进量与互斥力抵消时，村民停在平衡点附近。侧移只在净位移小于 `1e-6` 时触发，救不出这种微小抖动。
- 因果对照：B2、B4 只移走闲置者，停住的人随即完成采集和入库。
- 没有信号：没有 `blocked` 事件，`Unit.blocked` 每步被清零，命令一直是 `gather`。间隔管理同样看不到他。
- 范围：B1、B3 的布局在 2、4、10 Hz 和两种 `facing` 下都重现。人数改为 16 时 B3 每次都重现，B1 在 4 Hz 没有重现，说明 B1 对站位敏感。
- 影响：资源快采完、闲置人数增加时出现。B3 加一处已知的 300 木后，闲置者离开仓库，前 120 木不再滞留，所以有活可派时会自行缓解。

## 不是缺陷的闲置

下面各项由测试验证，末帧看起来也像停滞。

| 情形 | 现有行为 |
| --- | --- |
| 同类站点可达且已知 | 扫描或间隔管理在首次看到闲置时立即转派，继续入库 |
| 其余资源从未见过 | 全员闲置，不猜位置。真实侦察看见后，下一次派工就用上。采集管理本身不探路 |
| 站点刚离开视野 | 按记忆派工，到场后继续 |
| 记忆中的站点已被敌方采空 | 白走一趟，看见为空后立即转派 |
| 墙在视野外被拆 | 记忆仍有墙，继续等待。侦察看见缺口后不需要新命令就恢复 |
| 近处仓库被攻城槌拆毁 | 货物保留，改送更远的仓库 |
| 没有任何仓库 | 满载等待，没有事件。采集管理不重建，脚本建好后继续入库 |
| 全部采完 | 全部入库后闲置，不再发单 |
| 只剩权重为 0 的资源 | 按脚本配置闲置 |
| 人数超过站点名额 | 陆地默认每处 8 人，多余者闲置，即使站点仍有余量 |

## 定位建议

不要只看末帧，按村民连续记录命令、位置、货物和 `blocked`：

- `idle`：对照本席 `View.resources` 的余量、资源权重和站点名额，多半属于上表。
- `gather`，位置不变，有过 `blocked` 事件：缺陷一，或唯一的站点确实走不到。
- `gather`，位置几乎不变，没有 `blocked`，旁边有闲置者：缺陷二。满载且没有任何仓库时也没有事件，应先排除。

## 未验证

水上采集、牲畜、农田、原生加速后端（本机没有编译）和真实脚本都没有检查。没有试做修复。
