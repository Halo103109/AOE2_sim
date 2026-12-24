# 精细战斗与五向命中对照

0.6.10 · [可选系统](systems.md) · [2D 回放](viewer.md) · [自定义规则](profiles.md)

**适用范围**　可以在同一套世界状态下观察发射、飞行、碰撞、扣血和增益。未校准项目包括散布、偏弹伤害、穿透末段、光环数值、友伤、驻军箭数和边缘衰减。公共参考参数用于验证机制。决定版数据由调用方在本机提供。程序不读取游戏安装目录。

## 先看一场

在包含 `sim/` 的目录运行。文件名已存在时选新名字。使用 `--stdout-only` 可以跳过普通 JSON 的保存。

```sh
python -E -S -B -m sim.viewer scenario sim/examples/crossfire.json --interval 0.1 --output data/viewer/crossfire.html
python -E -S -B -m sim arena --left archer:12 --right skirmisher:8 --left-age 2 --right-age 2 --distance 6 --hz 10 --interval 1 --seconds 25 --seed 17 --systems sim/examples/direct_fire.json --trace --output data/archers.json
python -E -S -B -m sim match --teams 1,1,2 --strategies rush,balanced,boom --terrain coast --seconds 120 --seed 17 --systems sim/examples/direct_fire.json --output data/coast.json
```

- [混战示例](examples/crossfire.json)给弩手配置穿透、给精锐掷矛手配置地面爆炸、给斥候配置友军光环。这些是为了让多种效果能在一小张地图上同时看清而设计的假想武器。
- [直射示例](examples/direct_fire.json)仅为两个兵种设定直射和偏弹，其他武器保留原命中算法。它使用当前规则文件内的基础精度，参考规则中有些武器的精度为 1。换成本机规则可用 `--rules FILE`。开启新系统不会自动替换单位数值。
- `sim` 和 `sim.viewer` 的 `arena` 与 `match` 共用 `--systems FILE`。文件顶层直接写系统名。对局原有开局书与新文件若重复指定同一系统会报错。手写场景在 JSON 内放 `systems` 字段。Python 接口分别是 `Arena(systems=...)`、`match.setup(..., book=...)` 中的 `book["systems"]` 和 `World(..., systems=...)`。
- 不启用这些系统时继续使用历史算法。旧回放可以直接打开。裁判视角显示在途弹、命中位置、穿透、影响范围和光环。要看每拍效果，在 10 Hz 设采样间隔 0.1 秒，稀疏采样可能错过短暂落点。共享单席数据时用 `--seat` 单独导出，包含裁判数据的 HTML 即使切换视角仍持有全场记录。

## 一发箭怎样算

1. **时序**　`timing: {}` 为全场启用按单位计算的装填时钟。仍先检查射程、抬手和攻击目标。以理想到期拍累积小数，实际发射取下一可用整数拍。若延迟了整拍，重新从实际发射时刻计时，不补发错过的齐射。持续出手的间隔受装填、前摇和每拍最多一轮的限制。命令、移动和转向仍按拍执行。
2. **瞄准**　`projectiles` 为有弹速的武器启用飞行。可在 `weapons` 按类型指定，未列出的武器读取 `default`。省略默认项时采用直射，显式设为 `null` 时未列出的类型沿用旧结算。武器可设 `lead: true` 或 `lead_tech` 指定启用提前量的科技。连续可见时用最近两次位置估算速度，没有未来命令。射出后不再追踪。
3. **精度**　按 `Spec.accuracy` 抽样。用 `accuracy_tech` 指定的科技完成后精度设为 1。瞄偏时用独立随机流在半径 `spread` 的圆盘内等面积选落点，默认 0.25 格。抽中精准仍可能被横移躲开，瞄偏也可能擦到目标。提高精度和预测移动可以分别开关。
4. **相交**　`line` 取飞行线段上最早的有效接触。移动单位按圆形，静态建筑按方形，`radius` 为额外弹体半径。每拍按相对运动求交，最后一段只取实际到期的拍内比例。默认在瞄准点停止，可用 `extension` 延长直射或穿透。友军不挡直射，`incidental` 为其他有效敌方目标的直接伤害倍率，0 表示不拦截。地形遮挡和三维弹高未建模。
5. **穿透与落点**　`pierce` 对每个沿途单位至多算一次，延伸段可以继续命中后排。`ground` 只检查落点当时的位置。发射后射手死亡也不会删除弹体。穿透与范围伤害不能配在同一武器上。
6. **范围伤害**　在 [battlefield.weapons](battlefield.md) 指定半径、衰减、友伤、自伤和空地爆炸。新增 `target_groups` 允许限定受波及的类型或兵种组，也支持 `structures`、`mobile`、`land`、`water`。用 `distance` 选 `center` 或 `edge`。允许地面落空仍爆炸须设 `on_miss: "splash"`。主目标直接命中后不会再吃同一次溅射。最终扣血由同拍伤害结算统一执行。

## 驻军、增益与科技

`volley.weapons` 以武器名为键。基础箭数 `base` 默认取单位规则的 `shots`。额外箭数为驻军总权重整除 `every`，上限 `max_extra`。二者都要给出。未设 `weights` 时真实驻军各计 1，设了权重表则未列明的种类计 0。匿名驻军按 `anonymous` 计数。已经离开、死亡或只是场外待命的单位不增加箭数。未列入 `volley.weapons` 的武器沿用默认式：`shots` 加匿名或真实驻军数整除 2，不区分近战与远程。内置参考规则的冲车容量为 0，不会触发。自定义规则若允许冲车驻军，每 2 名驻军会多结算一次完整撞击；可用 `"volley": {"weapons": {"ram": {"every": 1, "max_extra": 0}}}` 关闭。驻军冲车的真实伤害公式没有实机校准，这里不主张哪种数值正确。这只处理同一拍齐射。逐段延迟、每段不同伤害和连续攻击由可选的 [`bursts`](bursts.md) 显式配置，不会自动套用到任何兵种。

`auras.effects` 是一个列表，每项要求 `name`、`source`、`targets` 和 `radius`。按每拍开始时的位置计算，跨界效果从下拍生效。驻军、未完工和死亡的施加者不产生光环，已射出的弹体保留发射状态。

| 参数 | 含义 |
|---|---|
| `relation`、`include_self` | 自军 `own`、含自军的盟友 `allies` 或敌方 `enemy`。默认不影响施加者本身。停战不等于结盟 |
| `tech` | 要求施加方已经完成指定科技 |
| `speed`、`reload` | 速度和装填间隔的倍率，后者越小射速越高。已经排定的装填不会倒推 |
| `attack`、`regen` | 攻击增量、每秒回复的生命。回复受生命上限约束 |
| `stack`、`max_sources` | `once` 同种效果最多一次，`add` 按来源线性累加增量并要求明确上限。不同效果按列表顺序复合 |

已有按半径、阵营、兵种、数量与科技过滤的通用机制。不会凭单位名称自动给百夫长、莫纳斯帕或商队旅馆加成。真实数据和条件需要独立证据。

## 分开核对精度、命中和扣血

```sh
python -E -S -B -m sim.motion_probe --shooters archer skirmisher --target knight --hz 4 10 20 --gap 1.5 2.5 3.5 --count 32 --spread 0.75 --seed 0 --output data/motion.json
python -E -S -B -m sim.combat_load --seats 8 --units-per-seat 12 --ticks 480 --hz 10 --seed 17
```

[五向对照](motion_probe.py)用于单发、同介质、无驻军的直接射击。间距按碰撞体边缘计算。它比较旧算法和启用时序与直射的新算法，每次发射后复制为静止、靠近、远离和两侧横移，期间不再开火。只统计目标实际扣血。指标 `motion_disagreements` 只比较四个移动方向。每组共用一次精度抽样，跨频率、距离、兵种也复用种子，不能把各条路径当成独立样本。该对照未测试提前量，相关测试另见[移动与科技](tests/test_lead_motion.py)。

以下代码读取裁判事件。旧算法没有逐弹编号，汇总时不会被当成发射失败。

```python
import json
from pathlib import Path
from sim.trajectory_report import report

game = json.loads(Path("data/archers.json").read_bytes())
summary = report(game["trace"])
print(summary["global"]["accuracy_vs_outcome"])
print(summary["incomplete"])
```

- `fire` 按轮计，`launch` 按弹计。一个穿透弹可以对应多个 `impact`，以自己的 `flight_end` 结束。某一拍内接触的时间为 `tick - 1 + fraction`，除以 Hz 后换算为秒。
- `impact.damage`、`splash` 和汇总中的 `reported_*` 是结算前提议伤害。实际伤害看 `damage` 事件，包含近战和致死截断，配置了范围武器（`battlefield.weapons`）或移动弹体（`projectiles`）时其 `splash` 字段区分直接命中（含拦截与穿透）和范围波及。目标没被直接命中时可能产生 `miss` 并波及其他单位。
- 未飞完时结束对局属于可见的截断。检查 `unfinished`、`incomplete` 和具体问题，避免把在途弹都计作失手。若需要玩家视角，禁止把裁判日志交给策略。
- [压力测试](combat_load.py)只测合成负载，席位数可取 2 到 8。加 `--memory` 使用 tracemalloc 单测 Python 分配峰值，耗时显著增加。它不会重置调用方已经启用的进程级峰值。
