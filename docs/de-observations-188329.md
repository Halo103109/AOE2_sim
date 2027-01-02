# Build 188329 的脚本读数与交战短窗

后续[模拟器修正与标准 AI 对照](standard-combat-188329.md)记录了移动中回射、城堡换目标和完整对局。下文保留实机观测和修正前的对照。

实机上，**显式写入零焦点后，两个状态谓词都为真**。直接查对手总人口、查已见过的单位数、在当前视野搜索目标，会得到三种不同的答案。标准 AI 在本次封建开局面对两骑也训练了长矛兵。没有证据能从一个固定骑兵数量推断所有对局的出兵或胜负。

## 范围和排除项

原版离线编辑器，客户端 101.103.57257.0，Build 188329。双方不列颠，标准难度，XS 读到 3。前四组使用独立的短探针，最后一组用未改动的官方标准 AI。用原生录像的命令、时钟同步点和 XS 观察相互核对。这里只公布汇总和自写模拟器用例。

30 次主样本，另有 6 次预检、补测或对照。共留存 35 份录像、36 段 XS。缺少 AI 文件和语法被拒的两次启动排除在以下分组之外。其余 34 次中，一次城堡对照不满足前提，两次标准 AI 的 XS 不完整。各项按可用记录分别判读。时间按游戏时间计算，原版 turn 不与模拟器拍号直接换算。

## A01　焦点为零的脚本判断

按[公开探针](worker-focus-188329.md)运行 8 次。每次只写一个值。分别用 `up-modify-sn` 和 `set-strategic-number` 写战略数 251，核对写入当次和下一次扫描的 16 条结果。两种写法和两次读取完全一致。

| 写入值 | 读回等于写入值 | player-valid focus-player | player-in-game focus-player |
|---|---|---|---|
| 1、2，实有席位 | 是 | 真 | 真 |
| 0 | 是 | 真 | 真 |
| 4，空席 | 是 | 假 | 假 |

基线 `9c1863e` 的读回、有效、在场在零焦点下为 `100`，旧实验 `script_focus_zero_valid` 为 `110`，新实验 `script_focus_zero_status` 为 `111`。两个实验互斥。新选项只回答显式写入后的这两个焦点谓词，记录 `player:focus-zero-status`。未写入、直接玩家号 0、目标引用、外交、Gaia、搜索和名册保持原行为。

## A02　人口、已见计数和可见搜索

6 次独立开局，每次 6 个阶段。以直接玩家号 P 查询对手，开始时对手的总人口为 2。只让一名村民进入视野，随后撤走，最终在观察席看不到的位置死亡。

| 阶段 | players-population P | up-get-player-fact P 30 0 | up-find-remote 904 | players-unit-count P |
|---|---|---|---|---|
| 尚未接触 | 2 | 2 | 0 | 0 |
| 看见其中一人 | 2 | 2 | 1 | 1 |
| 第 25、38、50 秒，已离开视野 | 2 | 2 | 0 | 1 |
| 第 61 秒，已在视野外死亡 | 1 | 1 | 0 | 1 |

两项研究开关相互独立。

* `script_enemy_population` 允许离线研究驱动把每个在场敌方的总人口传给已绑定的近似脚本。按席位、拍号和对手列表检查，缺值、重复、错席、同拍改值均拒绝。只用于表中两种直接查询，标记 `population:enemy-total`。没有给常规观察增加字段，也没有给出敌方单位、兵种、坐标、资源或军民拆分。焦点、目标、组查询和其他事实继续走原路径。普通 `ScriptMatch` 拒绝这个额外输入。
* `script_seen_unit_count` 仅按脚本扫描时本席看见的已完成非建筑单位的本席句柄去重。已确认旧位置为空时仍记得见过它。只对直接敌方的 `players-unit-count` 生效，标记 `count:seen-unit-handles`。与[旧的探索计数](standard-observation-access-188329.md)并用时，此查询优先采用新计数。远端对象搜索只看当前视野。300 秒分段清理沿用原先估计，本次只观察到约 62 秒。可见死亡、转换所有者、跨周期和特殊人口单位都未标定。

**进出城另行判读。** 人类控制的两次，村民在第 30 至 41 秒仍驻留。AI 控制的四次，在约 29.43 秒均有所属席位的出城命令。两次追加逐 turn 记录显示在第 2138 turn 进驻、第 2139 turn 离开。场景预设卸载在第 42 秒。不能将进驻后立即离开一律归为寻路失败，也不能仅凭原生命令反推是哪段管理逻辑发令。

## A03　弓手移动和集结

8 次实机短窗。两名敌对弓手，每种指令各两个方向，探针没有安排攻击。下表列出本方首次观测到的锁定和造成伤害，按游戏秒采样。

| 初始任务 | 锁定 | 造成伤害 |
|---|---|---|
| 空闲 | 8 | 9 |
| 普通移动 | 15 | 16 |
| 巡逻 | 11 | 14 |
| 训练后集结 | 58 | 59 |

集结组录像中训练命令在 6.465 和 6.472 秒。木材和黄金从 125 和 145 降到 100 和 100，第 49 秒看到实体。移动和集结两组都在目的地前锁敌。原版内建管理器、对手反击和接近目标可能共同作用。两个方向的实际移动终点有取整差别。

[公开弓手对照](../tools/archer_contact.py)用基础规则、每秒两拍、`posture` 和普通集结。四种任务、两个方向、敌方坚守或禁止攻击，共 16 行。席位 1 没有收到攻击命令。读取本席实际可见对象，核对真实训练回执、支出和完工，再按攻击者与受害者配对事件。模拟器内的两个方向记录相同。以下为敌方坚守的模拟器拍号。

| 任务 | 首次看见 | 首次受到伤害 | 抵达 | 锁定 | 造成伤害 |
|---|---|---|---|---|---|
| 空闲 | 0 | 3 | — | 1 | 3 |
| 移动 | 11 | 47 | 39 | 40 | 47 |
| 巡逻 | 11 | 20 | — | 12 | 20 |
| 训练后集结 | 101 | 112 | 140 | 141 | 148 |

集结组第 70 拍完工。即使已中箭，该单位仍先走完路线。[移动分支](../sim/combat.py)在索敌前直接返回。[集结指令](../sim/construction.py)默认是普通移动。问题在于行为顺序。公开用例的地形、射程、时钟和对手与实机不同，不能直接相减来校准延迟。保留移动优先的默认行为。下次应在同一实机位置固定双方，分别控制能否射击、能否命中、手动撤退和集结，核对锁敌、命中和改令的先后。

## A04　城堡丢失指定目标

5 次实机实验。空城堡面对两辆增加生命值的冲车，先自然锁定备用目标，再由玩家指定另一辆。1 次没有先锁定备用对象，排除。补充对照只在第 1 秒重置备用对象位置。

| 指定目标在第 65 秒的变化 | 重新锁定备用对象，秒 | 备用对象再次掉血，秒 |
|---|---|---|
| 死亡 | 65.873、65.840 | 66.381、66.356 |
| 开始走远，仍存活 | 78.318、78.397 | 79.068、80.865 |

现有 [building_guard 对照](../sim/tests/test_building_guard.py)覆盖指定对象死亡、失去视野和仍可见但在射程外。前两种可恢复警戒，第三种仍保留指定目标。实机尚缺城堡所属席位的可靠可见性记录，不能认定仅出射程就该换目标，亦不能把重新锁定和伤害记在同一时刻。

## A05　官方标准 AI 能否买兵

6 次主样本和 1 次试跑。平地、封建、二席标准 AI，16 村民、城镇中心、兵营、哨站、6 房屋，初始食木石金为 950、800、150、160。没有预置长矛兵。一席固定 5 人口，用远处村民补足，近处为禁止攻击的斥候，设置生效前有短距离移动。两个方向按 X 与 80−X 布置。每格仅 1 次，主窗口为开场至第 210 游戏秒。

| 放置斥候 | 正向、反向长矛兵订单 | 正向斥候 | 反向斥候 |
|---|---|---|---|
| 2 | 1、1 | 常规采样无伤害，缺开场和高频段 | XS 到约第 18 秒，后续不判 |
| 3 | 1、1 | 均满血 | 第 44、53、62 秒死亡 |
| 4 | 2、2 | 均满血 | 第 43、52、61、70 秒死亡 |

* 六组录像的第一单都在第 0.163 至 0.169 秒。市场也开工，不能从总库存变化拆出第一单的实际净支付。试跑计划第 20 秒移近两骑，第一单早在第 0.169 秒就出现了。
* 四骑两组第二单分别发生在第 29.585 和 29.579 秒。食物从 915 减至 880，木材从 40 减至 15。第二名长矛兵在第 58.913 和 58.902 秒观察到完工。
* 可见性探针连己方兵营的阳性对照都没有通过。斥候放置数量不能代替脚本实际读数。三骑组第一名长矛兵首次采样距最近斥候约 9.043 和 5.903 格，出生位置、索敌和路径仍需分开。没有证据说明哪一个单独造成镜像差异。
* [早先模拟器的出兵实验](standard-production-188329.md)取自另一局的中途状态。开局经济、脚本历史和观测不同。不能凭两次下单或一次超时就归因于固定阈值、强制投降或调整裁判。

## 候选复核与回退

三个选项都默认关闭。启用时要求显式近似模式，选项分别绑定开局、脚本身份和恢复点。只给 [build_research](../tools/behavior_profile.py) 传入已经核验的配置、规则和脚本。每次从相同开局只改一项，再比较组合。

```python
from tools.behavior_profile import build_research, freeze_research, restore_research

# config, pair and scripts are the caller's existing, verified research inputs.
def make(**flags):
    return build_research(config, pair, variant="baseline", scripts=scripts, **flags)

flags = dict(script_focus_zero_status=True, script_enemy_population=True,
             script_seen_unit_count=True)
trial = make(**flags)
trial.advance(2)
point = freeze_research(trial)
copy = restore_research(point, make(**flags))
for game in (trial, copy):
    game.advance(4)
assert freeze_research(trial) == freeze_research(copy)
```

这些研究局的 `training_eligible` 和 `calibrated` 均为假。外部总人口属于额外的研究输入。没有给训练网络、内建策略或常规 Studio 增加这个输入。用原提交、原规则、原配置和原包重放历史存档。新开局关掉三个选项可回到旧读数，不能跨版本换用存档。

在仓库根目录运行公开小场景。无需官方 AI 文件。转换数据与原生库缺失时相应测试会跳过。

```sh
python -B -E -X utf8 -m tools.archer_contact
python -B -E -X utf8 -m unittest -v \
  sim.tests.test_idle_defense sim.tests.test_host_posture sim.tests.test_building_guard \
  sim.tests.test_wall_approach sim.tests.test_wall_access sim.tests.test_travel_mirror \
  sim.tests.test_host_focus_start sim.tests.test_host_explored_counts sim.tests.test_host_roster \
  sim.tests.test_per_visibility sim.tests.test_host_gaia_counts \
  sim.tests.test_focus_status sim.tests.test_enemy_population \
  tests.test_behavior_profile.BehaviorProfile \
  sim.tests.test_host_match sim.tests.test_host_match_approx \
  sim.tests.test_host_snapshot.SnapshotTests.test_all_branches_agree_after_every_step \
  sim.tests.test_host_snapshot.SnapshotTests.test_other_inputs_are_refused_before_the_state_is_read
```

Linux、Python 3.12.16、单核，137 项中 132 项通过，5 项跳过。跳过项为 1 项同版转换规则、2 项原生 AI 库、2 项依赖其他工人实验的组合。公开自编脚本还验证了两种人口读数可以影响模拟器下单，但不会获得隐藏目标。只在满足自编条件时下单，扣 35 食物、25 木材，第 44 拍仅完工 1 名长矛兵，逐拍经济对账。这个支付例使用基础规则，不能代替官方脚本复测。

公开双席 PER 与 XS 场景在基线和候选的默认配置逐拍相同。可在两个版本分别运行下列代码。对比第 0 至 75 拍的世界、回合、会话、两席帧及脚本状态，预期摘要均为 `165ce852414606246e66f31ee47725a569b3b437e012124f53af2c86a974cc90`。

```python
import hashlib
import json
from sim.tests.test_host_snapshot import make, evidence

m = make(seed=3)
rows = [evidence(m)]
for _ in range(75):
    m.step(ticks=1)
    rows.append(evidence(m))
raw = json.dumps(rows, sort_keys=True, separators=(",", ":")) + "\n"
print(hashlib.sha256(raw.encode()).hexdigest())
```

这批没有在新候选上运行同版官方私包对局或长局。墙体接触、城镇中心零石维修与逐笔费用、自动复种、猎物半径、SN7999 和 VerifyLoad 仍需独立取证。不能把这组短窗计为严格兼容、稳定版验收或正式训练晋级。
