# 路径查询忽略已知建筑

HOST-05 整体验证 `sim/tests/test_host_route_flow.py` 时发现，基线 `99f0dce`，现已修复。“结果”“原因”“影响”三节记录原有行为，修复后的规则、复测和局限见下文。发单、回执、移动和伤害的端到端行为符合预期，缺陷只在 PER 的路径距离查询。这里只比较本仓库内宿主与世界的结果，不推断真实游戏。

## 复现

在仓库根目录把下面内容送入 `python -B -E -S -`。河流只有一处渡口，侦察骑兵从开局就看得见它。四个分支只改变这处渡口。

```python
import sys
sys.path.insert(0, ".")

from sim import Grid, Slot, World
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.tests.test_host_vm import script

SRC = """
(defrule (true) =>
  (up-full-reset-search) (up-find-local c: militia c: 1) (up-set-target-object 1 c: 0)
  (set-goal 60 23) (set-goal 61 11)
  (up-get-path-distance 60 1 70)
  (up-target-point 60 action-move -1 -1) (disable-self))"""

def run(name, ford=".", wall=0):
    rows = ["."*20 + (ford if y == 26 else "~") + "."*19 for y in range(30)]
    starts = {1: (5, 6), 2: (35, 6)}
    w = World(Grid(rows), [Slot(1), Slot(2)], hz=4)
    for owner, pos in starts.items():
        w.spawn(owner, "town_center", pos)
    soldier = w.spawn(1, "militia", (15.5, 11.5))
    w.spawn(1, "scout", (14.5, 26.5))
    if wall:
        w.spawn(wall, "wall", (20.5, 26.5))
    ai = HostController(script(SRC), Seat(1, rows, starts), rules=w.rules, allow_approximate=True)
    view = w.observe(1)
    known = any(u.kind == "wall" for u in (*view.own, *view.visible))
    receipts = w.issue({1: ai(view)})
    ai.acknowledge(w.tick, receipts)
    for _ in range(40):
        w.step()
    print(name, "wall known", known, "distance", ai.goals[70], "receipt", repr(receipts[0][2]),
          "moved", w.units[soldier].pos != (15.5, 11.5),
          "blocked", any(e["event"] == "blocked" for e in w.events))

run("open")
run("water", ford="~")
run("enemy wall", wall=2)
run("own wall", wall=1)
```

## 结果（修复前）

| 渡口 | 本席已知有墙 | 查询距离 | 移动回执 | 世界结果 |
| --- | --- | --- | --- | --- |
| 开放 | 无墙 | 35 | 接单 | 绕行 |
| 公开地形为水 | 无墙 | 65535 | 接单 | `blocked`，原地不动 |
| 敌方石墙 | 是 | 35 | 接单 | `blocked`，原地不动 |
| 己方石墙 | 是 | 35 | 接单 | `blocked`，原地不动 |

- 预期：本席已经看见的墙应与水面一样参与查询，后两行应返回 65535。未看见的墙仍应返回 35，不能借查询泄漏。
- 实际：查询把已知被墙封死的点报告为可达。查询选项 0 有同样问题。

## 原因

`sim/per/host_points.py` 的 `path` 使用 `self.bank.gov.grid`。`sim/per/budget.py` 每次扫描都用公开地形重建这张网格，没有放入 `View` 中的建筑。世界移动使用本席的 `World.routes`，其中包含己方建筑以及已看见、仍记得的建筑。

## 影响

- 用 `up-get-path-distance` 或 `up-path-distance` 判断围墙是否封闭、目标能否步行到达的脚本会走错分支。命令仍被接单，部队停在原地，不会改用攻城或运输方案。
- 该查询带有 `point:public-path` 近似标记，严格模式会停止扫描。因此只影响诊断模式，但标记没有说明已知建筑被忽略。
- 不影响移动本身，也没有泄漏未侦察信息。

## 修复

`sim/per/host_path.py` 只用本席 `View` 重建一层已知障碍，规则对照世界移动所用的 `World.routes`：

- 己方、可见和记忆中的建筑按实际矩形足迹阻挡，地基也算。农田不阻挡。机动单位不是墙。
- 己方已完工、未上锁的门可通行，信息来自 `View.relations.gates`。未启用门规则时，门与墙相同。
- 选项 1 要求落点本身开放。选项 0 允许停在落点 2 格以内。落点在已知建筑内时，走到该建筑旁即可。
- 所选对象是建筑或驻军时，从建筑中心起算，它自己的足迹不算障碍。
- 每次扫描最多重建一次，由首个查询触发，同次扫描的 action 与 fact 共用。没有查询就不重建。选址网格不受影响。
- 严格模式仍以 `point:public-path` 停止扫描。

## 复测

重跑上面的复现，`enemy wall` 和 `own wall` 的距离变为 65535，`open` 仍为 35，`water` 仍为 65535。`PathQueryTests` 另外验证：

1. 墙未被看见时，查询结果与没有墙的分支相同。
2. 墙在视野外拆除后仍返回 65535，重新侦察后恢复为可达。
3. 错位矩形、门、农田和地基的已知障碍与本席移动层逐格一致。

## 保留的局限

- 盟友授权本席通行的门，`View` 没有公开这项许可。世界允许通过，查询仍返回 65535。
- 挡路的树木在 `View` 的资源行中没有标记。世界判定不通，查询仍可能返回可达。需要先扩展公开观察，不能从裁判状态读取。
- 选项 0 沿用按直线计算的 2 格半径。落点紧贴一格厚的障碍时，站在障碍另一侧也算邻近。判断是否被封死应使用选项 1。
- 同一次扫描中刚请求、尚未落成的地基不计入，下一次 `View` 出现后才阻挡。
- 每次查询仍单独寻路。200 栋房屋、200×200 地图、纯 Python 下，重建约 8 毫秒，一次跨图寻路约 86 毫秒，仅供量级参考。
