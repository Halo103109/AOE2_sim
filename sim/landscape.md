# CORE-03 · 可采伐森林、浅滩、地形与随机地图

[网格导航](map.py) · [地形生成](landscape.py) · [测试](tests/test_landscape.py) · [模拟器](README.md)

面向任意人数与换边的离线地形扩展模块，仅使用 Python 3.10+ 标准库与 `sim/` 现有代码，不依赖游戏资产、外部服务或训练代码。模块在保留原有 `open`、`coast`、`islands` 基础几何和无配置兼容性的前提下，提供不可变高程、陆海双通浅滩、可更新的动态森林障碍、不规则高地与矿藏分布。

## 网格接口扩展（`sim/map.py`）

- **`Grid(rows, heights=None)`**：完全兼容旧调用 `Grid(rows)`。图块符号保留 `.`（陆地）、`~`（水域）、`#`（不可通行障碍），新增 `=`（浅滩）。
- **不可变高程**：`grid.heights` 为只读二维元组 `tuple[tuple[int, ...], ...]`，缺省全为 `0`。`grid.elevation(point)` 接收地图内连续坐标 `(x, y)`，返回对应整数格高度；越界或非法坐标抛出 `ValueError`。
- **浅滩 `=`**：`open`、`allows`、`straight`、`route`、`around` 对 `land` 与 `water` 两种介质均视为可通行；`buildable(x, y, medium)` 与 `place(point, spec, uid)` 严格要求陆地建筑落在 `.`、水域建筑落在 `~`，因此浅滩禁止建造任何建筑。
- **动态森林 `Grid.set_forest(cells)`**：接收 `(x, y)` 整数格集合（须在图内且为 `.` 陆地格），整体替换当前森林集合 `grid.forest`。仅在集合实际变化时递增 `grid.revision`，不会读取或破坏原有的 `grid.solid` 与 `grid.walkable`（例如已建建筑和可穿行农田）。森林格会阻断通行、寻路与占地，移除对应格后立即恢复可通行与可建造。

## 地图生成入口（`sim/landscape.py`）

```python
from sim.landscape import layout
grid, homes, nodes = layout(cfg, reverse, book, seed)
```

- 内部复用 `sim.match._layout` 生成基础地形，不调用 `setup()`。
- **无配置回退**：当 `book` 为 `None`、不含 `"landscape"`、`book["landscape"]` 为空字典 `{}` 或 `enabled=False` 时，直接返回原始 `_layout` 的地图、出生点和空元组 `()`，高程全 `0`，不新增任何实体。
- **返回值**：
  - `grid`：`Grid(rows, heights=...)`，生成器**不会**提前调用 `grid.set_forest(...)`（`grid.forest == frozenset()` 且 `grid.revision == 0`），以便主控先按 `World.resource` 注册森林资源后再同步动态障碍层。
  - `homes`：与 `sim.match._layout` 一致的 `{seat_id: (x, y)}` 字典。
  - `nodes`：按稳定顺序排列的五元组序列 `(kind, (x, y), amount, medium, blocks)`：
    - `blocks=True` 表示可采伐森林资源（`kind="wood"`, `medium="land"`），由主控注册为动态资源并维护 `set_forest`；
    - `blocks=False` 表示普通非阻挡矿藏（如 `gold`、`stone`）。

## 推荐 JSON 配置

将 `"landscape"` 字段放入开局配置（`book`）即可；同一份配置可直接复用于 `open`、`coast`、`islands` 与任意席位数：

```json
{
  "landscape": {
    "enabled": true,
    "safe_radius": 6,
    "hills": {
      "count_per_seat": 2,
      "max_height": 3,
      "radius": 5,
      "cliffs": 1
    },
    "river": {
      "enabled": true,
      "width": 2,
      "fords": 3,
      "ford_width": 3,
      "meander": 3.0
    },
    "forests": {
      "groves_per_seat": 3,
      "min_size": 8,
      "max_size": 16,
      "wood_per_tree": 120
    },
    "minerals": {
      "gold_per_seat": 2,
      "stone_per_seat": 1,
      "cluster_size": 3,
      "gold_amount": 800,
      "stone_amount": 350
    }
  }
}
```

### 参数说明

| 配置项 | 类型与约束 | 缺省值 | 说明 |
|---|---|---:|---|
| `enabled` | `bool` | `true` | 为 `false` 时关闭地形生成，保留旧图且 `nodes == ()` |
| `safe_radius` | `int >= 3` | `6` | 围绕每席主基地的平坦安全开局半径（额外保护 4×4 城镇中心与外围一格通道、起始单位、起始采集点与港口岸线） |
| `hills.count` / `count_per_seat` | `int >= 0`（二选一） | 每席 `2` | 高地丘陵总数或按席位缩放数量；省略 `hills` 时不生成高地 |
| `hills.max_height` | `int >= 0` | `2` | 最大整数高程层级 |
| `hills.radius` | `int >= 2` | `5` | 单个不规则丘陵的基准半径 |
| `hills.cliffs` | `int >= 0` | `0` | 可选不可通行岩壁 `#` 脊线数量，生成时校验连通性 |
| `river.enabled` | `bool` | 节非空时 `true` | 仅在 `terrain="open"` 陆图生效，生成弯曲河道与浅滩通路 |
| `river.width` | `int` (`1..8`) | `2` | 河道基准宽度（格） |
| `river.fords` | `int >= 1` | `2` | 河道上的浅滩 `=` 渡口数量 |
| `river.ford_width` | `int >= 1` | `3` | 单个浅滩渡口沿河长度（格） |
| `river.meander` | `float >= 0` | `3.0` | 河道弯曲扰动幅度 |
| `forests.groves` / `groves_per_seat` | `int >= 0`（二选一） | 每席 `3` | 可采伐森林片区总数或按席位缩放数量 |
| `forests.min_size` / `max_size` | `int >= 1`, `max >= min` | `8` / `18` | 单片森林的树木格数范围 |
| `forests.wood_per_tree` | `int >= 1` | `100` | 单格树木（`blocks=True`）的初始木材量 |
| `minerals.gold_clusters` / `gold_per_seat` | `int >= 0`（二选一） | 每席 `1` | 额外金矿簇总数或按席位缩放数量 |
| `minerals.stone_clusters` / `stone_per_seat` | `int >= 0`（二选一） | 每席 `1` | 额外石矿簇总数或按席位缩放数量 |
| `minerals.cluster_size` | `int >= 1` | `3` | 单个矿簇的格数 |
| `minerals.gold_amount` / `stone_amount` | `int >= 1` | `800` / `350` | 单格金矿 / 石矿初始储量 |

非法类型（如布尔当整数、`NaN`、负数、未知键、同时指定总数与按席数）一律抛出 `ValueError`。

## 使用示例

```python
from math import floor
from sim import Rules, Slot, World
from sim.landscape import layout
from sim.match import Match, openings

book = dict(openings(), landscape={
    "safe_radius": 6,
    "hills": {"count_per_seat": 2, "max_height": 3, "radius": 5},
    "river": {"enabled": True, "width": 2, "fords": 3, "ford_width": 3, "meander": 3.0},
    "forests": {"groves_per_seat": 3, "min_size": 8, "max_size": 16, "wood_per_tree": 120},
    "minerals": {"gold_per_seat": 2, "stone_per_seat": 1, "cluster_size": 3},
})
cfg = Match(teams=(1, 1, 2), terrain="open")
grid, homes, nodes = layout(cfg, reverse=False, book=book, seed=42)

slots = [Slot(i, team, stock=book["stock"], cap=cfg.cap) for i, team in enumerate(cfg.teams, 1)]
world = World(grid, slots, seed=42, rules=Rules.load(), hz=cfg.hz)

# 1. 先注册全部动态资源（此时 grid.forest 为空，World.resource 允许落在陆地格上）
forest_nodes = {}
for kind, pos, amount, medium, blocks in nodes:
    nid = world.resource(kind, pos, amount, medium=medium)
    if blocks:
        forest_nodes[nid] = (floor(pos[0]), floor(pos[1]))

# 2. 再只在裁判网格上设置初始森林障碍；采伐枯竭后按存活集合更新即可开路
active_forest = set(forest_nodes.values())
world.grid.set_forest(active_forest)

# 3. 不要把 active_forest 直接拷贝到 world.routes[seat]：那会把该席从未见过的动态
#    森林写进它的导航层，泄露迷雾信息。各席导航层只能包含它已观测到的森林格，
#    这部分分席同步（首次看见、看到枯竭后移除）由主控在 World 视野刷新中实现。
```

> 上例只演示裁判层。本模块不提供分席森林同步；在主控接线前，各席 `world.routes[seat]` 保持不含动态森林，寻路可能规划穿过未见森林，由裁判层 `world.grid` 的实际阻挡在移动时纠正。

## 算法与不变量

1. **确定性与完整左右镜像**：生成器先在规范朝向（`reverse=False`）按独立随机流生成地形、高程、森林与矿藏；当 `reverse=True` 时对行字符、高程矩阵、`homes` 坐标和按稳定顺序配对的 `nodes` 坐标做严格水平镜像（`x -> width - x`），保证任意席位数、轮换角和种子下空间与资源一一对称。
2. **开局与港口保护**：显式保护每席 `safe_radius`、4×4 主基地及外围通道、双朝向起始单位格、全偏移（`-1, 0, +1`）起始资源点，以及 `coast`/`islands` 的港口 3×3 水域、岸线和岛屿登陆海滩。
3. **带浅滩的陆图河道**：在 `open` 图中从席位圆环间隙选出对侧出入口，构造弯曲中心线并做带保护区避让的 A* 寻路，扩展为单连通河道并切出 `=` 浅滩渡口；随后执行 0-1 BFS 校验，若存在被隔断的陆地锚点则自动在最短水域横断面补齐 `=` 渡口。
4. **不规则高地与森林矿藏**：高地使用旋转椭圆与多阶角向谐波叠加产生非规则阶梯轮廓，安全区与水域保持 `0`；岩壁和森林片区采用有限候选洗牌与受限尝试次数（无无限随机循环），每提交一片均通过四连通可达性验证；矿藏仅在森林生效后的可达陆地上生成。
5. **岛屿隔离与水网**：`islands` 不生成跨岛浅滩或河道，各席陆地连通分量两两严格分离，南岸线高度不变，全域水域保持单一四连通海网且每座岛均留有可建港与可登陆海滩。

## 离线测试

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_landscape*.py' -v
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_field_camps*.py' -v
python3 -E -S -B -m unittest sim.tests.test_navigation sim.tests.test_symmetry sim.tests.test_islands sim.tests.test_match sim.tests.test_world -v
```

## 主干接线说明与已知限制

- **资源注册顺序**：`World.resource` 会校验 `grid.allows(pos, medium)`，因此主控须先注册 `blocks=True` 节点，再调用 `w.grid.set_forest(...)` 与各席 `w.routes[seat].set_forest(...)`。
- **同席可见层**：本模块仅提供 `Grid.set_forest(cells)` 底层障碍更新接口。不得把裁判层的动态森林集合整体拷贝到每席 `w.routes[seat]`；各席只应得到自己观测到的森林格，森林出现与枯竭在迷雾中的分席同步（只向观测到变化的席位更新对应森林格）全部由主干 `World._refresh` 接线实现。
- **建筑指令与浅滩**：`Grid.place` 与 `sim/settlement.py`（`Decisions.site`）已通过 `Grid.buildable` 排除在 `=` 浅滩上落盘，同时保留 `=` 作为陆海双通可通行格（如船坞临岸判定、建造接近与疏散寻路仍用 `Grid.open`）。`sim/economy.py`（`_foundation`）的建造时校验由主控另接。
- **林地分块与远端补营**：`sim/settlement.py`（`Decisions.build`）在判定远端补营时，对已知、未枯竭、非农田、安全且未被现有营地覆盖的相邻同类陆地节点求和并与 `min_remaining` 比较；由此在启用 `landscape` 林地（单树 100 木低于默认 220）时能正常在远端补建伐木场，且不读取迷雾中未见资源、不计入危险区域或农田，建营后已覆盖树群不再重复触发补营。
- **高程消费与渲染**：`Grid.heights` 与 `Grid.elevation(point)` 仅提供离散非负整数高程查询；高地战斗加成已在 `sim/combat.py` 中经由 `Battlefield.adjust` 接入，查看器可视化由对应模块单独接入。
- **河道适用地形与海岸判定**：`river` 仅在 `terrain="open"` 生效；在 `coast` 与 `islands` 复用同一份推荐 JSON 时会自动跳过内陆河道。`sim/settlement.py` 的 `Governor` 支持读取主控可选传入的 `book.get("terrain_kind")`（`"open"` / `"coast"` / `"islands"`），即使未传也会区分标准南岸海线与 `open` 穿图河道，不会将第 0 行或中段河道误判为海岸而派发船坞/造船命令。
