# AOE2 Sim

可独立运行的策略研究环境，模拟内核支持无界面批处理。复制整个 `sim/` 到空目录，在其上一级运行 Python 3.11 即可。核心只用标准库，不导入训练工程，不启动游戏和网络服务。

这是带有明确近似的实验模型。内置 `reference.json` 用于可复现的开发对照，包含简化的费用、前置、伤害、驻军和建造参数。未做决定版实机校准。报告同时给出规则标签与参数摘要。不要把模拟局数解释成真实比赛或官方 AI 的胜率。

[离线战局查看器](viewer.md)可生成带时间轴的单个 HTML 文件，能切换裁判与玩家视角。地图和数据页共用时间轴，支持规则来源、资源曲线、兵力、采集、战损和驻军对比。仅向某一方提供信息时，用 `--seat` 单独导出。用于训练的依赖、教师和结果存档留在模拟器外。

[时序、弹道、范围伤害和光环](combat.md) · [多段与连续攻击](bursts.md) · [文明与科技](profiles.md) · [手动接管、保存和分叉](session/README.md) · [本地 PER 子集](per/README.md)

替换数据时先做[规则与开局预检](preflight.md)，再查看[工种、田地与采集](harvest.md)和[跨岛舱单](crossings.md)。[独立运行与换边验收](acceptance.md)可一次检查常规对局、指定战斗、多人控制、存读档与批处理。

## 保存对局

从项目根目录运行命令行时，结果默认写入 `data/simulations/`，同时保留原有终端输出。使用 `--output 新文件名` 指定完整路径，或 `--data-dir 目录` 更改自动命名的根目录。环境变量 `AOE2_DATA_DIR` 优先于当前目录 `.env` 里的同名设置。JSON 命令可选 `--stdout-only`。导入库和训练循环不会自动写盘。

## 选择入口

| 使用方式 | 入口 |
|---|---|
| 完整开局、资源消耗、施工、科研、组队和终局 | [常规对局](#常规对局)和[综合开局](combined.json) |
| 羊、鹿、野猪、狼等独立动物（可选） | [野生动物](wildlife.md) |
| 两军对战或任意人数、队伍、编成和初始阵地 | [竞技场](arena.py)、[多方战斗](armies.md)、[编队](formations.md) |
| 墙、前置城镇中心、固定地形和指定命令 | [攻城案例](breach.md)、[自定义场景](scenario.py) |
| 多人输入、席位交接、分支与故障复现 | [会话](session/README.md)、[逐席导出](perspectives.md)、[比较存档](reproduce.md) |
| 批量运行、地图换边、检查资源和伤亡 | [批次](batch.md)、[对照矩阵](matrix.md)、[裁判账本](accounting.md) |
| 选用本机 Rust 实现并对照 Python | [构建和逐拍验证](native/binding.md)、[统一启用与核对](native/unified.md) |
| 启用 Rust 资源经济内核并核对账本 | [覆盖范围与对照](native/economy.md) |

## 常规对局

```powershell
py -3.11 -m sim match --strategies boom,balanced --seed 9 --seconds 3600
py -3.11 -m sim match --terrain islands --teams 1,1,2 --strategies rush,boom,balanced --seed 82171 --rotation 1 --seconds 3600
py -3.11 -m sim match --teams 1,1,2 --strategies rush,balanced,boom --terrain coast --seed 21 --output build/three.json
py -3.11 -m sim match --teams=-,-,- --seed 22 --reverse --seconds 3300
py -3.11 -m sim match --openings sim/openings.json --stock 200,200,100,150 --interval 3 --cap 100 --trace --output build/full.json
```

`--teams` 每个位置对应一位玩家。相同数字为同队，`-` 各自为战。省略时默认两人单挑。`open` 在环上布置基地，`coast` 沿连续海岸排列，有共同陆路和海路。`--spacing` 控制相邻基地间距，`--rotation` 循环换位，`--reverse` 左右镜像开局。种子影响矿位和资源量。初始地形和出生区域公开，各方仅能用本席位视野确定敌人是否仍在原地。内陆、海岸同用 `conquest`，超时没有赢家。单条海岸的中间与两端并不等价。

### 综合开局

使用 [standard.json](standard.json) 与 [combined.json](combined.json) 可以在同一局启用[七个可选模块](systems.md)、[生成地形](landscape.md)和按来源区分的采集规则。下例用两个同队席位对一个独立席位，地图与席位可换。默认开局继续使用原有的简化参数。

```powershell
py -3.11 -E -S -B -m sim match --rules sim/standard.json --openings sim/combined.json --teams 1,1,2 --strategies rush,balanced,boom --terrain coast --seed 17 --seconds 300
```

`site_sources` 依次对应 `sites` 中的资源点，`landscape_sources` 把生成的资源类型映射到来源。森林通过 `World.resource("wood", pos, amount, blocks=True)` 注册。砍完后物理障碍立即消失，其他席位要重新侦察才知道通道已打开。城门依通行权和锁定状态分别处理路径和碰撞。

加 `--wildlife` 可把通用动物食物点换成可驯养、可狩猎和有攻击性的[独立动物](wildlife.md)。自带参数是公开演示值，不是原版数值。

手写场景可用 `map: {"rows": [...], "heights": [[...]]}` 设地势。初始命令用标签引用本方实体、已知资源和可见目标，解析时按本席观察换算。外交、贡品、遗物和队列序号使用对应的数字标识。示例见[初始命令测试](tests/test_scene_inputs.py)。

[开局册](openings.json) 控制资源点、初始成员、建筑和兵种名、工人比例、各时代生产上限、集结规模与驻守阈值。`rush`、`balanced`、`boom` 都是可替换的研究对照。新规则的采集建筑产出在 `supplies` 写成建筑名到 `[资源名, 总量]` 的映射。`--rules` 决定实际可用的对象、时代前置、生产时间和成本。规则与开局的名字必须对应。任意手工地形与开局可使用 `scenario` 或 `World`。

```python
from sim.match import Match, openings, setup
from sim.run import run

book = openings()
book["plans"]["boom"]["wave"] = 10
cfg = Match(teams=(4,4,9), strategies=("rush","boom","balanced"), terrain="coast")
world, bots = setup(cfg, seed=41, book=book)
# 可替换 bots[3] 为只收 View 并返回若干 Order 的可调用对象。
result = run(world, bots, interval=cfg.interval)
print(result["status"], result["players"]["3"]["era_s"])
```

输出含每席位的实际升代时间 `era_s`、已建成建筑 `built`、训练、损失、峰值人口和资源收支。计数保留已建成后被摧毁的建筑。`--trace` 另存命令、接单、实际交付、生产与伤害事件。原始策略没有读写游戏和训练代码的接口。方向平局随本方朝向处理。`Slot.facing` 可设为 `1` 或 `-1`，手工场景默认为 `0`。后续见[批量对照](batch.md)和[常规测试](tests/test_match.py)。

在开局册 `siting` 中设 `clear_exits: true` 可让空手闲人给真实驻军让路。`survey_building: true` 要求下地基前能看见每个格心。两项默认关闭。已知阻塞案例中，两项都消除了对应拒单，但短期资源交付没有改善，保护村民仍是问题。见[行为测试](tests/test_exits.py)。

存放点全部丢失后，示例控制器可恢复卸货。仅当满载村民所带资源没有本方可用存放点时触发，优先用空手的空闲村民或已在途中的建造者，没有时才由一名卸货受阻的载货村民施工，货物保留。正常采集或正在向可用存放点卸货的村民不会被恢复逻辑抽走，普通建造计划的选人规则不变。候选取自开局册的 `base` 与 `depots`，须满足时代、前置、文明替换、库存和选址约束。付款所需资源（通常是木材）的收入中断时，先恢复它的存放点，并先于其他建筑。已付款的地基只续建，不重复付款。付不起、缺前置或无合法站点时不下新命令，也不为此预留资源。只处理陆上村民，不处理渔船，也不识别存放点仍在但无路可达的情况。开局册 `economy.gather_access` 让自动派工只选走得到的资源点，并把无路可走的工人改派到别处，见[采集可达性与改派](gather-access.md)。恢复逻辑见[恢复测试](tests/test_dropoff_restore.py)与[卸货保护测试](tests/test_dropoff_unloading.py)。

## 岛屿对局

`--terrain islands` 为每席生成独立岛屿。所有水域相连，陆上没有通往对手的通道。双方都从普通开局开始。示例控制器复用常规采集和建造规则，按本席已知情况造船、调集乘员、登陆、尝试返航。运输船只有实际靠岸才装卸。敌岛资源不会吸引本岛的村民。席位较多时船队轮流选择对手出生岛，航程会变长。

可以在开局册里加入下面两组可选配置，或用 Python 修改 `openings()` 返回的副本。默认选用每席一艘运输船，发船门槛 3 人，等待超时允许带着现有乘员出发。`escort` 表示下单前已有的军舰数量，不保证这些军舰会贴身护航。在岸外只依据本方观察和旧目击重新选点。

```json
{
  "islands": {"half_width": 11, "depth": 18, "shore_distance": 5, "north_water": 2, "south_water": 16, "edge_water": 5},
  "crossing": {"enabled": true, "carrier": "transport", "party": 3, "min_age": 2, "wait_s": 36, "escort": 1}
}
```

`shore_distance` 表示初始城镇中心到南岸的距离，默认为 5，最小为 3，并应在北侧留出至少 8 格。更换开局册也要保证单位和资源实际放得下。调整时陆地资源跟随城镇中心，水上资源相对南岸的位置不变。比如将 `half_width`、`depth`、`shore_distance` 设为 20、40、20，配合 `--spacing 52`，可测试拥有内陆纵深的岛屿。

`--spacing` 需要大于岛宽，即 `2 * half_width`，才能留出水道。`enabled=false` 禁用示例控制器的运输船计划，战舰与渔船仍可生产。`carrier` 可换为规则内由本方港口生产且能载人的船。`party` 不能超过该船容量。此开局面向小图开发，炮舰可能覆盖整座岛的经济区，扩大岛屿的影响应独立验证。详见[可独立运行的岛屿测试](tests/test_islands.py)。

## 自选兵种对战

```powershell
py -3.11 -m sim list
py -3.11 -m sim arena --left knight:10 --right pikeman:20 --distance 12
py -3.11 -m sim arena --left knight:4,crossbowman:6 --left-ai focus --right spearman:9,archer:3 --right-ai kite --terrain choke --gap 3 --jitter 0.2 --pairs 4 --seed 66 --output build/pairs.json
py -3.11 -m sim arena --left galley:5 --right fire_ship:3 --terrain water
py -3.11 -m sim arena --left galley:4,knight:2 --right fire_ship:2,pikeman:2 --terrain shore
py -3.11 -m sim scenario sim/examples/shore.json --trace
```

- 双方的列表顺序决定前后排，首排相距 `--distance` 格。玩家 1 为 left 编成，2 为 right。自动选择陆地或海面，混合时自动分配两条陆海通道。地形 `choke` 支持指定通道宽度。
- `--left-ai`、`--right-ai` 各自可选 `charge`（接敌）、`focus`（优先射程内残血目标）、`kite`（冷却时拉开距离）和 `guard`（不移动）。控制器仅读取本方视野，双方均已知对方出生方向。静态驻军或指定坐标请使用[局面文件](examples/shore.json)。
- `--left-tech fletching,forging` 与 `--right-tech` 分开设置起始属性科技。兵线升级直接指定最终单位。竞技场允许自由搭配，忽略训练建筑、费用与时代限制。常规对局按建造和训练前置检查。
- 默认一次，`--pairs N` 对 N 个连续种子逐一左右镜像，每对保留逻辑席位与随机流。每局分别输出胜方、超时、各兵种剩余数量和生命、阵亡数量与资源价值。汇总单列换边结果不一致的对数。默认不随机改位置，`--jitter` 在 0 到 0.45 格内随机扰动初始坐标。确定性场景仅换种子可能得到完全一样的结果。
- `--hz` 控制物理频率，`--interval` 控制策略重评间隔，`--seconds` 设置截止时间。单局可用 `--trace` 输出含时间、命令、命中与死亡的裁判事件。加 `--output` 写新文件，不覆盖旧记录。
- 可选 `--rules path/to/my.rules.json` 替换内置参数。沿用 `sim.rules.v1`，兵种名来自当前配置。找不到的兵种、属性、地形与编成冲突均拒绝运行，禁止静默替换。Python 入口为 `sim.arena.Arena`、`Army`、`setup`、`play` 和 `series`。见[同一控制循环、镜像、战损和自定义兵种测试](tests/test_arena.py)。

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
- `View.building_workers` 只含上一拍确实推进施工或补种的其他席位工人句柄。工人和工地必须在该拍开始和结束时都能看到。接单或赶路不算。不会提供订单、工地对应关系或场外记录。盟友也可能在列表内，策略要自行按 `allies` 过滤。该信号是模拟假设，实机可见条件仍须单独核对。
- `View.resources` 的编号是本席首次发现的负整数。用这些编号下达 `gather`，己方田地的 `Own.resource_id` 与已执行的采集目标也使用同一组编号。另一个玩家的 `-1` 可能是不同资源。裁判建图时 `World.resource` 返回内部编号，需要时用 `world.resource_handle(observer, node)` 查询本席已知的编号。未见返回 `None`。手工场景可直接写资源标签，起始命令按席位翻译。旧版原始命令应在对应提交下复算。
- 普通局的可选 `siting` 参数控制建筑记忆、选址失败的等待时间和威胁规避。默认记住已观察的固定建筑，未在下一次观察中确认的工地会避开 45 秒。兼容旧开局配置，缺省该节表示关闭全部新增开关。快照时需同时复制世界和有记忆的控制器，例如 `deepcopy((world, controllers))`。
- 对手的 `Contact.id` 由观察者在首次目击时分配，用这个编号下达 `attack`。己方当前攻击命令也返回同一编号。真实对象编号只供裁判、初始局面和调试事件使用。裁判可用 `world.contact_id(observer, actor)` 查询已知对象的观察编号。策略不可访问该接口或裁判数据。寻路只使用公共地形和本席已发现的建筑，实走时再检查物理碰撞。战船不能隔着一整排封闭岸墙卸载，陆上近战不能隔岸砍船。
- `issue({slot: [Order(...)]})` 在同一轮视野上检查意图。同一单位冲突的两条命令都拒绝，返回 `(席位, 单位, 原因)`，空原因为已接单。同一方资源不足时按列表顺序分配。`step` 推进一拍，`advance(..., until=...)` 走到绝对游戏时刻或终局。`hz` 为每秒步数，默认 4。输入时刻要落在步边界。
- `supplies` 指定可收获的专用建筑。田面可通行，不能叠建。每块田同一时刻只接受一名采集者。`Own.resource_id` 是完工田对应的本方节点，余量取自 `View.resources`。耗尽时用 `Order(worker_id, "renew", field_id)` 按原价重种，工人先执行 `finish`。暂停后可由另一名工人继续，受损建筑不会因重种回血。实际完工数与完成补种数分列。参见[田地和最后一批交付](tests/test_fields.py)。
- `snapshot()` 保存可独立运行的内存副本，`fork()` 从指定快照或当前局面分支。队列、弹丸、目标、玩家记忆和随机流随局面复制。`events` 为裁判事件，`checksum()` 对状态、规则与随机流取摘要。未实现原生录像、任意 PER 解释或逐帧兼容。
- `sandbox` 在时间窗内保留局面。`last_standing` 按存活对象判断剩余阵营。`conquest` 按可存活的机动单位或已建成生产建筑判断。最后一轮伤害同时结算。超时单列，禁止把分数领先记成获胜。

## 内核验收

```powershell
py -3.11 -m unittest discover -s sim/tests -v
```

| 编号 | 可复核的对照 | 证据 |
|---|---|---|
| SIM-02 | 隐藏增兵与无增兵的首个视图一致，重新看见空地会清记忆。弹丸在空中时分支，重复执行事件与终态一致，换令不污染原分支。颠倒输入次序仍同拍互杀 | [世界测试](tests/test_world.py) |
| SIM-08 | 同种子只改变未见房屋、隐藏生产或已离开视野的资源，比较可见编号、动作和初步移动。另测封岸、跨岸近战、建筑重叠与畸形输入 | [成对观察测试](tests/test_information.py) |
| SIM-03 | 陆海边界、绕墙、交付前不可花费、滞留货物、停工复工、损失、生产占用、取消、科研与船运。检查库存、人口、队列及携带量守恒 | [时钟与守恒测试](tests/test_economy.py) |

接单到动作跨越离散步长。移动采用格上 A* 和连续位置的软避碰，碰撞体可能短时重叠。弹丸在本步移动后记录释放时的瞄准点，经过 N 个后续步长再结算，飞行过程中不跟踪目标。射击资格按本步移动前的位置确定。未模拟完整弹道。驻军射击按固定额外弹数近似。采集按定点工作量推进，资源交付后才能使用。研究的属性变化与升级只影响己方。不存在隐含的敌人命令、强制行动结果或训练时作弊收入。
