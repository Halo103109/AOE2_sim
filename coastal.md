# 岸防封锁、反登陆与被堵港口场景组

`sim/coastal.py` 与 `sim/examples/coastal_*.json` 为独立离线模拟器提供三类可复现的海陆场景，仅依赖 `sim/` 内公开接口（`Rules`、`World`、`Order`、`Session`、`sim.scenario.v1`）与 Python 3.11+ 标准库，不引入新物理、直接扣血、刷钱或传送，也不读取外部游戏数据。

> 所有单位数值、地形尺度与控制器参数均属于**未校准的研究代理**，用于验证场景行为、信息隔离与指标核对。结果不能解释为实机胜率或训练效果，本文档也不做策略调优。

## 三个演示配置

| 名称 | 演示文件 | 核心过程 | `threat=False` 对照 |
|---|---|---|---|
| `lure` | [coastal_lure.json](examples/coastal_lure.json) | 岸堡诱船进入射界：诱饵船后撤至岸堡射界内，追击战船进入城堡火力范围 | 移除岸堡，仅保留海面舰船对抗 |
| `blockade` | [coastal_blockade.json](examples/coastal_blockade.json) | 封锁船坞导致新船逐个暴露：船坞按常规费用与时间依次造船，新船出港即遭遇封锁线 | 移除封锁舰队，新船正常出港并记录出港延迟 |
| `landing` | [coastal_landing.json](examples/coastal_landing.json) | 炮舰沿岸压制加运输船登陆牵引陆军：炮舰远距压制岸防建筑，运输船登船跨海卸载陆军牵引守军 | 移除沿岸压制炮舰，仅保留运输船登陆与陆战 |

三个 JSON 均严格遵循 `sim.scenario.v1`，可直接用静态场景入口或 `Session.scenario` 运行：

```bash
python3 -E -S -B -m sim scenario sim/examples/coastal_lure.json
python3 -E -S -B -m sim scenario sim/examples/coastal_blockade.json
python3 -E -S -B -m sim scenario sim/examples/coastal_landing.json
```

## 快速运行、会话交互与手动接管

`coastal.session()` 通过 `Session.create("coastal-v1", ..., factories=coastal.factories(limits), limits=limits)` 创建会话，支持单步推进、保存恢复、分叉与手动接管；`coastal.advance()` 是可复用的有界前进函数。保留 `coastal.FACTORIES`（默认使用 `Limits()`）兼容既有脚本。

```python
from sim import Order, coastal
from sim.session import Session

cfg = coastal.preset("landing", offense=(3, 19), defense=(42,), reverse=False)
game = coastal.session(cfg)

# 先由内置策略前进 10 轮（默认每轮 1 秒）
coastal.advance(game, steps=10)

# 保存并在另一实例中校验恢复
blob = game.dumps()
restored = Session.loads(blob, factories=coastal.FACTORIES)

# 手动接管 42 号席位 1 步，其余席位继续按各自视野决策
restored.control(manual=[42])
view42 = restored.observe(42)
coastal.advance(
    restored,
    steps=1,
    orders={42: [Order(u.id, "guard") for u in view42.own if not u.inside]},
)

# 交回内置控制器并跑到终局/截止时间
restored.control(manual=())
coastal.advance(restored)
metrics = coastal.summarize(restored)
```

若直接使用 `sim.scenario.v1` JSON 文件（无需自定义 factory）：

```python
cfg = coastal.preset("lure")
game = Session.scenario("sim/examples/coastal_lure.json", policies=coastal.controllers(cfg))
coastal.advance(game, until=30.0)
```

需要脱离 `Session` 批量运行 `World` 时，直接组合 `world, bots = coastal.setup(cfg)` 与 `sim.run.run(world, bots, interval=cfg.interval_s)`。

## 加载前规模与预算检查

在展开地图网格、编队循环或构造 `World` 之前，`check_limits()`（由 `build_scenario()`、`controllers()`、`setup()`、`factory()`、`make_factory()` 与 `session()` 调用）会基于 `sim.session.Limits` 执行保守上界检查，超预算立即抛出 `ReplayError`：

- **地图规模** (`limits.cells`)：按实际生效网格（显式 `map_rows` 尺寸，否则解析后的 `width × height`）校验格数并检查矩形一致性。
- **席位、编队、造船与合计** (`limits.entities`)：校验 `slots`（进攻/防守席位总数）、`offense_count` / `defense_count` / `train_count`，以及各模式按每席与合计展开的保守实体上界：
  - `lure`：席位 + 岸堡（`threat=True`）+ 进攻/防守舰船组。
  - `blockade`：席位 + 每防守席（1 船坞 + 所需住房 + 计划造船数 `train_count`）× 防守席位数 + 封锁舰队（`threat=True`）。
  - `landing`：席位 + 3 座岸防/补给建筑 + 守军陆军 + 运输船 + 登船编队 + 炮舰（`threat=True`）+ 额外进攻席护航舰。
- **初始指令数** (`limits.orders`)：校验各模式初始 `orders` 总数。

自定义预算的创建与重载示例：

```python
from sim import coastal
from sim.session import Limits, Session

budget = Limits(cells=4096, entities=64, orders=1000)
game = coastal.session(coastal.preset("blockade"), limits=budget)
restored = Session.loads(game.dumps(), factories=coastal.factories(budget), limits=budget)
```

默认 `coastal.FACTORIES` 等价于使用 `Limits()` 的工厂注册表；如需将海岸模式并入自定义工厂字典，可使用 `coastal.make_factory(budget)`。

## 常见参数调整方式

### 1. 更换船种与兵种

通过 `offense_ship`、`defense_ship`、`transport_kind`、`landing_unit`、`shore_army` 指定当前 `Rules` 内存在的类型；若使用 `sim/standard.json` 的升级船种，一并传入对应规则与前置科技：

```python
from pathlib import Path
from sim import Rules, coastal

# 内置参考规则切换火船封锁
cfg = coastal.preset("blockade", offense_ship="fire_ship", defense_ship="fire_ship")

# 使用 standard.json 切换战舰（需 naval_drill）
std = Rules.load(Path("sim/standard.json"))
cfg_wg = coastal.preset(
    "lure",
    offense_ship="war_galley",
    defense_ship="war_galley",
    offense_techs=("naval_drill",),
    defense_techs=("naval_drill",),
)
game = coastal.session(cfg_wg, rules=std)
```

### 2. 调整城堡/岸防范围

不改物理内核，可通过三种公开方式调整岸防射界：

- **修改规则射程**：`coastal.adjust_rules(fort_kind="castle", fort_reach=10.0)` 基于 `Rules.export()` / `Rules.from_dict()` 生成新规则（若新射程超过原视野且未显式给 `fort_sight`，会同步把视野提高到 `fort_reach + 1`）。
- **通过科技与驻军**：`defense_techs=("fletching",)` 为城堡/箭塔/战船加射程与攻击；`fort_garrison=4` 调整驻军额外箭数。
- **更换建筑类型或位置**：`fort_kind="tower"`，或通过 `fort_pos=(32, 11)` 将岸堡后移/前移改变其对海覆盖深度（偶边长建筑中心须落在整数格点，奇边长落在 `.5` 格点）。

### 3. 更换地形与地图尺寸

- 内置地形：`terrain="straight"`（平直海岸；`landing` 自动在陆地加 `#` 岩脊隔离集结滩）、`"cove"`（岬角/海湾）、`"strait"`（北岸大陆 + 西南集结岛，为 `landing` 默认值）。
- 尺寸与海岸线：`width`、`height`、`water_y`（`y < water_y` 为陆地 `.`，`y >= water_y` 为水面 `~`）。
- 自定义地形：传入矩形字符行 `map_rows=("...", "~~~", ...)`。生成器会拒绝所有越界、地形不符、重叠或未贴岸船坞的非法摆放。

### 4. 更换船坞位置与造船配额

- `dock_pos=(20.5, 17.5)` 移动船坞中心（`dock` 占 `3x3` 水格，中心须为 `.5` 坐标且至少有一条边与陆地相邻）。
- `train_count=3` 调整单船坞计划造船数（按当前规则费用自动配置初始资源与陆上住房，无隐性刷钱）。
- `exit_radius=8.0` 调整 `summarize(..., exit_radius=...)` 判定“完成出港”的离坞半径。

### 5. 调整步数、间隔、席位与换边

- **步数与时钟**：`hz`（每秒物理拍数，默认 4）、`limit_s`（场景时长上限）、`interval_s`（每轮决策间隔，须对齐物理拍）、`victory`（默认 `"sandbox"`，可选 `"last_standing"` / `"conquest"`）。`advance(game, steps=N, until=T, ticks=K)` 可随时截断步数。
- **多席位与非连续席位 ID**：`offense=(3, 19), defense=(42,)` 或 `offense=(5,), defense=(11, 27)`，同侧席位共享队伍号（`team=1` / `team=2`），支持 1v1、2v1 及更多席位。
- **换边镜像**：`reverse=True` 水平镜像地形、单位坐标、公共路径点与 `Slot.facing`。

## 信息与控制权隔离

- 每个 `CoastalPolicy` 只接收：当前 `Rules`、本席的公开地形与约定公共坐标（如巡逻点、诱敌点、出港点、登船/登陆滩坐标），以及每拍的不可变 `View`。
- 控制器**不持有** `World` 引用，不读取敌方真实 ID、隐藏单位位置或 `threat` 开关；攻击目标只来自 `view.visible` 提供的本席句柄。
- 隐藏敌人或未见岸堡的变化在进入视野前不会改变另一方视野或输出命令。

## 终局指标与空值约定

`coastal.summarize(world_or_session, rules=..., exit_radius=...)` 直接从裁判事件流与 `report()` 汇总以下可核对指标：

- **局态与未完成标记**：`status`、`winners`、`unfinished`（`running` 或 `timeout` 时为 `true`）、`timed_out`。超时一律 `winners=[]`，不记为胜利。
- **单位损失** (`losses`)：`total`、`by_kind`、`by_seat`、`loss_value_by_seat`、`ship_losses_by_seat`、`land_losses_by_seat`、`structure_losses_by_seat`。
- **造船与出港延迟** (`shipbuilding`)：`ships_queued`、`ships_trained`、`ships_cancelled`、`ships_interrupted`、`ships_exited`、`sunk_before_exit`、`first_ship_trained_s`、`first_ship_exit_s`、`mean_train_time_s`、`mean_train_delay_s`、`mean_launch_delay_s`、`mean_exit_delay_s`。无样本时所有时间/延迟项为 `null`。
- **火力来源** (`fire_sources`)：`total_damage`、`fort_damage`、`ship_damage`、`land_damage`、`shots_by_kind`、`damage_by_kind`、`damage_by_seat`、`damage_by_seat_kind`、`kills_by_kind`。
- **舰船对陆伤害** (`ship_to_land`)：`total_damage`、`to_structures`、`to_units`、`hits`、`by_weapon`、`first_hit_s`（无命中时为 `null`）。
- **登船与登陆事件** (`amphibious`)：`boarded`、`unloaded`、`lost_at_sea`、`first_board_s`、`first_unload_s`、`mean_transit_s`（无对应事件时为 `null`）、`landing_positions`、`by_seat`。

## 已知局限

- 沿用通用模拟器的离散步长、软避碰、无弹道追踪和固定驻军加箭模型，未对任何具体游戏版本校准。
- `summarize()` 若传入 `Session` 且使用了自定义 `Rules`，需显式传入同一 `rules=` 以匹配自定义兵种介质/分类。
- 内置控制器仅用于稳定复现场景机制，并非最优战术实现。
