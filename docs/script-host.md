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
