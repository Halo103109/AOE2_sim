# CORE-03 · 可采伐森林、浅滩、地形与随机地图

[网格导航](map.py) · [地形生成](landscape.py) · [测试](tests/test_landscape.py) · [模拟器](README.md)

面向任意人数与换边的离线地形扩展模块，仅使用 Python 3.11+ 标准库与 `sim/` 现有代码，不依赖游戏资产、外部服务或训练代码。模块在保留原有 `open`、`coast`、`islands` 基础几何和无配置兼容性的前提下，提供不可变高程、陆海双通浅滩、可更新的动态森林障碍、不规则高地与矿藏分布。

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
  - `grid`：`Grid(rows, heights=...)`，生成器**不会**提前调用 `grid.set_forest(...)`（`grid.forest == frozenset()` 且 `grid.revision == 0`），以便世界先按 `World.resource` 注册森林资源后再同步动态障碍层。
  - `homes`：与 `sim.match._layout` 一致的 `{seat_id: (x, y)}` 字典。
  - `nodes`：按稳定顺序排列的五元组序列 `(kind, (x, y), amount, medium, blocks)`：
    - `blocks=True` 表示可采伐森林资源（`kind="wood"`, `medium="land"`），由世界注册为动态资源并维护 `set_forest`；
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
from sim import Rules
from sim.match import Match, openings, setup
from sim.run import run

cfg = Match(teams=(1, 1, 2), terrain="open", limit_s=60)
book = openings("sim/combined.json")
world, controllers = setup(cfg, seed=42, book=book, rules=Rules.load("sim/standard.json"))
assert world.grid.forest
print(len(world.grid.forest), len(world.routes[1].forest))
world.observe(1)
print(len(world.routes[1].forest))
result = run(world, controllers, interval=cfg.interval)
print(result["status"], result["events"].get("tree_cleared", 0))
```

在手写场景中，可为木材资源点添加 `"blocks": true`。该点必须在空置陆地上。以 `Grid.set_forest` 在构造世界之前放置的树是固定障碍，无采集点；要模拟采伐，应使用 `World.resource("wood", pos, amount, blocks=True)`。只向控制器传递 `world.observe(seat)`，裁判看到的完整地图和事件不要交给控制器。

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

## 通行、视野与限制

- `match.setup` 先放置各席基地和开局资源，再登记生成器返回的资源点。[通行模块](passage.py)维护可采伐林地，每次资源耗尽都产生 `tree_cleared` 事件。已知阻挡、迷雾中的旧记录和真实障碍分别保存。有城门通行权的席位按当前地形版本取物理通行图。发令后同拍放置地基或农田时会重建这一层，保留发令时的可见权限和战争迷雾，避免复用旧的原生通行缓存。
- 任一席位只对已发现的森林规划绕行。进入未知林地时仍受真实地形约束。盟友是否能穿过可控城门取决于授权和当时关系，旧观察不会赋予物理通行权。短途直线与长途寻路均核对实际通行条件，见[逐席检验](tests/test_passage.py)。
- `Grid.place`、`economy._foundation` 和开局控制器都通过 `Grid.buildable` 拒绝在浅滩建造。浅滩允许陆军和舰船通过。内陆河道仅用于 `open`，有岛屿和海岸的地图保留海岸线。
- [补营测试](tests/test_field_camps.py)覆盖多棵小树合计达到阈值的情况。控制器按本席已知、未枯竭、未被现有营地覆盖且安全的陆上资源选址。实际建筑仍需通过造价、前置与占地检查。
- 地势可以影响启用了高低差规则的伤害计算。[查看器](viewer.md)按裁判或指定席位显示地形和已知森林。生成器约束了基础地形连通性，建筑、碰撞或后续敌军仍可能阻断移动。
