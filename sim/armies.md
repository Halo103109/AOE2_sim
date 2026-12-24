# 多人自选编成竞技场（`sim.armies`）

[入口](armies.py) · [测试](tests/test_armies.py) · [编队会话测试](tests/test_squad_session.py) · [示例：2v1](examples/armies_2v1.json) · [示例：2v1编队](examples/armies_squad_2v1.json) · [示例：3人海陆混战](examples/armies_ffa3.json) · [示例：3方混编编队](examples/armies_squad_ffa3.json) · [示例：自定义阵地](examples/armies_fortress.json) · [模拟器说明](README.md)

`sim.armies` 是与双边 [arena.py](arena.py) 并行的独立入口，面向任意席位数、自由组队或混战、异构兵力、海陆混编、受损军队与自定义阵地，直接复用 `World`、`Grid`、`Order`、`Rules`、`run`，不另造战斗内核。

## 快速运行

只复制 `sim/` 到独立目录即可用 Python 3.10+ 标准库运行，无需游戏或训练依赖。

```bash
# 运行离线单测
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_armies*.py' -v

# 2v1 组队战并输出完整事件追踪
python3 -E -S -B -m sim.armies sim/examples/armies_2v1.json --seed 7 --trace

# 左右镜像换边运行
python3 -E -S -B -m sim.armies sim/examples/armies_2v1.json --seed 7 --reverse

# 3 人海陆混战，指定单次轮换或全轮换+镜像扫描
python3 -E -S -B -m sim.armies sim/examples/armies_ffa3.json --seed 11 --rotation 1
python3 -E -S -B -m sim.armies sim/examples/armies_ffa3.json --seed 11 --rotations --pairs 1

# 自定义地形、阵地箭塔与固定位置受损军队
python3 -E -S -B -m sim.armies sim/examples/armies_fortress.json --seed 5 --output build/fortress.json
```

常用 CLI 参数：

| 参数 | 说明 |
|---|---|
| `config` | `sim.armies.v1` JSON 配置文件路径 |
| `--seed INT` | 随机种子（默认 `0`） |
| `--rotation INT` | 循环轮换席位出生点偏移（覆盖配置中的 `rotation`） |
| `--reverse` | 左右镜像地图、出生点、单位坐标与朝向 |
| `--pairs INT` | 连续跑 N 个种子，每个种子执行正反两次镜像对照 |
| `--rotations` | 扫描全部 `0..N-1` 席位轮换（可与 `--pairs` 组合） |
| `--rules PATH` | 替换内置 `reference.json` 的自定义 `sim.rules.v1` 规则文件 |
| `--trace` | 单局输出完整裁判事件日志（含命令接单/拒单、射击、命中、伤害、阵亡） |
| `--output PATH` | 将 JSON 报告写入新文件（拒绝覆盖已有文件） |

## 配置格式（`sim.armies.v1`）

配置为可存档的 JSON 对象，未知字段与非法布局都会直接报错，不静默替换兵种或坐标。

```json
{
  "schema": "sim.armies.v1",
  "map": {
    "terrain": "shore",
    "width": 54,
    "height": 32,
    "water_y": 16
  },
  "limit_s": 180,
  "hz": 4,
  "interval": 1,
  "jitter": 0.1,
  "rotation": 0,
  "victory": "last_standing",
  "seats": [
    {
      "id": 3,
      "team": 1,
      "age": 3,
      "techs": ["forging"],
      "tactic": "charge",
      "roster": "knight:3,galley:2"
    },
    {
      "id": 7,
      "team": 1,
      "age": 3,
      "techs": ["fletching"],
      "tactic": "kite",
      "roster": {"crossbowman": 4, "fire_ship": 2}
    },
    {
      "id": 14,
      "team": 2,
      "age": 4,
      "techs": ["scale"],
      "tactic": "focus",
      "pos": {"land": [44.5, 8.0], "water": [44.5, 24.0]},
      "roster": [["knight", 5], ["galley", 3]],
      "units": [
        {"kind": "tower", "pos": [42, 10], "hp": 600, "garrison": 3},
        {"kind": "pikeman", "pos": [40.5, 10.5], "hp": 35}
      ]
    }
  ]
}
```

### 顶层字段

- `schema`：可选，若提供必须为 `"sim.armies.v1"`。
- `map`：地图配置对象，或直接给出字符串列表作为自定义格子图。
  - `terrain`：`"auto"`（默认，按全席兵种自动选陆/海/海岸）、`"open"`（开阔陆地 `.`）、`"water"`（纯海 `~`）、`"shore"`（北陆南水混合海岸）或 `"custom"`（自定义格子图）。
  - `width` / `height`：可选正整数尺寸（非 `custom`）；省略时按席位数与编成规模自动计算无重叠尺寸。
  - `water_y`：仅 `shore` 可用，满足 `1 <= water_y < height`，表示南侧水面起始行。
  - `spacing`：可选相邻出生点间距（格）。
  - `rows`：仅 `custom` 可用，矩形字符行列表（`.` 陆地、`~` 水面、`#` 障碍）。
- `limit_s`（默认 `180`）、`hz`（默认 `4`）、`interval`（默认 `1.0`，须对齐 `hz` 步边界）、`jitter`（`0` 到 `0.45` 格，默认 `0`）、`rotation`（默认 `0`）、`victory`（默认 `"last_standing"`，可选 `"conquest"`、`"sandbox"`）。
- `seats`：至少 2 席，竞技模式至少 2 个不同阵营。

### 席位字段

- `id`：唯一正整数，可非连续（如 `2, 5, 9`）。
- `team`：非负整数或 `null`。相同整数同队，同队免伤；`null` 为独立阵营（自由混战）。
- `age`：起始时代正整数（默认 `4`）。
- `techs`：起始属性科技列表（禁止放升代科技，禁止重复）。
- `tactic`：内置战术，可选 `"charge"`、`"focus"`、`"kite"`、`"guard"`（默认 `"charge"`）。
- `formation`：可选行军编队配置。省略或 `null` 时完全沿用默认非编队行为；支持直接写阵型名（`"line"`、`"box"`、`"column"`、`"staggered"`、`"spread"`、`"flank"`）或对象 `{"shape": "line", "spacing": 1.3}`（`shape` 默认 `"line"`，`spacing` 默认 `1.0`，须为有限正数）。启用后该席内置 `_ArmyController` 会按陆/海介质分别调用 `sim.formations.Formation` 协同行军，在抵达、接敌或需要追击交战时自动切回真实战术动作；不会覆盖手动或外接控制器。
- `pos`：可选起始锚点，支持 `[x, y]` 或 `{"land": [x, y], "water": [x, y]}`。
- `roster`：自动排阵的机动兵种编成，支持 `"knight:4,archer:6"`、`{"knight": 4, "archer": 6}` 或 `[["knight", 4], ["archer", 6]]`。默认自动排布保证在合法地形且互不重叠，间距与自动地图尺寸按本席起始时代、文明和科技生效后的兵种半径计算；空间不足时报错。
- `units`：显式单位/阵地列表，支持固定坐标受损军队和防御建筑：
  - `kind`：兵种或建筑名（须存在于当前规则）。
  - `pos`：固定世界坐标 `[x, y]`（随 `reverse=True` 水平镜像；包含固定世界坐标时禁止非零 `rotation`）。
  - `offset`：相对本席锚点的局部偏移 `[dx, dy]`（随 `facing` 镜像并支持 `rotation`，与 `pos` 互斥）。
  - `hp`：可选初始生命，须满足 `0 < hp <= 科技后上限`。
  - `garrison`：可选驻军数（如箭塔、城堡、城镇中心），须不超过容量。
  - `foundation`：仅建筑可用，默认 `false`。
  - `count`：仅无 `pos`/`offset` 的机动单位可大于 `1`。

## Python 接口与外接控制器

```python
from sim.armies import load, play, series, setup
from sim.model import Order
from sim.run import run

cfg = load("sim/examples/armies_2v1.json")

# 1. 直接运行并拿到完整 JSON 报告
report = play(cfg, seed=7, reverse=False, trace=False)
print(report["status"], report["winners"], report["teams"])

# 2. 换边与轮换批量对照
sweep = series(cfg, seed=7, repeats=1, rotations=True, reverse_pairs=True)
print(sweep["counts"], sweep["direction_disagreements"])

# 3. 替换任意席位为外接控制器（只接收本席 View，返回 Order 序列）
world, controllers = setup(cfg, seed=7, reverse=False, trace=False)

def hold_line(view):
    for u in view.own:
        if u.order.verb != "guard":
            yield Order(u.id, "guard")

controllers[5] = hold_line
custom_result = run(world, controllers, interval=cfg["interval"])
```

`play(cfg, controllers={5: hold_line})` 也支持直接覆盖部分席位控制器，报告中对应席位的 `tactic` 会记为 `"external"`。

## 显式注册到 `Session`（带上限预检）

`sim.armies` 提供 `session_factory(limits=None)` 供主机显式注册到 `sim.session.Session`；不修改 `sim.session` 全局模式表，未显式提供 `factories` 时不会接受 `"armies"` 模式。工厂在展开编成或分配地图前即按输入核对 `Limits` 实体与格子预算，拒绝超大计数、超大地图或文件路径输入，不执行动态代码，并使用可安全 `deepcopy` 的真实 `_ArmyController`。

```python
from sim.armies import load, session_factory
from sim.session import Limits, Session

cfg = load("sim/examples/armies_squad_2v1.json")
budget = Limits(entities=256, cells=16_384)
factories = {"armies": session_factory(budget)}

game = Session.create("armies", cfg, seed=7, factories=factories, limits=budget)
game.step()
game.control(manual=[5])          # 换手接管第 5 席
game.step({5: []})
branch = game.fork()              # 克隆分叉（含 _ArmyController 与 Formation 状态）
blob = game.dumps()               # 序列化存档（仅内嵌配置与规则，不含路径）

restored = Session.loads(blob, factories=factories, limits=budget)
restored.control()                # 交回内置控制器继续推进
while not restored.done:
    restored.step()
```

## 视野边界与报告说明

- **防全局偷看**：内置控制器不持有 `World`，不读取任何敌方编成或隐藏坐标，只使用公开地图地形、公开出生锚点/地图中心和本席 `View`（`own`、`visible`、`memory`、`allies`）。隐藏增兵不会改变未发现前的任何指令。
- **友军无误伤**：控制器和内核均过滤 `view.allies`，不会向友军下达 `attack`，伤害事件无友军误伤。
- **统计与命令可追溯性**：报告包含按席位统计的 `players`（含 `initial`、`initial_hp`、`alive`、`lost`、`hp_value`、`loss_value`、`tactic`、`facing`、`spawn`）、按阵营汇总的 `teams`、终局状态校验和 `state`、配置摘要 `config_digest`，以及 `commands`（含 `accepted`、`rejected`、按席位与动词分布的 `by_seat`，和记录 `seed`、`reverse`、`rotation`、`fingerprint`、`config_digest`、`argv` 的 `invocation`）。开启 `--trace` / `trace=True` 时附带完整 `trace` 事件流。
