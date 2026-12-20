# 队伍编组、编队行军与协同攻守

[实现](formations.py) · [测试](tests/test_formations.py) · [模拟器](README.md)

`sim.formations` 提供只依赖本席 `View`、公开地图行 `rows` 和声明式规则 `Rules` 的编队命令生成器与有状态协同行军控制器。不读取裁判真值，不绑定具体兵种名，也不引入标准库之外的依赖。

## 快速复现

从 `sim/` 的上级目录运行离线测试：

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_formations*.py' -v
```

### 可执行示例 1：一次性编队命令（含海岸陆水混编）

```python
from sim import Grid, Rules, Slot, World
from sim.formations import orders

rules = Rules.load()
grid = Grid.plain(40, 24, water_y=12)
world = World(grid, [Slot(1, facing=1)], rules=rules, seed=7)

actors = [
    world.spawn(1, "knight", (6.5, 8.5)),
    world.spawn(1, "knight", (6.5, 10.5)),
    world.spawn(1, "archer", (4.5, 9.5)),
    world.spawn(1, "fire_ship", (6.5, 14.5)),
    world.spawn(1, "galley", (4.5, 15.5)),
]

cmds = orders(
    world.observe(1),
    rules,
    grid.rows,
    actors,
    (28.5, 11.5),
    shape="line",
    verb="assault",
    spacing=1.2,
    facing=1,
)
receipts = world.issue({1: cmds})
assert not any(reason for _, _, reason in receipts)
world.advance(until=30)
print(len(cmds), [(u.kind, round(u.x, 2), round(u.y, 2)) for u in world.units.values()])
```

### 可执行示例 2：有状态协同行军（等慢速攻城器、战损补位与增援）

```python
from sim import Grid, Rules, Slot, World
from sim.formations import Formation

rules = Rules.load()
grid = Grid.plain(48, 20)
world = World(grid, [Slot(1, facing=1)], rules=rules, seed=11)

knights = [world.spawn(1, "knight", (6.5, 8.5 + i)) for i in range(3)]
ram = world.spawn(1, "ram", (4.5, 9.5))

squad = Formation(
    rules,
    grid.rows,
    knights + [ram],
    (34.5, 9.5),
    shape="line",
    verb="assault",
    cohesion=3.0,
    wait_for_slow=True,
    facing=1,
)

for step in range(280):
    cmds = squad.update(world.observe(1))
    if cmds:
        receipts = world.issue({1: cmds})
        assert not any(reason for _, _, reason in receipts)
    world.step()
    if step == 40:
        # 模拟中途增援
        squad.add([world.spawn(1, "archer", (3.5, 9.5))])
    if squad.arrived(world.observe(1)):
        break

print("arrived:", squad.arrived(world.observe(1)), "tick:", world.tick, "members:", len(squad.members))
```

## 公开接口

### `orders(view, rules, rows, actors, destination, *, shape="line", verb="move", spacing=1.0, facing=1) -> tuple[Order, ...]`

- `view`：`World.observe(owner)` 返回的只读 `View`。
- `rules`：`Rules` 实例，按 `rules.profile(view.civ, view.techs)` 统一计算本席当前生效的文明效果、科技属性变更与科技兵种替换（射程、半径、速度、生命与介质）。
- `rows`：公开地形字符串序列（仅含 `.`、`~`、`#`）。
- `actors`：本席单位 ID 的可迭代对象。重复 ID 会去重；非本席 ID、敌我接触句柄、已阵亡单位、建筑（`speed == 0`）和驻扎/登船中的单位（`inside != 0`）会被静默忽略，确保绝不控制非本方对象且不触发拒单。
- `destination`：地图边界内的有限二维坐标 `(x, y)`。
- `shape`：支持 `SHAPES = ("line", "box", "column", "staggered", "spread", "flank")`。
  - `line`：横向展开的战斗横队，近战/短射程在前，远程在后，非战斗/支援在最末。
  - `box`：防御方阵，外圈优先由近战/前排占据，远程与支援位于受保护的内部层。
  - `column`：纵深行军纵队（最多两列并行），便于通过窄口与长距离行军。
  - `staggered`：交错横队，奇偶排横向错开半步并适度放大间距。
  - `spread`：散开阵型，放大横纵间距并采用交错排布，降低扎堆程度。
  - `flank`：左右双翼分进，中央保留间隔，各翼内仍按前后排分级。
- `verb`：`VERBS = ("move", "assault")`。
- `spacing`：目标中心间距（格，必须为有限正数）；当单位碰撞半径较大时，实际间距自动不低于 `2 * max_radius + 0.12`。
- `facing`：本席局部 `+x` 方向（仅接受 `1` 或 `-1`），用于严格左右镜像对称的坐标量化与平局打破。

### `Formation(rules, rows, actors, destination, *, ...)`

有状态协同队列对象，支持 `deepcopy((world, formation))` 跟随世界快照分支：

- `update(view, *, actors=None) -> tuple[Order, ...]`：根据最新 `View` 裁剪阵亡/非本方 ID、响应增援、新发现障碍以及科技研发/兵种替换后的属性变化，仅对需要变更的单位输出最小增量 `Order`。`__call__(view)` 直接委托给 `update(view)`，可作为 `sim.run.run` 控制器使用，并可由 `sim.armies` 按席位可选启用。
- `add(actors)` / `remove(actors)`：增援或移除成员，在下一次 `update` 时补位重排。
- `set_destination(destination, *, shape=None, verb=None, spacing=None)`：切换目标、阵型、动作或间距，重置朝向锁与等待状态。
- `arrived(view) -> bool`：判断所有当前可机动的在编成员是否均已进入各自目标格的 `rally_tolerance` 范围内。
- 只读属性：`members`、`slots`、`waiting`。
- 协同参数：`cohesion=3.0`（前锋相对最慢有效成员的允许领先距离）、`wait_for_slow=True`（是否按进度等待慢速攻城器/掉队者）、`retarget_threshold=0.6`（槽位偏移低于此阈值且原目标仍通行时不重发指令）、`reissue_interval=1.0`（小幅调整的最短重发间隔秒数）、`rally_tolerance=0.75`、`stall_s=6.0`（单兵长期停滞时解除等待的防死锁超时）。

## 算法说明

1. **视野隔离的导航图构建**：仅用公开 `rows` 与 `view.own`、`view.visible`、`view.memory` 中的非可通行建筑（跳过 `rules.supplies` 如可通行农田）填充阻塞格，与 `World.routes[owner]` 语义一致，未观察到的敌军与建筑绝不参与计算。
2. **介质分组与可达连通分量**：按 `spec.medium` 将单位严格分为 `"land"` 与 `"water"` 两组，绝不混放。在各自介质上用与 `Grid.route` 一致的四连通（无切角）搜索划分连通分量；若 `destination` 不在某分量的可通行格内（例如对岸、墙内、建筑内或跨海），锚点自动退化为该分量中距离 `destination` 最近的可达格中心。
3. **前后排分级与阵型模板**：按规则字段自动分级（第 0 档：有攻击且 `reach < 1` 且非采集/运输的近战与近战攻城器；第 1 档：按 `reach` 分段的远程单位；第 2 档：采集、运输或无攻击单位）。结合 `spacing` 与 `spec.radius` 生成局部 `(fwd, lat)` 槽位，其中横向向量定义为 `lat = (-facing * fy, facing * fx)`，确保沿 `x -> width - x` 镜像时几何与平局打破完全一致。
4. **可达落点解析与安全退化**：围绕锚点计算八连通无切角最短路距离场，优先保留开阔无绕路的连续理想点；若被地形、已知建筑或己方非编队阻挡单位占据，则在可达格中心与格内子点中按“无重叠优先、绕路惩罚、路径距离、镜像平局键”选取落点。极端狭小空间（如多兵困于 1~2 格封闭口袋）仍会退化为合法可达坐标，保证 `World.issue` 全部接单。
5. **不交叉匹配**：在同级/同层内采用对称排序后的精确匈牙利算法（同档超过 48 人时自动切换为贪心 + 2-opt）最小化总位移，避免单位在集结时相互交叉；状态重排时对原槽位施加小额粘性偏置以减少无谓换位。
6. **慢速协同与导航保活**：`Formation` 按各成员到自身槽位的实际路径剩余距离衡量进度。前锋领先超过 `cohesion` 时进入等待（`assault` 下切为 `guard` 以就地防卫，`move` 下切为 `idle`），待领先缩小到 `0.45 * cohesion` 或慢速单位到达后恢复，形成滞回带宽；已有同动词有效指令且目标偏差小于 `retarget_threshold` 时不重复下发 `Order`，从而避免每拍触发 `Unit.assign` 抹掉 `path`、`path_goal` 与 `aiming`。

## 已知限制

- **纯运动与编队原语，不做战术胜率微调**：不执行集火点杀、风筝拉扯、目标优先级切换或自动撤退，也不读写裁判状态；多席或常规局控制器可在需要时与本模块组合。
- **不自动安排跨海登船**：当陆军与目标分属不相连岛屿时，陆军会安全停靠在本岛最近可达岸格，不会自动调用运输船 `board`/`unload`。
- **窄口通行依赖底层软避碰**：单格或双格窄口中，多个单位会依次排队通过并在出口重新展开；若大量高速与慢速单位在极窄通道内迎面阻塞，仍可能发生短时侧步绕让。
- **视野变化滞后于真实物理**：遗忘前的旧建筑记忆（`view.memory`）会被视为障碍，直到本席重新观察该位置确认其已清空；反之，视野外新建的敌方建筑只有在进入视野后才会触发绕行重排。
- **等待滞回与防死锁权衡**：默认 `stall_s=6.0` 保证单个完全卡死的掉队者不会永久拖死主力；若某慢速攻城器因极端地形短暂停滞超过 `stall_s`，主力可能先行推进，之后待攻城器重新恢复进展时再同步。
