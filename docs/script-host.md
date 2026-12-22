# 离线检查 PER 和 XS

这个入口直接读取使用者有权使用的本地脚本。仓库只包含解释器和自写的微型测试。旧的 `sim.per.Controller` 保持原有行为。通过加载或单次扫描还不能证明脚本在模拟器中达到实机水平。

## 复现

在仓库根目录使用 Python 3.11 或以上版本和标准库。把 `PACKAGE` 换成本地目录或 ZIP。第二个路径是包内入口。两个根目录分别用于定位 `load` 和 `include`，都相对于包根。重复传入 `--define` 显式指定场景条件。ZIP 可用 `--sha256` 固定整个输入。

```sh
python -B -E -S -m unittest discover -s sim/tests -p "test_host*.py"
python -B -E -S -m sim.per.host inspect PACKAGE ai/start.per --per-root ai --xs-root xs --define DE-AVAILABLE --define DIFFICULTY-EXTREME
python -B -E -S -m sim.per.host isolated PACKAGE ai/start.per --per-root ai --xs-root xs --define DE-AVAILABLE --define DIFFICULTY-EXTREME
```

- `inspect` 展开活动分支和依赖，报告摘要、操作频数、重定义次数、未绑定的操作和未解析的 XS 调用。规则编号从 0 开始，文件行号从 1 开始。它检查指令名、用途和部分参数数量，无法证明参数取值、执行顺序和引擎行为相同。
- `isolated` 在游戏时间 0 执行寄存器、时钟和 XS。遇到外部服务、无效地址、无限跳转或未知操作时返回非零并定位首个失败点。加载器拒绝依赖逃逸、大小写重名、路径循环、损坏的条件分支和超过预算的输入。ZIP 只读取内存，不解压。

## 接入模拟器

使用 `probe` 固定一席执行脚本。其他席位只保留开局对象和模拟器默认反应，没有对手策略。这是功能检查，输出始终标记 `training_eligible=false`。不存训练轨迹、不产生胜负结论。下例的 `PACKAGE` 可换为本机游戏的 `resources/_common`。使用自己的模组时调整包内路径。

```sh
python -B -E -S -m sim.per.host probe PACKAGE drs/gamedata_x2/PromiDE.per2 --per-root ai --xs-root xs --define DE-AVAILABLE --define DIFFICULTY-EXTREME --define ARABIA-MAP --define LOW-RESOURCES-START --define DARK-AGE-START --define RANDOM-MAP --define BRITON-CIV --define TINY-MAP --define POPULATION-CAP-100 --define CONQUEST --cap 100 --civ briton --seat 1 --teams 1,2 --seed 11 --seconds 32 --every 2 --allow-approximate --auto-gather
```

默认遇到近似服务会停止。上面显式打开了两个诊断选项。

- `--allow-approximate` 允许已命名的近似操作，逐项写入 `approximations`。没有处理器的指令仍会中止扫描，报告保留之前的进度和首个失败点。严格模式只说明没有命中已知的近似路径，尚不代表实机等价。
- `--auto-gather` 启用现有模拟器的工人分配辅助，优先遵循脚本的资源比例。辅助产生的指令有 `helper/` 前缀。脚本没有发出生产指令时，模拟器不会替它选择兵种或造兵。
- `--teams 1,1,2 --seat 3` 可校验非对称席位。控制器按模拟器玩家 ID 与 PER 玩家号的双向映射读写。只有本席 `View`、公开地形和开局元数据进入脚本。选择和分组使用本席编号，敌军离开视野后不能用旧编号下达攻击。私有信息缺失会保留未知值或限制在可见目标，不会读取裁判对象。
- `--every` 的单位是模拟器 tick。默认每秒 2 tick。0 秒也会做一次初始扫描。报告的 `blocked` 是发令前拦截，`rejected` 是引擎拒单，`accepted` 是接单，`completed` 才是完工。检查重复性时同时比较配置、输入摘要、命令和完成事件。
- `--civ` 指定 PER 可见的文明标签。它不会改变生产成本。`--rules` 选择实际模拟器规则，`--faction` 选择规则内生效的文明，`--catalog` 可绑定与规则摘要一致的外部 `sim.catalog.index.v1`。参考规则下的英国标签不产生英国文明加成。阿拉伯标签不改变模拟器的开阔地形生成器。
- Python 侧可用 `sim.per.host.read_package` 和 `sim.per.host_controller.for_match` 给每席提供独立控制器。直接传入 `world.observe(seat)`，再将各席指令一起交给 `world.issue`。不要把裁判对象传给脚本。`inspect --world` 只核对操作入口，报告中一个名字被识别仍可能遇到不支持的参数。

### 区分发令、在途和入库

可用 `--book` 加载 `sim.openings.v1` 的开局和系统配置。它必须与选定规则兼容。两边共用同一份开局，控制器只收到允许公开的部分。Python 入口为 `probe(..., book=...)`。

`sim.per.probe.v2` 报告开局摘要、模块名、每次扫描前村民和渔船等采集单位的动作累计次数、交付次数和本席资源账本。累计次数的单位是“工人 × 扫描”，不要直接当成秒数。资源向量按食物、木材、黄金、石料排列。采到手的量、交到仓库的量和扣除生产费用后的结余分别读取，超时仍在队列里的单位不计完工。早期报告保留原运行时版本，在新版本上重跑会有变化。

- 资源的最后可见时刻与农田归属分开处理。直接搜索要求当前可见，记忆中的点不能用作实时对象。指定 `harvest` 采集来源后，果丛、畜群和可分类的猎物使用各自的对象类别。普通 `hunt` 无法区分鹿和野猪。没有来源的通用食物点沿用参考规则的果丛映射。未启用可控牲畜时，畜群仍是公共食物点。
- `up-drop-resources` 要求工人实际走到匹配的交付建筑。原有采集任务可在交付后继续。自动分配只接管空闲工人和由它自己安排的任务。检查脚本主动采集时必须排除 `helper/`。资源交付账本汇总本席全部来源，不按指令来源划分。
- `action-delete` 在模拟器内部通过取消地基或移除己方已完成对象处理。前者要求施工模块，后者在同批指令校验后结算。弃权需要终局模块。它们不影响本机文件、游戏和其他应用。
- 对象状态和列表筛选分别应用。`up-target-point` 可按战略数 292 使用格中心或百分之一格，其他调整模式仍有近似。精确目标坐标与普通格坐标不能混用。

### 可控牲畜与派工时机

开局文件可在现有 `systems.harvest` 旁增加 `"livestock": {"source": "herd", "speed": 0.7, "capture_radius": 7}`。这两项参数是实验输入，没有实机标定。用 `site_sources` 标明对应食物点。每个匹配的非阻挡陆地食物点代表一只可控动物，食物总量、采集速度、准备和腐败仍由采集系统管理。一大群压成一个点时只能控制一个目标。需要多只时请在场景里设置多个独立食物点。

- 各席使用 `LivestockView.livestock` 中的负资源编号，观察当前控制方和存活状态。只有控制方能看到移动终点和使用 `move`、`idle`。出生位置相近时按距离、视野和现有归属判定。争夺时双方等距不会按编号挑一方。其他玩家失去视野后不能继续读取其位置或令工人跟踪。
- 采集开始后停止移动，状态从 2 变为 5，原目标编号仍有效。未模拟独立受伤、倒地动画、牲畜侦察范围或所有种类的动物。对象字段 32 按本席可见的工作指令统计指向目标的工人数，不展开引擎内部子任务，也不读取敌方私有指令。
- `--auto-gather --every 2 --between-scans` 允许在两次脚本扫描之间为新空闲的工人派工。必须至少有一项上次生效的正采集比例。没有显式比例、全零、带货、已有命令、同一 tick 重复扫描等情形不能通过此入口接管。它不会代替脚本训练单位、升级或造建筑。关闭 `--between-scans` 保留仅在扫描末分配的对照。
- `manager/gather` 是扫描间的分配，`helper/gather` 是扫描末的分配，`gather` 才是脚本直接请求。三者各自计数。报告中的 `livestock_orders` 是已接单命令的子集，`livestock_prepared` 是本席实际开始准备的目标数量。`harvest_drawn_by_source` 统计按来源从资源点取走的原料，特殊产率转换和在途货物会使它与入库量不同。
- 开启上述模块不会把近似服务升级为实机等价。核对原包时固定脚本、种子和初始库存，分别测试两个开关，检查脚本发令、采集和实际入库。默认均关闭。

### 多席同局及可复现恢复

`sim.per.host_match.ScriptMatch` 直接使用现有 `sim.session.Session`，按席位在加载前生成条件。每席有独立的 PER 寄存器、定时器、XS 全局变量和随机状态。必须明确指定所有脚本、人工输入和留空席位，不会自动切换到内置策略。所有活跃席位基于同一时刻的各自视图提交命令。如某席解析、扫描、参数校验或引擎结算失败，整步保持原样。使用者提供自己有权使用的输入，模拟器不包含教师脚本。

以下例子在两个真人席位组队对一个脚本的场景下提交两组空命令，模拟人工输入的接口。换成实际输入时只用各自 `observe` 得到的对象编号。将 `cfg` 换成四席队伍表、提供对应的四份 `Package` 并去掉 `humans`，即可用 `run(until_tick)` 推进无人值守的检查。

```python
from sim.match import Match
from sim.per import host_restart
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.sources import MappingSource

source = MappingSource({"demo.per": b"(defrule (true) => (train villager) (disable-self))"})
cfg = Match(teams=(1, 1, 2), limit_s=90)
root = ScriptMatch(cfg, {3: Package(source, "demo.per")}, humans=(1, 2),
                   seed=11, schedule=Schedule(every=2))
game = root.fork()
while game.turn.tick < 54:
    game.step({k: [] for k in game.required})
assert game.report()["scripts"]["3"]["completed"]["trained/villager"] == 1
copy = host_restart.loads(root, host_restart.dumps(game))
assert copy.report() == game.report()
```

- `Package` 接受本机的 `Directory`、固定摘要的 `Archive` 或内存输入。每席可单独提供 `defines`、`per_root`、`xs_root` 和文明。地图与难度条件须与目标场景匹配，条件标签不会替换地形生成器。`numbers` 映射脚本玩家号到模拟器席位。用 `idle` 显式保留无策略的对照席。
- 调度以 tick 计。使用 `schedules={2: Schedule(every=3)}` 可给第 2 席单独设置频率。`step` 推进到最近的扫描或派工时刻，允许指定更短的步长。每步区间左闭右开，2 Hz 下从 0 走到第 120 tick、每 2 tick 扫描一次时共扫描 60 次。单席 `probe` 还会在终点扫描一次。两者不可直接比较订单数。
- `frame(k)` 是本席的最新观察、命令和回执，`report()` 仅供裁判检查。报告把脚本、辅助派工与牲畜移动分开统计。只要开启已命名的近似服务，就要同时检查 `approximation_tags`、`blocked` 与 `rejected`。超时只记录为未决。
- `fork()` 在内存中分叉，继续运行时不重做前缀。`host_restart.save(game, path)` 创建一个本地文件并返回摘要，已有同名文件会拒绝写入。传给 `host_restart.load(root, path, expected=摘要)` 的 `root` 必须是使用相同可信输入构造的全新会话。恢复包只包含输入摘要、外部人工席的命令、步长与校验信息，不会自行打开脚本路径。恢复要从开局重新执行并对照世界、各席内部状态和命令摘要，耗时随前缀增长。它不能代替生产用的低延迟进程快照。人工席的操作属于私有数据，默认不落盘。
- 目前对手科技受益标志缺失时，严格模式停止，诊断模式记录标签并给出保守的 0。本席显式攻击同一可见目标的时长按采样时刻近似，目标变更和失去视野后清空。不能从这些值判断真实引擎的自动攻击时序。

### 较长开局的核验方法

用本地规则和脚本跑固定时窗。先观察同一脚本在不同开局中的行动，再从本席视图、命令回执和裁判账本交叉检查。使用了近似服务的结果仍不适合训练。参照 [AIREF](https://airef.github.io/) 的命令与参数表和 [UserPatch 说明](https://airef.github.io/tables/up-patch-notes.html)，DE 的边界行为需要另外核对。

| 现象 | 检查位置 | 目前保留的限制 |
| --- | --- | --- |
| 反复请求建房 | `can-build` 检查规则与可支配资源，`up-can-build-line` 另验指定地块。对工人暂时看不到的合法单点，先发 `approach/move`，到场复查才发 `approach/build` | 只处理单地基。路程期限和无人时的调度不等同原生建筑管理器。改派、阻塞、预算不足会释放预留。只有引擎接单才实际扣费 |
| 工人放弃施工 | 字段 72 由本席工人实际任务和已知资源来源推导，区分建筑工、牧羊人、伐木工等。已采集的货物跟随工人 | 未知食物来源和交付途中身份有近似标记。无法查询敌军职业或装填计时器 |
| 反复拆建 | 检查 `up-get-point`、`up-set-precise-target-point` 与过滤距离。未限界点保留传入整数，字段 80 把它解读为百分之一格 | 普通距离过滤使用未缩放的搜索中心，标记 `point:unchecked-search-center`。负边界只用于虚拟点计算。实际移动仍校验地图 |
| 侦察与视野 | `scout/move` 和 `scout/idle` 区别于直接移动，保留每席独立目标。只依据可见或记住的建筑，优先专职侦察兵。陆地重置不打断水上任务 | 仅模拟显式请求，编组、镜像和路线有近似。空选区、无合适单位、无路径要分开看 |
| 卸载与集结 | `action-gather` 配置实际生产者集结点，坐标对 (-1,-1) 可在无偏移时清除。单个乘客可通过 `Order(carrier, "unload", target=passenger)` 下车 | 以单个 -1 代替坐标对需近似开关。远处建筑出口按方向投影，船只不投影。一次选中同船的部分多名乘客时一次仅卸一人并报告限制 |

`sim.catalog.index.v1` 的对象记录可选填本机规则中的整数 `class_id`。显式类别优先于从建筑或升级线推断的类别。集合 991 仅匹配本机规则中存在的长矛兵系列成员，不生成额外生产对象。

`report()["scripts"][seat]["denied_requests"]` 最多列出 32 种高频生产失败组合，按命令、对象、原因、次数排列。完整原因计数在 `blocked`。引擎回执中的 `rejected`、已接受指令 `accepted` 和完工 `completed` 分开。初始对象和后续拆除会让在场存量与累计完工数不同。

在场景中可选用 [到达判定](../sim/arrival.py) 的 `{"arrival":{"crowding_radii":3,"building_edge":true}}`。两项默认关闭。前者容许被己方同介质单位占据的目的地在近距离完成移动，后者把进入己方实体建筑的移动改为抵达可达的相邻格。两个计数可以重叠。该模块不改变采集、攻击、卸载距离。比例 3 是实验选值，尚未校准。

### 用席位表生成编译条件

建议传入 `--roster`，按场景生成与全局人数、队伍人数、盟友、敌人、真人席位、玩家编号、时代、人口上限和文明有关的条件。推导规则参考 [AIREF 编译条件表](https://airef.github.io/tables/load-if.html)。当前没有穷举地图、资源和胜利条件。用 `--define` 补充已知值。示例使用 1v1 的第 1 席，生成 16 项显式及自动条件。

```sh
python -B -E -S -m sim.per.host probe PACKAGE drs/gamedata_x2/PromiDE.per2 --per-root ai --xs-root xs --roster --define DIFFICULTY-EXTREME --define ARABIA-MAP --define LOW-RESOURCES-START --define RANDOM-MAP --define TINY-MAP --define CONQUEST --cap 100 --civ briton --seat 1 --teams 1,2 --seed 11 --seconds 32 --every 2 --allow-approximate --auto-gather
```

改用 `--teams 1,1,2 --humans 1,2 --seat 3` 可检查两个真人组队对一名 AI 的加载分支。真人标记不会提供操作。Python 可调用 `sim.per.host_scenario.load_for_match` 绑定同一份 `Match`。模拟器换出生点用 `reverse`。更换席位、队伍、真人身份或文明时请重新展开。接口会拒绝与公开场景冲突的已知条件。没有提供文明时，模拟器不会为对手猜测文明。

在相同的 32 秒基准下，完整席位条件得到以下结果。旧版十条件检查保留在下一节供对照。

| 脚本 | 活动规则 | 扫描 | XS 调用 | 首个村民 | 首座房屋 | 代分配采集 | 引擎拒单 | 发令前拦截 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AB-Core | 8715 | 33 | 0 | 25 | 27 | 19 | 0 | 21 |
| AB-NetK | 9254 | 33 | 42 | 25 | 27 | 19 | 0 | 21 |
| Immortal 镜像 | 9736 | 33 | 0 | 25 | 26 | 15 | 0 | 94 |
| PromiDE | 6525 | 33 | 2 | 25 | 15 | 6 | 0 | 25 |
| Rehoboam 用户包 | 8610 | 33 | 0 | 25 | 未完成 | 0 | 0 | 42 |

五套样本都依赖近似模式。Rehoboam 主动把四类资源的分配比重设为 0。它的 42 次拦截中有 39 次选区为空。此时实测仅接到一次村民训练和六次移动，尚未验证其采集管理。不要在全零时启用另一套经济策略来掩盖这个差异。

旧脚本可能按编号逐个探测数万个对象。默认只在可证明连续未命中、比较结果稳定、计数不会溢出且扫描预算足够时合并检查，保留逻辑步数、规则触发序列与操作次数。单步调试和无法证明的分支走原始执行路径。传入 `--no-batch` 可做对照。五份报告的命令与事件摘要、拦截、资源、完工、步数和退出状态均与逐条执行一致。此处没有验证游戏的实际帧率。

### 历史对照，十个条件下的 32 秒开局检查

在上述十个条件下使用内置参考规则，场景为开阔地、人口上限 100、两个不同队伍，种子 11。每秒扫描一次，包含 0 秒和 32 秒。下表记录允许近似和代分配采集时的本地一次检查。时间单位为模拟秒。脚本版本见下方固定样本。

| 脚本 | 活动规则 | 完成扫描 | XS 调用 | 首个村民 | 首座房屋 | 代分配采集 | 引擎拒单 | 发令前拦截 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AB-Core | 8715 | 33 | 0 | 25 | 27 | 19 | 0 | 21 |
| AB-NetK | 9254 | 33 | 42 | 25 | 27 | 19 | 0 | 21 |
| Immortal 镜像 | 9736 | 33 | 0 | 25 | 26 | 15 | 0 | 94 |
| PromiDE | 6543 | 33 | 2 | 25 | 15 | 6 | 0 | 25 |

Core 和 K 的开局命令摘要一致。XS 调用次数包含诊断函数，无法据此断言神经网络改变了命令。官方脚本此次有两次 XS 数组默认读取。四份输入均有目录缺项、管理器近似和观测局限。Rehoboam 样本在初始扫描中重复执行第 2267–2271 条，耗尽预算后退出。它没有被计为成功。这个探针特意保留了配置不全的负例。后续单变量复核补入 `UP-1-PLAYER-TEAM` 后越过该循环，进入牧羊优先级判断。团队人数会影响活动分支，不能把这个遗漏归咎于教师本身。

合成用例另以严格模式验证看到三名掷矛手、XS 回执、指定靶场、扣费、排队和产出。两名目标、旧视野、错误回执、人口封顶、粮木不足、队列占用均有反例。测试内选择掷矛手只是一个明确可核对的信号，不能推断任何原包会这样转兵。

## 执行边界

定位某一段决策时，可在已准备好调用方寄存器和本席视野的情况下用 `machine.scan(ms, service, pc=entry, until=return_pc)`。解释器在下一次抵达指定地址时停止，返回地址自身的规则不执行。允许向前面的规则返回。没有抵达就超出预算、出错或走到脚本末尾时，整次寄存器写入回滚。此模式关闭循环合并，避免跨过观测点。提交模拟器订单仍须由调用方完成。片段检查只能说明在给定输入下如何执行，无法说明完整脚本会自然地产生这些输入。

每席一台 `Machine`，只共享不可变的展开结果。一个扫描内的条件副作用对后续指令可见。出错时整次扫描丢弃，之前成功扫描的状态仍保留。固定种子供本地复核。时钟调度、取整、随机序列、相对跳转和常量重定义仍需用实机脚本逐项标定。当前同名常量以最后一次活动定义为准。未写目标寄存器读作 -1，战略数默认为 0。`up-get-timer` 返回触发时刻的绝对毫秒值。当前 `up-get-precise-time` 用模拟时钟代替主机时钟，无法重现依赖单次扫描耗时的分支。

接入层支持本席资源、时代、人口、对象和队列查询，搜索游标、控制组、点运算、直接移动与攻击，采集、建造、训练、研究和撤销队首。未匹配的对象或科技不会被替换成相近单位。已知偏差包括原生战略管理器、特殊胜利与聊天事件、自动侦察、跨席资源和威胁、建筑布局、投射物与姿态、组内多个目标分派和异步反馈。诊断模式保留除零前的值，对越界战略号隔离存储，对疑似颠倒的点参数按相反顺序尝试，以上均未得到实机确认。默认严格模式拒绝这些处理。

XS 支持基础类型、函数、选择、循环、数值运算、整型数组和同步寄存器接口。没有系统调用、网络或任意文件读写入口。越界数组读取计入 `default_reads`，非法写入会中止。诊断记录保存在限长的席位私有内存。未知函数、跨席切换和执行预算耗尽都会报错。运行不可信的大型输入时仍应使用独立进程和操作系统资源限制。

## 固定本机样本

使用 DE、极限、阿拉伯、低资源、黑暗时代、随机地图、英国、微型地图八个条件，未额外传入胜利条件。这是显式探针输入，实机可能启用其他分支。

| 本机样本 | 展开规则 | 依赖含入口 | XS 函数 | 仅寄存器扫描首次需要外部服务 |
| --- | ---: | ---: | ---: | --- |
| AB-Core 0.6.0 | 8715 | 1 | 0 | 3628 up-add-point |
| AB-NetK 0.7.5 | 9254 | 2 | 15 | 3628 up-add-point |
| Immortal v0.10f 镜像 | 9736 | 1 | 0 | 3573 up-add-point |
| Rehoboam 1.80k 包 | 8872 | 1 | 0 | 0 current-age |
| 本机官方 PromiDE | 6544 | 26 | 6 | 10 up-set-target-point |

Immortal 仅核对镜像摘要。Rehoboam 包内头部标记 1.80f，与包名有差异。两者都不代表经过作者认证。未随模拟器分发脚本。

命令行为参考 [AI Scripting Reference](https://airef.github.io/)、[官方 87863 更新](https://www.ageofempires.com/news/age-of-empires-ii-definitive-edition-update-87863/) 和 [XS 入门](https://ugc.aoe2.rocks/general/xs/beginner/)。表中数字来自本机输入，不能作为对战结果或训练标签。
