# AOE2 Sim

独立的无界面策略研究环境。复制整个 `sim/` 到空目录，在其上一级运行 Python 3.11 即可。核心只用标准库，不导入训练工程，不启动游戏和网络服务。

这是带有明确近似的实验模型。内置 `reference.json` 用于可复现的开发对照，包含简化的费用、前置、伤害、驻军和建造参数。未做决定版实机校准。报告同时给出规则标签与参数摘要。不要把模拟局数解释成真实比赛或官方 AI 的胜率。

## 共享内核

```python
from sim import World, Order, Slot
from sim.map import Grid

w = World(Grid.plain(32, 24), [Slot(2), Slot(5)], seed=17, limit_s=60)
rider = w.spawn(2, "knight", (5, 12))
target = w.spawn(5, "villager", (8, 12))
print(w.observe(2).visible)
at_contact = w.snapshot()
w.advance({2: [Order(rider, "attack", target)]}, until=20)
withdraw = at_contact.fork()
withdraw.advance({2: [Order(rider, "move", point=(2, 12))]}, until=20)
print(w.result(), withdraw.result())
```

- `sim.scenario.reset` 读取 `sim.scenario.v1` 字典或 JSON。`World` 也可程序构造。`Slot(id, team)` 的正整数编号无需连续，无队伍时各自独立。同队免伤，视野各自独立。`Grid` 用 `.` 表示陆地，`~` 表示水面，`#` 表示不可通过。坐标为格，时长为秒。
- `observe(slot)` 返回只读视图，包括己方订单、可见对象、最后目击及已知资源。策略不得直接读取世界状态和总日志。看过的位置重新进入视野且为空时清除旧记录。地图地形是场景给定的公共信息。
- `issue({slot: [Order(...)]})` 在同一轮视野上检查意图。同一单位冲突的两条命令都拒绝，返回 `(席位, 单位, 原因)`，空原因为已接单。同一方资源不足时按列表顺序分配。`step` 推进一拍，`advance(..., until=...)` 走到绝对游戏时刻或终局。`hz` 为每秒步数，默认 4。输入时刻要落在步边界。
- `snapshot()` 保存可独立运行的内存副本，`fork()` 从指定快照或当前局面分支。队列、弹丸、目标、玩家记忆和随机流随局面复制。`events` 为裁判事件，`checksum()` 对状态、规则与随机流取摘要。未实现原生录像、任意 PER 解释或逐帧兼容。
- `sandbox` 在时间窗内保留局面。`last_standing` 按存活对象判断剩余阵营。`conquest` 按可存活的机动单位或已建成生产建筑判断。最后一轮伤害同时结算。超时单列，禁止把分数领先记成获胜。

## 内核验收

```powershell
py -3.11 -m unittest discover -s sim/tests -v
```

| 编号 | 可复核的对照 | 证据 |
|---|---|---|
| SIM-02 | 隐藏增兵与无增兵的首个视图一致，重新看见空地会清记忆。弹丸在空中时分支，重复执行事件与终态一致，换令不污染原分支。颠倒输入次序仍同拍互杀 | [世界测试](tests/test_world.py) |
| SIM-03 | 陆海边界、绕墙、交付前不可花费、滞留货物、停工复工、损失、生产占用、取消、科研与船运。检查库存、人口、队列及携带量守恒 | [时钟与守恒测试](tests/test_economy.py) |

接单到动作跨越离散步长。移动采用格上 A* 和连续位置的软避碰，碰撞体可能短时重叠。弹丸按瞄准点和飞行时间近似，未模拟完整弹道。驻军射击按固定额外弹数近似。采集按定点工作量推进，资源交付后才能使用。研究的属性变化与升级只影响己方。不存在隐含的敌人命令、强制行动结果或训练时作弊收入。
