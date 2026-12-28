# 从本机地图开一场 AI 对照局

[查看真实样本、同图换边与恢复的分版本验证报告](maps-validation.md)

在 Studio 打开 **常规对局 → 本机地图库**。选一份自己有权使用的 DE 录像或无剧情的固定场景，点 **导入并预览**。导入只在本机进行。先看地形、资源、出生点、队伍和差异清单，再确认诊断用途，点 **使用这张地图**。

- 打开地图库时可以直接导入文件。即使目录读取较晚结束，新导入的地图仍排在前面，重复导入同一指纹只显示一次。
- 已导入多张地图时，可用文件名、种子、构建号或至少 6 位指纹前缀搜索。空格分隔多个条件。格式、席位数、开局状态可以组合筛选。「可开诊断局」表示地图没有阻塞项，仍需选择相容的文明和 AI。当前地图不在结果中时，原预览和开局按钮都隐藏。选择新地图或清除筛选后，需重新确认诊断用途。
- 在可开局的预览中展开 **比较各席可达资源**。选择木材、浆果、黄金或石料，比较开局村民数量、15 格内总量、可达量、受阻量与全图最近可达点。页内手动展开才加载，演练期间拒绝查询。尚无村民时将显示无法测量。
- 原始席位数、已识别文明、时代、库存、人口上限和外交随地图固定。未识别文明和 RMS 开局需逐席明确选择文明。没有城镇中心时拒绝启动，不补资源或工人。
- 看预览中的每席开局村民数。可以启动但没有村民的席位会出现提示。四项库存都是 0 时，检查地图是否原本依赖剧情发放资源。有库存时，检查城镇中心是否允许训练村民、所选 AI 是否会从零村民开局。提示不修改库存，也不会帮 AI 下达生产命令。
- 设置两个控制器，记下对局种子与时限，开始第一场，暂停并保存。返回配置，点 **交换 AI** 再开一场。交换控制器、策略和难度，保留地图、位置、队伍、颜色、文明和初始库存。多席可指定任意两席。若脚本不支持目标席位的文明，需另选兼容的 AI。
- **水平镜像地图** 会左右翻转整个世界。比较同图换边时保持该选项不变。**对局种子** 控制模拟随机流。RMS 的**地图种子**在导入时使用，之后换 AI 不会重新生成。
- 本机回放库可查看历史。真正重推需要选择一个现存的精确恢复点，保留同名 `.json.gz` 和 `.points`，以及相同地图、模拟器、地图模块、转换档和脚本。升级后请保留原工作树和数据目录。
- 所有导入和诊断局均为 `trainingEligible=false`。禁止用于正式训练、写回冻结研究或补入采集分片。请不要把本机地图、原始录像、脚本依赖、转换档、缓存和恢复点加入 Git 或发到外部。

## 准备

地图支持是可选功能。核心模拟器无需引入这些第三方库。在当前地图分支的项目根目录运行 PowerShell，使用独立 Python 环境、数据目录和系统分配的端口。示例路径应按本机替换。Python 需 3.11 以上，实际验证使用 3.12。

```powershell
$lab = Join-Path $env:LOCALAPPDATA 'AOE2Sim\maps-test'
py -3.12 -m venv "$lab\venv"
$py = Join-Path $lab 'venv\Scripts\python.exe'
& $py -m pip install ".[studio,maps]"
$env:AOE2_PROFILE_DIR = 'D:\AOE2_sim\data\profiles'
$env:AOE2_DATA_DIR = Join-Path $lab 'diagnostic'
& $py -m sim.studio --port 0 --no-browser
```

打开终端打印的 `http://127.0.0.1:端口/`。如需外部控制器，可通过 **外部 AI** 安装受信任的本机包，也可在启动前设置 `$env:AOE2_STUDIO_AI` 指向原有的受信任清单。CLI 同样读取指定数据目录里的 Studio AI 包。使用 `--builtin-only` 可跳过全部外部包。转换档路径指向 `live-v1` 的父目录。详见 [Studio 配置](studio.md)。

## 在有游戏的电脑上准备对照

只需要 Windows PowerShell 和仓库里的 [Find-AoeMaps.ps1](../tools/Find-AoeMaps.ps1) 就可以清点，无需先安装解析器。默认扫描用户游戏目录、Steam 库和工坊目录。Microsoft Store 或自定义路径可传 `-Root`。默认仅记录文件名、大小、时间。只有 `-Sample` 明确列出的文件才会复制和比对 SHA-256。脚本跳过目录链接，不解包，不联网，不启动游戏。

```powershell
.\tools\Find-AoeMaps.ps1
.\tools\Find-AoeMaps.ps1 -Root 'D:\My DE maps'
.\tools\Find-AoeMaps.ps1 -Sample 'D:\Private\fixed.aoe2scenario','D:\Private\start.aoe2record'
```

输出在 `%LOCALAPPDATA%\AOE2Sim\map-audit\时间戳-随机码\`。清单可能含账号目录名，务必留在本机。`-Build` 仅登记实际看到的版本号，不能证明样本版本。清点也会列出部分当前不支持的旧格式、压缩包和候选依赖。RMS 对照使用原文件及原来的依赖名称，保留相对层级。

建议先在原版编辑器里保存一张无触发器、两方互敌、有城镇中心、村民、资源和高程的自有固定地图，另存一份刚开始就退出的非续存录像。再用相同 RMS 和依赖，分别录制多个地图种子、尺寸、队伍和人数。记录当前构建号、游戏设置、模组版本、地图名称及来源。RMS 和录像必须由持有人在本机配对。无法取得相同版本 RMS 时，录像仍可单独用于固定布局测试。

即使家里暂时没有转换档，也能用已安装 `[maps]` 的环境单独核验。下面的命令在仓库根目录运行，只读文件，输出不含账号和地图坐标的汇总。仅传一个文件可检查构建号、种子、尺寸、活动席位、对象总数、资源储量和地形指纹。

```powershell
& $py -m tools.check_aoe_maps 'D:\Private\fixed.aoe2scenario' 'D:\Private\start.aoe2record'
```

`onlyFirstById` 和 `onlySecondById` 按原阵营、原对象编号与精确坐标比较，录像的建筑子部件、装饰物也会进入差异。配对时 `editorQuantityCheck` 只检查两边同位置、同编号且唯一的资源对象，列出编辑器估计量与实录量的差异。没有对应物、存在重叠或没有实测数量都不能判定一致。这份摘要不能证明两份文件来自同一地图脚本。

编辑器文件中的附加地形和主地形分开记录。清点中的 `terrainLayerCounts` 按附加层编号计格，`terrainLayersChanged` 比较同尺寸场景的附加层。录像读取器不提供这个字段，缺少任一侧或尺寸不同会返回 `null`。只有同尺寸、双方都有记录且逐格相同，差异才为 0。

## 为固定场景配对录像储量

`.aoe2scenario` 常不记录资源数量。单独导入时，地图库会标记默认估量的类型和次数，未知量会阻止开局。若持有同一场景新开的、可供诊断的原版录像，可让它只提供初始储量。

1. 先导入 `.aoe2record`，核对构建号、来源和差异。被拦截的录像不能用作储量来源。
2. 再选择 `.aoe2scenario`，在「场景储量」中选定匹配的录像，点击「导入并预览」。每次选择文件默认都不配对。
3. 查看「储量取自录像」的录像指纹前缀、逐点配对总数和差异数。新条目和原场景分开保留。选用新条目后仍须检查开局限制并确认仅供诊断。

```powershell
$record = & $py -B -X utf8 -m sim.maps import 'D:\Private\start.aoe2record' | ConvertFrom-Json
if (!$record -or $record.blocked) { throw '录像未导入或开局被拦截' }
$paired = & $py -B -X utf8 -m sim.maps import 'D:\Private\fixed.aoe2scenario' --amounts-from $record.id | ConvertFrom-Json
if (!$paired -or !$paired.source.resourceRecord) { throw '没有成功配对' }
$paired.source.resourceRecord | ConvertTo-Json -Depth 6
$paired.issues | Format-Table level,code,count,message
& $py -B -X utf8 -m sim.maps metrics $paired.id --reference $record.id
```

[配对实现](../sim/maps/quantities.py)核对宽高、每格主地形编号和高程、活动席位编号、城镇中心的位置和归属、所有已识别资源的位置、对象类别及归属。不同文件中的实例编号可以不同。配对存在歧义、仅一侧有资源、原始录像和投影储量不同、类型不符、无有效正整数储量或主地形不符时，中止导入。含触发器或外部 XS 的场景不配对。不会用估量补足失败的部分。

`source.resourceRecord` 记录来源地图指纹、录像文件 SHA-256、版本、构建号、匹配点数和按对象类型分组的估量差异。配对后的地图自含储量，仅沿用场景的单位、席位、文明、库存、地形和其他设置。录像不提供编辑器附加层信息，配对成功也不能证明模组效果、文明规则或版本相同。其他阻塞项仍生效。只有 `blocked=false` 的条目可用于后续诊断。

## 命令行

`--profiles`、`--data-dir`、`--ai-config` 和 `--builtin-only` 写在子命令之前。以下命令沿用前文环境变量。用本机路径和 AI 注册键替换示例。

```powershell
& $py -m sim.maps scan 'D:\Private'
$m = & $py -m sim.maps import 'D:\Private\start.aoe2record' | ConvertFrom-Json
$m | Select-Object id, blocked, slots, counts, supply
$m.issues | Format-Table level, code, count, message
& $py -m sim.maps list
& $py -m sim.maps preview $m.id
& $py -m sim.maps metrics $m.id
```

`import` 成功表示有诊断结果。始终查看 `blocked`。为真时即使有预览也不能启动。未能生成的 RMS 返回 `preview=null`。已保存的地图可用 `inspect ID` 重看差异。相同内容去重，原始文件摘要、转换规则和结果共同决定完整地图指纹。

```powershell
$first = & $py -m sim.maps play $m.id --ai immortal,builtin --ticks 240 --checkpoint 120 --save --ack-diagnostic | ConvertFrom-Json
$other = & $py -m sim.maps play $m.id --ai immortal,builtin --swap --ticks 240 --save --ack-diagnostic | ConvertFrom-Json
$again = & $py -m sim.maps resume $first.replay --from-tick 120 --ticks 120 --ack-diagnostic | ConvertFrom-Json
$first.initial -eq $other.initial
$first.checksum -eq $again.checksum
$first.state -eq $again.state
$first.orderedEvents -eq $again.orderedEvents
$first.players | ConvertTo-Json -Depth 8
```

每模拟秒 2 拍。`--ticks` 表示新增拍数，`--checkpoint`、`--from-tick` 是绝对拍。获胜或超时可能提前停止，以 `outcome` 和 `tick` 为准。控制器报错终止运行，未替换策略。`eventsAfterTick` 标出哈希比较的共同起点，`orderedEvents` 覆盖该点后每拍的有序事件和空拍。`state` 还含控制器状态。`eventCountsByTick` 则覆盖本次调用的完整区间，区间不同不可直接比。移动距离以相邻采样坐标累计，含出入驻军等位置变化的可能影响。请同时核对累计 `totals.collected`、`totals.delivered`、`stock`、命令拒绝和 PER 近似调用次数。未指定 AI 时使用内置 AI。多席举例 `--swap 1,3`，未定文明举例 `--civs celts,ethiopians`。

`initialView` 表示这次命令开始时的可见信息。恢复时取恢复点的视野。`allied` 仅计入可见的其他友军对象，`enemies` 仅计入敌方。每位玩家的 `interval` 只统计本次运行区间。它分开报告脚本近似调用、在脚本控制器内被拦下的尝试、提交到世界后被拒绝的指令，以及各自首次出现的拍数和原因。缺少预算、尚未到达时代等普通策略条件也可导致控制器拦截，不能都归为未实现指令。外层的 `orders`、`rejected`、`approximateCalls` 和资源账本仍从对局原始起点累加。

在 `players.<席号>.interval` 里区分请求、路程和实际入账，尤其是离基地较远的猎物。

| 字段 | 含义 |
| --- | --- |
| `acceptedByVerb` | 按动作统计世界接受的命令，没出现的键为 0。`drop` 是回仓请求，空手、无交付建筑等拒绝另计 |
| `dropsAlreadyReturning` | 接受 `drop` 时，该单位在本拍开始前已经处于返程状态的次数。可能由先前指令、载满或资源枯竭触发 |
| `deliveryEvents` | 按食物、木材、黄金、石料的英文键统计实际交付笔数。计入自动返程，与请求数没有一对一关系 |
| `delivered` | 本段实际交付量，顺序见 `resourceOrder`。按事件求和后逐项核对该席累计交付的增量，遇到不一致停止 |
| `firstDelivery`、`lastDeliveryTick` | 本段首笔的绝对拍、资源和数量，以及末笔的绝对拍，尚未送回时为 `null` |
| `boardRejections`、`firstBoardRejection` | 区间内 `board` 被世界拒绝的次数和首例，包括拍数、原因及可识别的己方单位。目标的 `buildersNeeded` 和 `capacityUsed` 是本拍开始时的剩余施工量、已用驻留位。外方或不存在的对象省略，不能仅凭 `cannot_board` 判断是满员 |
| `blocked.events`、`blocked.byKind` | 本席受阻事件数和按单位类型统计的次数。一次受阻可持续多拍，反复派令也可重复触发。不能据此计算停工时长或受阻人数 |
| `blocked.byDestination` | 按该拍采样时本席的地图记忆归类。`knownTree` 是已知树格，`unexplored` 是尚未探索，`exploredOther` 是其它已探索格，`unavailable` 是缺失或越界。描述目的地，不能证明阻挡物在目的地 |
| `blocked.byOrder` | 每次受阻归入一类。`newMove` 表示本步刚收到移动命令，`samePointRetry` 表示没有收到新任务，拍初移动已受阻且无剩余路径，本次又在原目标坐标受阻。其它情况（包括目标不可用）归入 `other`。姿态设置不替代移动任务。仅统计出现过的类别，空项计零 |
| `blocked.sharedMove` | 只看前两类。同席同拍，移动目的地坐标完全相同且确有至少两个不同单位受阻时，计为一组。`events` 为这些组内的受阻事件数，`groups` 为组数，`maxActors` 为一组内最多有多少个不同单位。重试会重复计入，不能据此推断编队、屏幕上的人数或彼此阻挡 |
| `blocked.returning`、`blocked.first` | 前一拍结束时已在返程的受阻次数，以及首个受阻事件的拍、类型、目标类别与此前的返程标记。事件与同一拍的转化、死亡按拍初归属统计 |
| `forestMoves` | PER 在本段针对树格集结、林缘落脚、停滞和绕行的近似调用次数。计数不能替代世界回执 |

检查具体一席可以用 `$first.players.'1'.interval | ConvertTo-Json -Depth 6`。恢复局的 `interval` 从指定恢复点重新计数，和连续局比较请看累计的 `totals`。本段数据只做裁判端诊断，不进入脚本视野和回放。

顶层 `unassignedBlocks` 记录本段无法按拍初状态归属的受阻次数。各席加未归属的合计须等于本段世界受阻增量。顶层 `checkedBlocks` 仅统计 `eventsAfterTick` 之后的事件，以便从指定点重推时比较同一时间段。它不含目标坐标，也不作为 AI 输入。旧回放请用对应的程序及原数据目录。

`sim.maps play` 和 `resume` 的 `--checkpoint` 会保留指定的精确状态。运行中若需要缩减周期采样，指定点及其压缩大小占用原有 256 个位置和 24 MiB 总预算。起点、指定点与末次可存状态无法同时容纳时会报错。加上 `--save` 才会保存回放和恢复文件，先检查输出的 `points` 是否列出目标拍。若对局提前结束，不能在终局后另造恢复点。旧文件缺失的拍不会自动补齐。

### 一条命令完成两局和恢复校验

在源码根目录运行 [compare_map_seats.py](../tools/compare_map_seats.py)。指定真实脚本前，先把 `AOE2_STUDIO_AI` 设为本机已信任登记文件的路径。下面第一条只清点，不加载外部 AI。看完 `card.json` 中的阻塞和近似项，再决定是否启动。第二条只读前文地图库中已选的布局，另存到本次对照目录。

```powershell
& $py -B -X utf8 -m tools.compare_map_seats --file 'D:\Private\start.aoe2record' --ai immortal,builtin
& $py -B -X utf8 -m tools.compare_map_seats --library $env:AOE2_DATA_DIR --map-id $m.id --seats 1,2 --ai immortal,builtin --ack-diagnostic
```

也可以直接在第一条按文件运行的命令上加 `--ack-diagnostic`。只有内置控制器时可用 `--ai builtin,builtin --strategies boom,rush`，策略名称以本机配置为准。加 `--reverse` 时，两场均在同一镜像布局上换边。不选该项就保留原布局。RMS 的地图种子用 `--map-seed`，对局种子用 `--seed`。八席只交换第一与第八席可用 `--seats 1,8`，其余席位保持内置控制器。

每次在 `%LOCALAPPDATA%\AOE2Sim\map-duels` 新建目录，也可用 `--output-root` 指定父目录。默认每局跑 240 拍，各起新进程从第 120 拍恢复，检查地图、初始世界、各席文明和队伍、控制器交换、恢复后事件顺序、状态与账本。成功后写出 `verified.json` 和 `seats.csv`。表中按整局分席列出受阻事件、拍初已返程、目标为已知树格及未探索格的次数。另列新移动命令、原移动目标重试和其余受阻的次数，以及多人同拍同点的受阻事件数、组数、最大人数，具体口径见上表。恢复时也比对同一时间段的 `checkedBlocks`。若先于恢复点终局或无法保留指定恢复点，请检查结果，按需选更早的 `--checkpoint`。相同的布局和换边不会消除文明与位置对胜负的影响，短局用于诊断。保留两场回放、同名 `.points` 及原版程序，结果不可用于训练。

CSV 按食物、木材、黄金、石料分别列出采集、交付、支出、库存、携带和损失。携带量取自终点时各单位的实际载货。尚未发生的交易在原始 JSON 的 `totals` 中没有条目，只在展示和导出时计为 0。校验使用两次运行的原始账本、实际载货和事件顺序。采集应等于交付加携带加损失。支出、退款和贸易等另行影响库存。

在回放库选择已保存的对局，时间轴的「第几拍」是当前光标。若旁边还写有「位置与数值取自第几拍」，则那一拍才有可显示的采样画面。动作时间、画面采样和能恢复完整状态的时间可以不同。以密林样本为例，每 32 拍采样，光标在第 600 拍时位置可能仍取自第 576 拍。点击「从此处分支」，明确选择第 600 拍时会核对原始精确状态。回看时选择倍速只会推进历史，分支后再开始才会重新计算。

### 读懂移动命令和实际位移

`players.席号.interval.movement` 把 `units`（原有单位和建筑口径）与 `livestock`（由家畜系统管理的资源）分开。两个对象都有以下三个字段。

| 字段 | 口径 |
| --- | --- |
| `orders` | 本段实际受理的 `move` 指令条数。包括对同一位置反复下令。两类之和等于 `interval.acceptedByVerb.move`，缺项按 0 计 |
| `moved` | 至少移动过一次的不同对象数。单位在驻留中不计。家畜按实际资源点去重，按该拍开始时的饲主归属 |
| `distance` | 逐拍用起终坐标的直线距离累计，按席位分别合计，保留三位小数。途中拐弯的实际路径可能更长 |

在 `seats.csv` 中，**移动实体** 和 **移动距离** 仍只计普通单位。新增 **单位移动命令**、**家畜移动命令**、**移动家畜** 和 **家畜移动距离**。按移动命令计数时，不包括采集、回仓、攻击和施工等动作。执行这些动作产生的位移仍计入实际移动。在已经移动中的一只羊身上连续下令，移动家畜最多计 1 只。野猪和鹿不计入这栏。

`players.席号.moved` 和 `distance` 沿用单位口径。移动统计只描述本次推演区间，恢复时不把检查点之前的移动算进来。下令总数、库存等已有累计字段沿用原定义。设置检查点后，`checkedMovement` 单列检查点以后的两类数据，换边工具按方向核对它与恢复进程的结果。原始命令数、实际位移、入库量分别看。不要把负数命令编号当成固定地图资源编号。

### 固定地图上的寻林实验

内置 AI 有时会用尽视野内的树，保留守卫命令，随后因为缺木而停止发展。固定地图可在内置 AI 所在席位勾选「缺木时派侦察骑兵找树林」，默认关闭。命令行将 `--wood-scout 2` 加在 `play` 后，多个席位用逗号分隔。指定的是换边前的控制器，`--swap` 交换控制器时连同这个选择一起交换。该开关随回放和恢复点保存，外部 AI 与普通随机对局都不使用它。

缺食时可单独勾选「开局缺食时派侦察骑兵找食物」，默认关闭。仅在开局 180 秒内、库存不足以训练下一名村民、没有已知的陆地食物且有空闲村民时尝试。当前有敌人或最近 45 秒内有敌情时让出指挥。可用 `--food-scout 1,3,4` 指定换边前的内置控制器。两项实验均支持 `sim.maps play` 与 `tools.compare_map_seats`。在同图比较策略本身，可用 `--ai builtin,builtin --seats 1,4 --food-scout 4`，随控制器换边的只有第 4 席开启的选项。两边都关闭时结果仍按原设置推演。见[四文明实测](maps-validation.md#四文明开局与换边账本)。

当木材库存低于 60、已知陆地没有剩余木材、有空闲且未携带货物的村民、没有敌方在视野内时，内置控制器可将一名空闲或守卫的侦察骑兵派往城镇中心附近的未探索格。目标来自本席的探索掩码。该选项没有新增木材来源、未改变伐木效率，也无法解决所有不可达与派工问题。比较 AI 时请记录选项状态。参见[同图分别开关寻林并换边的实测](maps-validation.md#同图只改变寻林设置)。

## RMS 验收与实机对照

```powershell
& $py -m sim.maps import examples/maps/groves.rms --dependency "grove.inc=examples/maps/grove.inc" --seed 771 --players 4 --size 120 --teams 1,1,2,2
& $py -m sim.maps sweep examples/maps/groves.rms --dependency "grove.inc=examples/maps/grove.inc" --seeds 1,7,771 --players 2,4 --sizes 120,168
& $py -m sim.maps compare 'D:\Private\MyMap.rms' 'D:\Private\A.aoe2record' 'D:\Private\B.aoe2record'
```

- **脚本解析**。检查 `source.parsed`、`sections`、`blocks`、`branches` 和依赖摘要。用 `--dependency "逻辑名称=本机路径"` 逐个指定文件，支持相对层级。浏览器可手选同层依赖。非 UTF-8、跨目录、未提供的文件、循环引用、未知表达式和指令会有错误或阻塞记录。只展开当前生效分支，其他分支要另选条件和种子。支持清单见 [rms_parser.py](../sim/maps/rms_parser.py)。
- **生成和可复现性**。检查 `source.generated`、`blocked` 和 `repeatIdentical`。未生成时重复性为 `null`。`sweep` 最多 128 个组合，每个组合独立生成两次。选择 `--teams` 时在单次 `import` 使用，每席一项，0 代表独立，默认全部独立。数值种子可为有符号 32 位整数，尺寸为 40 到 480。负种子列表可写成 `--seeds=-123,-456`。
- **和原版比较**。`compare` 只读配对 1 至 32 份 DE 录像，用录像的地图种子、尺寸、人数、同盟和固定队伍位置逐份生成。不会写入地图库。缺种子、无法映射外交或生成失败时明确提示。若要比较两张已导入的图，使用 `metrics 当前ID --reference 参考ID`。工具无法由录像自动证明脚本和依赖版本相同，所以 `deSeedParity` 保持 `not_verified`。即使两次模拟器生成相同，也需另核原版。
- **指标含义**。`slopeFraction` 是水平与垂直相邻格中高程不同的比例。`woodlineEdges` 统计有树格与图内无树陆地或浅滩的共边，`stands` 和 `largestStand` 使用四邻连通。距离按城镇中心到资源点的直线距离，`nearestSpread` 是最远席与最近席的差。`supplySpreadWithin15` 比较 15 格内供给极差。通路利用真实 Grid 阻挡，从首方基地最近的空闲陆地查询到另一方基地 3 格内的路线。它不代表所有兵种、登陆路线或多人通行。配对 `delta` 为生成值减实录值，只有双方都能启动时才计算。请结合多局、换边和交付率评估公平性，单一差值不决定胜负。

### 本机逐格对照页

先看地形、高程、通行及森林，再看投影对象、席位设置和资源点储量。展开「逐席开局差异与核验范围」查看文明、原始队伍编号、时代、人口上限和起始库存。队伍编号不同也可能同盟关系完全相同。发生解析或配对错误会清空上一张图的数据。含未支持对象的地图即使可见部分相同，仍受相应开局限制。

`metrics --reference` 和 `compare-editor` 都会报告 `forestChanged`。未配套同图实录的原始编辑器场景作为参照时，`resourcesWithAmounts` 始终为 `null`。若只想核对模拟器采用的数量，用 `projectedResourcesWithAmounts`，其中可能含估计储量。需要真实储量时参见[配对录像](#为固定场景配对录像储量)。

已有场景或录像时，在 `compare-editor` 或 `compare` 后加 `--html` 和一个全新的本地文件名。输出目录需已存在。这里的脚本、文件名和种子供替换，实际配对须使用同一脚本版本与依赖。两条命令可以分别运行。

```powershell
& $py -B -X utf8 -m sim.maps --builtin-only compare-editor 'D:\Private\MyMap.rms' `
  --scene 1000 'D:\Private\Seed1000.aoe2scenario' --scene 1001 'D:\Private\Seed1001.aoe2scenario' `
  --html 'D:\Private\editor-check.html'
& $py -B -X utf8 -m sim.maps --builtin-only compare 'D:\Private\MyMap.rms' `
  'D:\Private\A.aoe2record' 'D:\Private\B.aoe2record' --html 'D:\Private\record-check.html'
```

- 用浏览器打开输出文件。下拉框切换样本，鼠标或方向键同步定位。选择地形、高程、通行或森林，第三张图仅标出该层差异。取消「显示对象」可查被图标遮住的格子。森林按阻挡树的格坐标集合比较，基础通行不计算建筑、森林和单位造成的动态阻挡。
- 在「地形」层用「按编号对照」单独查看道路、海滩或浅滩。数字 0 也是地形编号。两图重合的格子单列，蓝色仅出现在原图，橙色仅出现在生成图。第三张图的差异格数等于两侧独有格数之和。两张图各有 100 格道路时，若只有 80 格重合，差异就是 40 格。切换样本会重置编号。缺一侧地图时不能计算重合或差异。
- 展开「逐席资源与通路」，并排查看基地到资源的直线距离、半径 15 格的储量和开局村民能接近的数量。缺少村民或不支持该种资源时，可达量显示为“—”。场景中未记录的实际储量仍按估计显示。
- 展开「来源与限制」核对脚本和文件摘要、所用依赖、阻塞项和近似处理。侧栏缺图时先看该行的 `error`。原图可读而生成失败时，原图仍可查看，差异图留空。相同种子不足以证明原件与所选脚本匹配。
- 仅显式选择时才生成对照页。命令仍将 JSON 写到标准输出，页面只用该次计算的投影和指标，未导入地图库。超过 64 MiB 请分批，已存在的文件不会被覆盖。**页面内含地图布局及文件名，请只存放在私有目录，不要提交到 Git 或用于训练。**

### 配对决定版编辑器导出

在原游戏中使用所选脚本和依赖，记录地图种子、人数、队伍、尺寸、文明和客户端版本。生成后直接保存成场景。不要用改过地形、对象或席位的副本代替。每个 `--scene` 后依次给出此次生成的地图种子和对应文件，可重复 1 至 32 次。

```powershell
& $py -B -X utf8 -m sim.maps --builtin-only compare-editor 'D:\Private\MyMap.rms' `
  --scene 1000 'D:\Private\Seed1000.aoe2scenario' `
  --scene 1001 'D:\Private\Seed1001.aoe2scenario'
```

使用依赖时加 `--dependency "逻辑名=本地路径"`。该命令只读选中的输入，不入图库。场景本身不能证明种子或脚本来源。结果保留 `declaredSeed`、`seedSource=declared`、`referenceSeed=null` 和 `deSeedParity=not_verified`。缺少原始储量时 `referenceAmounts=not_observed`，不计算 `resourcesWithAmounts`。其余供给量仍为投影估计。

先看 `failedInputs` 和每行的 `error`，再看 `reference.blocked`、`generated.source.parsed`、`generated.source.generated` 与 `generated.blocked`。读取成功的行仍可能只有预览。比较时先核对 `generated.comparison.projectedCounts` 中的地形格、单位、资源点、动物归属和遗迹数量，再看 `startShiftBySeat`、具体坐标差异和 `delta` 中的资源距离与通路。出生点偏移是同席两座开局城镇中心间的直线格数，缺少对应点时不作距离推断。布局能重复只代表模拟器内的确定性。见[实测范围和差异](maps-validation.md#决定版编辑器配对)。

如果发现活动席向未启用席结盟，`editorDiplomacy.alliesOutsideActive` 按原文件席号列出发起方和目标。`oneWayAllies` 只检查活动席之间的单向同盟。无法用普通队伍表达外交时，`settings.teams` 留空，不生成推测的对局。未启用席位的反向关系不在读取范围内。请参照[五人场景](maps-validation.md#五人图的单向同盟)。

对带门的两张图，`gates` 分列各类型数量，并按席位、类型、中心和尺寸报告位置上的多出与缺失。`wallOffsetsFromBases` 另将各席的墙和门减去本席基地坐标，比较相对形状。只有两图席位对应、每席基地唯一、门位尺寸可判定时才计算，否则为 `null`。两个指标不能互换。详见[实测两例](maps-validation.md#城门和围墙)。

对照中的 `terrainCountMismatch` 将每种地形格数差的绝对值求和后除以二。`terrainIdChanged` 比较同一位置的编号。`nearestStartBySeat` 分列原图与生成图距离最近其他基地的直线格数，包含盟友，席位起点缺失或有多个基地时不推断。总量相同不保证资源位置、出生点、坡地和通路一致。

只有单个 `create_player_lands`、可确定位置的中立分区、每席一个明确在中心投放的 109 号城镇中心、无额外地形处理且原图坐标有效时，`landAtReferenceStarts` 才会另做一次分区实验。此实验把实测基地当作起点，只报地形统计，不能拿来开局。`measured=false` 时会保留跳过原因。正常生成、两次指纹比较、出生点和单位差异始终独立计算。

### 核对开局对象的登记顺序

同一位置有同样的树、猎物和建筑，两局仍可能从不同状态开始。模拟器给资源点分配内部编号，脚本还会按次序接收可见资源。先按默认顺序生成，保留第一份对照，再单独改变登记顺序。

在 Studio 的 **常规对局 → 本机地图库** 中选择 `.rms` 文件。将 **对象登记顺序** 从 **按生成顺序** 改为 **按编辑器样本（试验）**，选择相同依赖和参数，重新导入。可用「编辑器顺序」或 `editor.v1` 筛选。改选文件时恢复默认顺序。同图换边只用同一个地图指纹。比较两种顺序时，每种顺序各自跑正向和换边。

命令行的 `import`、`sweep`、`compare`、`compare-editor` 以及换边工具的 `--file` 可以对 RMS 使用 `--editor-order`。固定场景、已有录像的原图和已入库的地图不接受重新登记。对照录像时开关只影响另生成的脚本布局。

```powershell
$scriptFile = 'D:\Private\MyMap.rms'
$original = 'D:\Private\Seed1000.aoe2scenario'
& $py -B -X utf8 -m sim.maps --builtin-only compare-editor $scriptFile --scene 1000 $original --html 'D:\Private\Before.html'
& $py -B -X utf8 -m sim.maps --builtin-only compare-editor $scriptFile --scene 1000 $original --editor-order --html 'D:\Private\After.html'
```

两个 HTML 路径要使用新文件名。试验顺序在投放完成后对单位和资源点分别按所属席位稳定排序，同席的地形树排在脚本投放的对象之后。原始对象清单、引用号、坐标、库存和文明均不改写。来源标记为 `source.registrationOrder=editor.v1`，该标记参与地图指纹。生成器继续使用 `sim.rms.subset.v10`。切勿跨指纹套用回放或恢复点。

对照页展开 **逐席开局差异与核验范围**。也可以读取 `runs[].generated.comparison.editorOpening`。先看原始席位差异。只有两边都没有阻塞项时才有这项试验。布局或其他席位条件不符时列出原因。满足前提时用原场景的文明和库存，在生成图的内存副本上试建第 0 拍，模拟种子 771，时限 120 秒。只创建初始世界，不运行控制器或保存地图。

| 读数 | 含义 |
| --- | --- |
| `measured`、`reason`、`detail` | 布局不同、其他席位条件不同或试建失败时不报告校验值相同。禁用单位仍会拦截 |
| `unresolvedCivs` | 原场景未提供文明的席位。空文明条件下的比较不能证明实际所选文明可开局 |
| `units`、`nodes` | `orderChanged` 比较遍历次序，`idChanged` 比较同一模拟器编号指向的对象。数字均为差异项数 |
| `herds`、`prey` | 按位置和按内部编号分别检查家畜所属、猎物种类 |
| `visibleResourcesChanged`、`visibleResourcesReordered` | 各席在战争迷雾下看到的资源内容改变，或内容相同但排列改变。比较时忽略对象编号 |
| `worldChecksumEqual` | 条件固定后世界状态的校验值相同。另看 PER 地图标签和资源等级标签，脚本行为及原版同种子一致性仍待核对 |

详见[真实样本与换边结果](maps-validation.md#同样的坐标为什么会有不同的开局)。未核验的地图、动物和诊断局一律不得训练。

### 附近有资源，村民能到吗

`metrics`、`sweep`、`compare` 与 `compare-editor` 保留原来的直线距离和供给量，另外给出 `workerAccess`。在 Studio 预览中也能查阅，指向同一张地图。两种指标都属于本机开局分析，AI 不接收全图数据。

- `workerAccess.seats` 使用实际开局位置。到达范围与 [Grid 寻路](../sim/map.py) 和 [采集逻辑](../sim/economy.py) 一致。任一未驻留的本席村民可沿陆地到资源一格以内就计入，考虑城镇中心实际占格、建筑、浅滩和阻挡树。禁止斜跨墙角。算法一次标记村民所在的连通区，再检查每个静态资源的可采集位置，见 [access.py](../sim/maps/access.py)。
- `supplyWithin15` 只计从出生点量直线半径 15 格以内的可达量，`blockedWithin15` 计入圈内暂时不能采到的量。两者相加等于原 `seats` 的对应附近总量。该估计不排除可途经圈外绕行的路线。森林深处的树可能要先清理林缘。活体、海鱼和农田未计入。编辑器未提供储量时，数量仍是估计。
- `nearest` 是从出生点到最近可达资源的直线距离，单位为格，查找范围为全图。全图没有可达点时为 `null`。没有在场村民时该席整体不可测，此时不推算跨席供给极差。配对的 `delta.reachableSpreadWithin15` 仅在两侧都可计算时输出数值。效果会随探索、派工、消耗、建造和单位拥堵变化。必须另看实际交付与回存点。
- 配对的 `comparison.slotDifferences` 按席位列出队伍、文明、时代、初始库存和人口上限之间的差异。`teamRelationsEqual` 单独比较每对玩家是否互为盟友，独立玩家互不结盟。席位有缺失时返回 `null`，查看 `missingSeats` 和 `extraSeats`。

### 检查基地间陆路与林线

打开本机地图库，选一张允许诊断开局的图，展开“检查基地间陆路与林线”。每行只查一个方向。两席互换时，目标区域和实际村民起点都会变化。看到“15 格 · 定位”时，点击按钮可在预览里标出一组最少清树格，再点“隐藏树格”可收起。只标出从候选格出发的一种方案。

| 字段 | 含义 |
| --- | --- |
| `origin`、`target` | 出发和目标的席号，含盟友。沿用各席的首座基地 |
| `openExits / exits` | 从首座基地 4 格内所有可走格心出发，有几个能到达另一座基地 3 格内。候选格不保证村民能从基地走到 |
| `openWorkers / workers` | 从实际开局位置出发能到达目标的村民数和可检查人数。排除驻留中、不在可走陆地上的村民 |
| `exitTrees`、`workerTrees` | 各类起点中，至少有一个走通所需的最少清树格数。已经能走通为 0。无起点或只移树仍不通为 `null`，需结合分母判断 |

命令行查看 `workerAccess.landLinks`。两个对照命令分别检查 `runs[].reference` 和 `runs[].generated`。可选的 [HTML 对照页](#本机逐格对照页) 在有可定位的树格时给出方向选择，切换图层不会改动差异格数。展开“逐席资源与通路”查看分母。原有 `paths` 仍按一个起点测路径长度。

这项检查保留水陆、浅滩、建筑和院落。没有砍树动作，不计算工时、产量、单位拥挤、过海或实战绕行。示意格在预览中显示，AI 不接收这个结果。确切复查见[密林的两个方向](maps-validation.md#密林的两个方向)。

### RMS 数值与算式

- 在生效分支中按定义顺序绑定数值常量和依赖。例如 `#const SCALE (1 / 3)` 和 `number_of_tiles (SCALE * 21)` 得到 7。在 `if` 或 `elseif` 内只检查名称是否定义，不把数值表达式当成比较条件。
- 一对括号内按从左到右计算，数值和运算符之间需要空白。支持十进制数、常量、`+`、`-`、`*`、`/` 和 `%`。例如 `(1 + 2 * 3)` 得到 9。余数运算先向零截断两侧，截断后右侧为 0 时取左侧的截断值。其他除零、未知名称、嵌套、越界和未支持运算符阻止生成。现有 `rnd(下限,上限)` 仍单独使用，不在括号内调用函数。
- 命令需要整数时取最近整数，恰在两个整数中间时报告 `rms_rounding` 并阻止生成。中间值和结果限制在有符号 32 位数值范围。看到 `rms_math` 时检查 `source.expressions`，它只统计成功计算的算式数，不能证明整个脚本可用。输入只交给受限解析器，不作为程序执行。见[公开示例的实测记录](maps-validation.md#rms-算式和未知对象)。
- 在 `create_terrain` 里，`set_avoid_player_start_areas` 可单独写，也可附带 0 到 480 格的距离，数值按上面的规则换算。显式 0 取消对出生区的距离限制。带值时可在 `rms_terrain_avoidance` 查看距离。以玩家分区中心至候选格的直线距离为准，刚好等于下限仍可投放。无参数时沿用模拟器 v3 的 12 格近似。[真实脚本和参数试验](maps-validation.md#出生区避让参数)仅核对模拟器的实现。

### 玩家分区与队伍位置

录像使用 `compare` 时，`recordingLobby.teamPositions` 是录像头的固定队伍位置标记，`settings.team_positions` 是生成时采用的值。默认每份录像单独读取，`positionSource=recording`。缺标记时为 `missing`，保留原图并报告未生成原因。要强制一整批开启或关闭，可明确指定 `--team-positions` 或 `--no-team-positions`。这时 `positionSource=override`，`overrideDiffers` 表示是否与录像不同，无法判断为 `null`。离线页会区分原值与手动值。队友靠近 `teamTogether` 和锁定队伍 `lockTeams` 只记录，不代入固定队伍位置。可用 `tools.check_aoe_maps` 在没有转换档的电脑上检查这三个字段。

`compare-editor` 使用手动输入的种子，默认固定队伍位置开启。未记录原房间开关时，分两份保存开启和关闭的试验，不按对照误差为单张地图选值。

从 `sim.rms.subset.v7` 起，选定 RMS 时在 Studio 核对 **固定队伍位置**，默认开启。关掉它会改变安排出生位置的顺序，保留各席的同盟关系。固定场景和录像不能用这个选项重排。换边只换控制器。已有固定布局、回放和恢复点请保留原程序与原目录，升级后重新读同一脚本会产生新指纹。

`import`、`sweep`、`compare-editor` 和 [换边工具](../tools/compare_map_seats.py) 生成 RMS 时默认开启，可用 `--no-team-positions` 关闭。只有 `compare` 按录像分别取值。生成图查 `source.teamPositions`，对照行查 `settings.team_positions`。参见[15 份实录的核对结果](maps-validation.md#录像里的队伍位置开关)。

```powershell
& $py -m sim.maps import examples/maps/groves.rms --dependency "grove.inc=examples/maps/grove.inc" --seed 771 --players 4 --size 120 --teams 1,1,2,2 --no-team-positions
& $py -m sim.maps compare-editor 'D:\Private\MyMap.rms' --scene 1000 'D:\Private\LobbyOff.aoe2scenario' --no-team-positions --html 'D:\Private\LobbyOff.html'
```

- [抽样](../sim/maps/rms_draws.py)用于[脚本解析](../sim/maps/rms_parser.py)、分区、[高程](../sim/maps/rms_elevation.py)、[悬崖](../sim/maps/rms_cliffs.py)和[地形扩张](../sim/maps/rms_terrain.py)。使用地图种子的 32 位表示，`parseDraws` 是解析用量，`landStartDraws` 是原点安排后的累计用量。生效的 `start_random` 在分支选择前处理块内的数值 `rnd` 操作数，未选中的分支也可能消耗抽样。相同的 `#const` 引用复用一次结果。累计权重比较按公开实验采用 0 至 99、含上界，零权重边界仍待更多原版验证。`source.landscape` 记录各阶段的累计抽样次数。基底清理可能影响后续高程。连接与对象另用独立顺序，不能由地形对齐推断对象相同。
- [位置](../sim/maps/rms_origins.py)区分随机放置、同队分组、直接指定和中立区域。支持 `generate_mode` 0 或 1 和 `min_placement_distance` 的有界尝试。直接放置引用未启用席位，且没有 `land_id` 时，跳过该区并报告 `rms_inactive_land`。其他未启用引用阻止生成。`circle_radius` 仅按百分比半径和格数偏移试算，显示 `rms_ring`。它与仅改变核心轮廓的 `set_circular_base` 不同。
- [分区扩张](../sim/maps/rms_regions.py)先画所有核心，再让各区轮流生长。未声明目标时采用整图目标。识别 `behavior_version` 0、1、2。省略或为 0 时按旧分区编号记初始面积，1 和 2 按区记入，其他版本或重复命令会阻止生成。这里只覆盖分区，不能由此推断版本的其余差异已实现。扩张后再处理间隙和水岸。
- 依据包括[公开分区测量](https://github.com/aknipler/age-of-rms/blob/4480c96fd1fde0df1087d26c8adee0ce80c2d419/tools/scenario-probe/de-study/evidence/de-land-stage.md)、[WELL 随机数生成器论文](https://www.planchet.net/EXT/ISFA/1226.nsf/0/697c6b0f180c401dc125747a0051bf46/%24FILE/89270989.pdf/wellrng.pdf)和 [Jenkins 整数混合算法](https://burtleburtle.net/bob/hash/integer.html)。[新版验证](maps-validation.md#出生点和林线复验)同时列出误差缩小及扩大的样本。

### 地形连接和水岸

- `sim.rms.subset.v10` 会改变按脚本重新生成的地图指纹。保留原版本和原数据目录。不要在冻结实验上重导或更换地图。参见[连接、岸线和队伍位置实测](maps-validation.md#连接宽度和岸线复验)、[高程对照](maps-validation.md#高程与悬崖复验)和[开局对象与席位差异](maps-validation.md#从脚本生成起始对象)。
- 高度层逐层扩张，接着平滑高差。悬崖在地形生成阶段预留用地，落地后按路径占格。场景用部件方向和图形帧复核相邻连接，录像继续按其自身记录。朝向不明、冲突和缺口逐项报告。不能由通行格一致推断单位碰撞、坡面伤害或所有地形纹理一致。

[生成器](../sim/maps/rms.py)只在读入 RMS 时执行下列步骤。固定场景、录像和已保存在地图库中的布局直接采用原格网。重新生成会得到新的内容指纹，旧回放应配合当时的程序、地图和同名 `.points` 恢复。

- `connectionVersion=3` 标记[连接计算](../sim/maps/rms_connections.py)。先按命令选取端点，再在地形网格上搜索路径，按笔刷宽度替换地形。路径连线、土地所属和玩家外交分别处理。检查 `source.connections` 中的分组数 `groups`、找到的路线数 `routed` 和失败数 `failed`。某条命令只选中一个端点时无法连线。地形没有匹配替换条件时，找到路线也不会凭空铺一条道路。
- 支持玩家陆地、全部陆地、同队、指定分区及中立陆地连接。其中 `create_connect_same_land_zones` 按观察到的样本连接所有陆地，跨区行为仍需核实。对中立连接可能覆盖的后续命令及延后的队伍连线，逐条记录 `rms_connection_conflict`，仅提供预览。没有路线时用 `rms_no_route` 列出失败次数和端点示例并阻止开局。解析或生成超限时停止。
- `terrain_cost` 可以是小数，非正费用限制路径进入该格。费用不是单位的移动速度。起点可从受限地形离开，路径不斜穿两个格子之间封闭的角。沿路按 `terrain_size` 处理宽度和变化量，排除终点。从地形生成的随机序列继续，进入连接层时读一次，每个路径格按左、上、右、下各读一次，即使变化量为 0 也消耗读数。可核对 `source.landscape.connectionDraws`。第一条连接前的 `accumulate_connections` 让后续命令看到之前的全部涂色。默认模式在下一组计算前撤销每格最后一次涂色，最终显示保留写入结果。队伍顺序、等价路径和可变宽度仍属近似。
- 水岸按水格与浅滩周围的八邻格判断，地形阶段允许水隙包围天然海滩或浅滩。连接脚本后来铺出的浅滩不参与这次填补。岛岸、冰面和特殊通行需另核对。仅对生成的图生效，导入的固定布局沿用原格子。
- [陆地分区](../sim/maps/rms_regions.py)与[水岸](../sim/maps/rms_land.py)按指定边界、`border_fuzziness`、`land_conformity`、`set_circular_base` 和 `base_elevation` 生成。陆地扩张保留先前已分配区域，显式核心重叠按脚本顺序处理。高程支持 0 至 16。水域分区的基础高程置零，未校准相邻高差。平地、树林和水岸的通行判定另查「通行」图层。
- `source.shore` 按生成阶段记录补水格和新海滩格。遇到普通水面 1 或浅滩 4 时近似处理邻岸，保留浅滩和指定岸型。横竖及部分斜向窄隙按邻接格估计。深水、斜岸、冰岸、潮汐和模组通行仍需对照同版本原图。总量相同也要核对坐标。参看[逐格复验](maps-validation.md#高程与悬崖复验)。

### 社区脚本与生成限制

v9 的部分平地脚本可在分区之后接着投放对象，`source.objectPlacement.method=land_stream`。适用范围见[对象投放条件](../sim/maps/rms_objects.py)。有额外地形、道路、悬崖、未核实的对象组合等情况时，若能生成预览则可能标明 `independent`、具体 `reason` 和 `rms_object_order`。这些坐标只供近似诊断。没有投放指令时不提供这个字段。不能凭投放模式断言同种子吻合或脚本支持完整。

在本机有权使用的 [arabia_extra_gold.rms 社区示例](https://github.com/kroffske/aoe2-rms-with-llm/blob/c67eed8fe84ab09b0992a40ff146291ec8fd1d91/maps/arabia_extra_gold.rms) 上，可用地图种子 771、两人、120 格复查脚本。它并非官方阿拉伯。地图种子、分区算法和依赖决定布局，导入后不会因更换控制器再次生成。

- `sim.rms.subset.v8` 解析 `ai_info_map_type`、高程均衡、悬崖和分组间距等参数。方形距离、最近点、森林避让、分组缩放、资源储量和悬崖阻挡均需以同版游戏核对。仅当脚本要求给每名玩家放置村民、未指定人数时按每席 3 人估算，特殊文明例外未标定。未要求生成村民的地图会提示 `no_workers`。不会给任意脚本补村民或补城镇中心。
- 自 v4 起区分玩家所有与中立资源。按公开编辑器导出，在 `set_place_for_every_player` 下，金矿、石矿、果丛、鹿、野猪、橡树和遗迹需要显式 `set_gaia_object_only` 才作为中立对象投放。未指定时列出 `player_resource_编号`，不额外补资源。绵羊仍可归玩家所有。示例 [groves.rms](../examples/maps/groves.rms) 已显式标注中立资源。重新生成会产生新指纹，原有 v3 文件和配对恢复点请继续用原快照。
- 支持独立 `create_actor_area`，以及对象属性 `actor_area`、`actor_area_radius`、`actor_area_to_place_in`、可重复的 `avoid_actor_area` 和 `avoid_all_actor_areas`。编号为正，半径 0 到 480。先登记独立区。玩家、分区和无分区命令分别按所在上下文解释。同一上下文同号沿用第一次登记的半径。进入按格心方形判断，避让使用各席并集。紧密组只有中心检查避让。没有有效目标区、相互矛盾、组内自避让等情况会阻止生成。区域叠加权重和原版抽样次序尚未复现。
- 对 `set_tight_grouping`，地图边距和 `avoid_forest_zone` 约束组中心。每个成员仍须满足地图边界、地形、水陆和空位条件。单格成员按八邻接连续投放，不跳过中间障碍。紧密组不支持多格建筑。显式 `group_placement_radius` 按方形范围处理，未设紧密组时采用松散投放，逐个检查边距和避林条件。没有明确半径时，紧密组沿用本机有界搜索。组放不全时仍阻止开局，并列出对象编号、组序号和可试中心数。原版是否少放对象、相邻格优先顺序和随机流需实机核验。
- `rms_group_search` 表示紧密组中心按原顺序不足，先在有限候选内检查组距，再逐一验证成员。不会自动减少组数或改变距离。`placementFailure.limit` 的 `search` 仅说明本次未求得完整结果。参见[受限地图与换边](maps-validation.md#社区图选址和换边复验)。
- 上述脚本在 v7 的 6 人 120 格，种子 1 和 771 都实测 62 块石矿。8 人 144 格、种子 771 实测 88 块。相同尺寸下种子 1 和 7 缺少可同时满足间距的组中心，均阻止生成。[完整 48 组试验](maps-validation.md#社区脚本的距离和间距)明确记录与旧版差异。
- `patch_shortfall` 表示可涂绘的基础地形或连通面积不足，报告目标与实际数量。没有满足硬性距离限制的对象位置时，整次生成失败并标出指令位置。不要把稳定失败当成重复性已通过。
- 从 v5 起能预览明确声明全局陆地、未提供玩家分区的几何实验，保留 `geometryOnly` 标记，缺少出生点会阻止开局。连接所有陆地按中心逐对计算，路径和路宽仍为近似。墙体脚本只显示锚点时标记 `rms_wall_line` 并阻止开局。正的对象数量或组数恰为半整数时向上取整，两个缩放标志以后者为准。指定 `override_actor_radius_if_required` 只尝试原半径，无法布满时报告阻塞。具体数量和布局偏差见[编辑器对照](maps-validation.md#决定版编辑器配对)。
- 超过 8,192 个单位与资源点的密林只在小型双人 1.59 场景和实有大量森林地形的双人 RMS 中开放，边长至多 128，非树对象至多 256，合计至多 10,240。RMS 以完成地形替换后至少 7,936 格森林为准。其他地图沿用原上限。导入失败不会删减资源。
- 对象投放找不到位置时，`source.placementFailure` 给出行号、编号、组次、初始候选数和边界。`distance` 表示忽略地形也达不到要求的分区距离，`spacing` 表示候选中心最大方形距离不足，或在不超过 512 个候选和 2 至 8 组的小型搜索中已经证明放不下。后者的 `maxCompatibleCenters` 是只考虑中心间距时最多能同时选择的个数。搜索超过预算时不作无解判定。都只对当前分区及此前放置有效。`search` 仅表示有界搜索未找到整组，不能判定无解。不换种子、不减少对象、不偷偷放宽间距。
- 支持雪地常量 `DIRT_SNOW` 与 `GRASS_SNOW`。按[开发团队的 RMS 说明](https://www.forgottenempires.net/age-of-empires-ii-definitive-edition/rms-features)保留四种季节调色和海浪开关为元数据，并标记预览未表现这些效果。无法映射对象时保留脚本别名、编号和可用的转换档名称，禁止凭别名重写编号。
- `compare` 逐份处理录像。缺失、损坏、没有种子或不兼容的输入会给出 `error`，并计入 `failedInputs`。检查每行的 `reference.blocked`、`generated.blocked` 和 `delta`。无法开局的布局不做资源距离和路径差值。即使读取阶段没有错误，布局也可能因覆盖范围而被拦截。
- 参考 [RMS 参数](https://docs.racket-lang.org/aoe2-rms/attributes.html) 和 [起始村民说明](https://twharris.dev/2021/04/11/aoe2-random-map-scripting-part-1-the-basics/)。条件、分组与缩放均以本机测试覆盖为限。没有可核验的同脚本实录时不得认定原版一致。

### 有子目录的显式依赖

在 Studio 里用「扫描目录」选择脚本所在的上级目录，先选主 RMS，再展开「目录中的依赖」。只勾选当前脚本所需的 `.inc` 和 `.def`。文件名相对于主 RMS，保留中间目录。单独点击「附加依赖」选择文件时，浏览器只提供文件名。命令行可按相对路径逐一配对。

```powershell
& $py -m sim.maps import 'D:\Private\map.rms' --players 8 --size 240 --seed 771 --dependency 'includes/scaling.inc=D:\Private\includes\scaling.inc'
```

`#include_drs includes/scaling.inc` 现在可以识别未加引号的斜杠路径。缺少依赖时会报告逻辑名称与所在文件、行号。不读取游戏包，不搜索同名文件，不从磁盘补依赖。以[黑海的公开 RMS](https://github.com/lukeschlather/aoe2-realworld-maps/blob/0e01d4b0b4553a11fc4881b79eb721414972fa3a/reports/20260809-052633_mod_report_data_sysa_n10/Black%20Sea/Black%20Sea.rms) 为例，本机缺 21 个依赖，生成仍被拦截。下面的同名固定场景独立导入。

### 实测大型编辑器场景

[Real World Maps 的黑海样本](https://github.com/lukeschlather/aoe2-realworld-maps/blob/0e01d4b0b4553a11fc4881b79eb721414972fa3a/reports/20260809-052633_mod_report_data_sysa_n10/Black%20Sea/Black%20Sea__s000.aoe2scenario) 是公开的 1.58 编辑器输出，文件摘要以 `83f94bb1c76a` 开头。使用合法持有的原始文件，不可将 Git LFS 指针文本当成场景。`s000` 是样本序号，不能当作地图种子。原始编辑器库存均为零，导入不补物资。初次使用先看诊断结果。

```powershell
$env:AOE2_MAP_EDITOR = 'D:\Private\Black Sea__s000.aoe2scenario'
$file = $env:AOE2_MAP_EDITOR
$strict = & $py -m sim.maps import $file | ConvertFrom-Json
$strict.issues | Where-Object level -eq block
$m = & $py -m sim.maps import $file --base-terrain | ConvertFrom-Json
if (!$m -or $m.blocked) { throw '请先核对地图差异' }
$controllers = 'immortal,builtin,builtin,builtin,builtin,builtin,builtin,builtin'
$a = & $py -m sim.maps play $m.id --ai $controllers --seed 771 --ticks 240 --checkpoint 120 --save --ack-diagnostic | ConvertFrom-Json
$b = & $py -m sim.maps play $m.id --ai $controllers --swap 1,8 --seed 771 --ticks 240 --save --ack-diagnostic | ConvertFrom-Json
$r = & $py -m sim.maps resume $a.replay --from-tick 120 --ticks 120 --ack-diagnostic | ConvertFrom-Json
if (!$a -or !$b -or !$r) { throw '运行或恢复失败' }
$a.initial -eq $b.initial
$a.state -eq $r.state
$a.orderedEvents -eq $r.orderedEvents
```

- 默认保守解释。可定制地形会阻止开局。如果清楚脚本未改变地形通行，才在导入前选择「按基础通行解释（无地形模组）」或加 `--base-terrain`。这只影响本次 `.aoe2scenario` 导入。按 [TerrainId 的基础类别](https://github.com/KSneijders/AoE2ScenarioParser/blob/130823ddb471e42a4d868e1278a8d4be13e557ba/AoE2ScenarioParser/datasets/terrains.py) 将 84–87 视为草地、93–94 视为浅滩、97–99 视为水域。原始编号和高度不变，每种近似分别报告。没有确认地形模组时请保留默认设置。
- 黑海样本中 6 格涉及上述选项。两种解释分别存储。基础通行模式实测 240 × 240、8 席、40 个单位及建筑、6,953 个资源点和 6,362 棵阻挡树，支持真实 Immortal、换边、保存和精确点恢复。它不能证明同一作者的 RMS 在本机能运行，或地形通行已经原版标定。
- 对[盘羊 2340](https://airef.github.io/tables/objects-bfg.html) 仅使用实测储量，缺失时标出位置并拦截开局。建筑覆盖模拟器不可建造地形时保留场景原位置，按席位、地形和冲突格报告。不能把海滩改成陆地来启动。
- 黑海图的 (24, 11) 主地形为 0，另有附加层 32。在地图库勾选「定位附加层」，可逐格查看编号和坐标，白圈表示当前位置。悬停可同时查看两个编号。此层不改变主地形或通行，效果未核验。其他未支持的附加层保留位置并阻止开局，即使选择基础通行也不跳过。对象的非零起始动画帧仅作记录。自定义标题仅记存在标记。1.59 中非默认的俘获规则会阻止开局。带储量估计的场景在预览与悬停时提示。
- 若要检查此前导入的场景是否有附加层，请用本版从原文件重新导入新数据目录。旧库和原回放请与原有程序一同保留。
- 可选实测用例为 `sim.tests.test_maps_local.RealEditorOpening`。设置上面的 `AOE2_MAP_EDITOR` 及 `AOE2_TEST_PROFILES` 后执行。浏览器测试也识别此变量。所有场景与日志保留在本机。

## 支持边界

| 输入 | 当前能做 | 限制 |
| --- | --- | --- |
| `.aoe2record` | 从 DE 录像头提取地形格、高程、对象、真实资源量、库存、外交和可读取的种子 | [mgz 1.8.51](https://pypi.org/project/mgz/1.8.51/)，只尝试 37 至 66.x 和已识别的 67.2、68.0、68.9 格式。新版本先拒绝读取。拒绝续存开局，不播放原版操作流，不运行录制时的模组 |
| `.aoe2scenario` | 读取固定场景的地形、单位、原始位置、阵营和开局设置 | [AoE2ScenarioParser 0.9.9](https://pypi.org/project/AoE2ScenarioParser/0.9.9/)，只尝试 1.36、1.37、1.40–1.49、1.51、1.53–1.59。1.54 另要求触发器数据版本至少为 4.1。建筑占地未对齐时报告对象编号和原始位置，不吸附到附近格。场景缺储量时逐项列出假定值。触发器、开局驻军、自定义禁用项、不对称外交等只允许检查 |
| `.rms` | 条件、随机分支、数值常量、单层算式、显式依赖、玩家分区、地形、高程、连接、分组投放等子集 | 使用独立生成算法。未实现完整 DE 随机数流、所有参数或所有官方和工坊脚本。未自动读取 DRS。超出能力的脚本不会回退到预设图 |
| ZIP、RMS2、战役容器、旧版地图、整包模组 | 采集工具可登记部分候选文件 | 不自动解包、下载或执行。请选择可读的单个地图文件和明确的依赖 |

解析器在临时目录的独立 Python 子进程中读取二进制，设有超时和解压上限。审计钩子拒绝从读取器启动外部进程或发起网络连接，场景引用外部 XS 会阻塞开局。子进程隔离无法替代系统级沙盒，请使用可信来源的合法样本。RMS 仅由受限语法读取器解释数据，不执行 Python、XS、外部脚本、动态库或系统命令。格式参考 [RMS 区段](https://docs.racket-lang.org/aoe2-rms/sections.html)、[代码块](https://docs.racket-lang.org/aoe2-rms/blocks.html)、[参数](https://docs.racket-lang.org/aoe2-rms/attributes.html) 和 [DE 地图脚本功能](https://www.forgottenempires.net/age-of-empires-ii-definitive-edition/rms-features)。

### 录像中的特殊记录

新版读取录像头时会分开处理以下对象。旧库中的文件和指纹不改写。对已导入的仅预览地图，重新选择原始录像，按新指纹复查。继续使用旧版本与旧地图恢复旧分支。

- **木材**　遇到符合[失效树木特征](maps-validation.md#录像特殊对象复查)的状态 7 记录时，只保留原始对象。木材、阻挡树和林线不再重复计入。无需加载转换档的 `tools.check_aoe_maps` 会在 `quantities.excludedInactiveTrees` 逐编号列出排除数。原始对象总数和精确位置比较仍包含这些对象。
- **海上黄金**　勾选 **定位鲸**，用左右箭头看每一处的坐标、归属和原始黄金储量。蓝环中有金色圆心代表有实测值，灰色圆心代表未知。实际 0 与未知分开。鲸属于动物来源计数。录像头没有提供有效黄金数量时不套用其他样本的 1,000。[离线页](#本机逐格对照页)和地图库会单列已知海上黄金。命令行摘要里看 `offshoreGold.knownGold` 和 `offshoreGold.unknown`，运行 `tools.check_aoe_maps` 时看 `first.quantities.offshoreGold`。没有计入普通金矿、食物、玩家库存或村民可达储量。渔船采金和交付未实现。
- **录像城门**　勾选 **定位城门**。对可明确配对的 64 或 88 号中心显示两个 81 或 95 号端部。缺口由同席石墙验证，不能由端点推算门的开关和通行。只显示位置，继续阻止开局。
- **复测**　用上文[在有游戏的电脑上准备对照](#在有游戏的电脑上准备对照)中的单文件命令清点，再用同一份录像在 Studio 导入。对比文件摘要、构建号、木材与未计入的黄金，并查看阻塞项。非标准模组规则、特殊采集方式和野生动物仍需在客户端校准。

### 场景 1.59 的归属、预放与失效对象

- **城门**。勾选 **定位城门**，逐座检查席位、编号与中心。在 1.59 中，对转换档没有可用通行映射的已完工自有 64、88 号门，单列 `markers.gates`。它们不进入单位计数。只在两端有同一席位的石墙且占地检查通过时标出 4 × 1 或 1 × 4 的缺口，其他情况仅标中心，尺寸未知。门的开关和通行未标定，不能开局。
- 对每席放置一次、距离带为 `r` 到 `r+1`、`r` 至少为 4 的简单 117 号石墙指令，生成器可试绘缺角方形围墙和四座门。支持本次样本中的 `actor_area` 与 `actor_area_radius`。生成来源会标记 `wallEnclosurePreview=1`，仍有 `rms_wall_line` 阻塞。越界或占地冲突时不裁剪。其他围墙指令可能只有锚点或解析错误。
- **中立房屋和兵营**。预览中的斜线方框标记已完成、未驻留在其他对象里的中立房屋（70）和兵营（12）。勾选 **定位中立建筑** 可逐座核对编号、坐标、尺寸与俘获标记。玩家的单位和建筑计数不含这些中立建筑。俘获没有实现，后端也会阻止开局。
- 对明确写有 `set_gaia_object_only` 的这两类 RMS 建筑，保留占地供比较，生成来源增加 `neutralBuildingPreview=1`。脚本未给俘获标记时显示“未知”。`compare-editor` 中 `neutralBuildings` 的 `missing` 与 `extra` 按编号、位置和尺寸比较，未推测俘获行为。旧卡片使用导入时的数据。若仍遇到旧版的投放错误，请重新导入原件，保留旧卡片供旧回放使用。参见[中立建筑对照](maps-validation.md#中立房屋和兵营)。
- 俘获标记决定接近时的自动易主规则，不能据此判断僧侣转换。对已完成、具备映射的玩家单位和建筑，以及中立猎物和遗迹，记录标记 0。按[官方更新说明](https://www.ageofempires.com/news/age-of-empires-ii-definitive-edition-update-185872/)，绵羊可能另有自动易主任务。编号 594 的标记 0 和 2 均保留文件中的初始主人，之后按模拟器家畜模块近似。标记 1、3 以及尚未支持的组合会阻止开局。
- 场景中已有的 448 号侦察兵即使受原席文明禁用，也只按原标签、原席位和坐标预放。生产、普通生成和科技限制不变。仅支持已确认的 1.59 组合。编辑器和原版开局时的兵种替换仍需另行校准。
- 1.59 中已失效的中立装饰 1358 只保留来源。无驻军、无储量和额外规则的失效 411 号树，仅在同一坐标有对应活树时排除重复木材和阻挡。不能用这一例外忽略其他树或单位。

### DE 188329 实录复测

在 [aoe2-squire 的公开实录](https://github.com/chris-h-sg/aoe2-squire/tree/9c7bc1a88da2be0de9919e366f78631a4bf75094/test_bench) 里挑选 `game1-castle-vs-ai.aoe2record`。这份录像使用 188329 和 68.9 存档格式，地图编号 190，地图种子 848861309。测试使用录像里已经生成的 120×120 布局，不能据此认定用同种子运行 RMS 就能还原。只导入人物、建筑和库存等初始值。双方控制器由用户新选，任务、历史动作和玩家账号均不导入。

- 在 [mgz 新版字段的公开讨论](https://github.com/happyleavesaoc/aoc-mgz/pull/147) 基础上，适配三个已观测的头部版本。读取大厅种子时交叉核对设置修订号、尺寸、人口、视野、锁队标志、消息长度和尾段边界。无法确认唯一位置时保留未知值，地图种子为 0 也需完整校验。
- [快开地图的额外村民和视野对象](https://www.ageofempires.com/news/a-sneak-peek-at-new-content-coming-to-age-of-empires-ii-definitive-edition/) 在本次实录里涉及编号 1875、1876 和 1874。额外村民按普通村民保留，开局工作由新 AI 决定。332 和 1874 只保留原始记录。视野使用本局实际单位，未复现原局临时开图。鲸鱼的海上采金不受支持，保留原始储量并阻止启动。参见 [海洋资源更新](https://www.ageofempires.com/news/age-of-empires-ii-definitive-edition-update-169123)。
- 若录制开局中有村民或家畜位于城镇中心下，且各城镇中心的 618 附属对象位置符合已观测模式，沿用 4×4 禁建区，暂按该部件所在的 2×2 阻挡通行。其余部分允许通过，保留实体原始坐标。这个估计有意单列为 `tc_courtyard`。它还需要在原版分方向测量，不能用于正式训练。未启用此规则的地图仍使用原来的建筑碰撞。

- 同一来源的 `game2-fast-pauses.aoe2record` 也属于 188329，地图种子 84563511。根据[悬崖对象定义](https://github.com/aoe2control/AoE2RMSIDE/blob/89ca58efa3d8eb9d3284755abe675521d62cfd4e/crates/rms-content/data/aoe2de-101.103.57257-native-bindings.json)与六份实录中的相邻朝向，将能双向匹配的悬崖部件之间的格子设为阻挡。未确认的编号和意外携带资源的部件会报告。两端斜角和通行边界尚未实机校准。
- 录像保留原始生命、状态、朝向和驻军编号。未知状态与开局驻军会阻塞。第一份录像的拜占庭城镇中心和房屋生命分别为 2640 和 605，转换档的基础值为 2400 和 550。
- 重新导入匹配的 188329 录像时，预览会显示 `byzantine_hp`、`health_109` 与 `health_70`。只对 68.9 格式、非自定义、非全科技、非极速、所有文明可识别、全部从黑暗时代开始、含拜占庭的局，启用[两种建筑的诊断修正](../sim/maps/health.py)。保留当前生命，包括不满血的建筑。超过本席修正上限时拒绝开局。普通局、旧地图库条目、其他建筑和转换档本身均不改动。
- 修正局显示两个指纹。`rules` 为原始转换档，`effectiveRules` 为生效规则，地图库与恢复点绑定后者。旧条目要从原文件重新导入，使用新的地图指纹。后续按各时代基础值计算 +20%、+30%、+40%，来自[开发团队的文明说明](https://www.forgottenempires.net/strategy/age-of-empires-ii-strategy-center/byzantines)，没有同一构建的升代画面对照。不能将这些修正作为已校准正式档。

### 从地图到推演

1. `sim.maps.binary` 或 `sim.maps.rms` 读取源。地图库保存内容寻址的 `sim.fixed-map.v1` 文档，内含 `sim.scenario.v1`、地形编号、规范化原对象、原玩家设置、动物与遗迹标记、开局位置和差异。二进制原文件、聊天、账号与原始脚本不写进地图库。规范化数据也应保密。
2. `sim.maps.projection` 识别资源和实体。复合城镇中心的子对象归入主建筑。未知对象、地形、无城镇中心、无法表示的储量、坐标和外交等会阻塞开局。按原因计数并保留最多 4 个定位示例。原始文件 64 MiB、解压内容 128 MiB、原始对象 60,000、地图 250,000 格、非树木单位与资源合计最多 4,096 个，加入阻挡树后总量最多 8,192 个，未放宽动态单位限制。RMS 主文件加最多 64 个依赖合计 2 MiB。
3. `sim.maps.setup` 直接调用 `scenario.reset`，使用 `Grid` 的高程、地形、森林和建筑阻挡。地形纹理按通行类别显示，海滩和浅滩近似为陆海可通行且不能建造的格。坡线来自相邻高程，尚未逐格标定原版坡形、悬崖边缘、碰撞半径、单位朝向或模组属性。开局使用征服胜利。
4. 动物保留原编号、位置、归属与可得数量。导入的家畜按原对象标签绑定现有食物源，开局沿用原席位和中立归属。主人可以看到自己的家畜，家畜不额外揭开周围地形。之后认领和移动沿用模拟器逻辑。早期已导入的文档若没有归属绑定，保留旧行为，须重新导入源文件才会采用新绑定。RMS 仍按生成规则认领。不叠加野生动物生成。猛兽和遗迹目前仅标出来源位置，不执行袭击、赶鹿、引猪、遗迹拾取或胜利逻辑。
5. 全图预览和裁判可查看地图。AI 只得到自己的探索记录、可知资源和单位视野。没有侦察到的地形在策略网格中暂作普通低地，不能由此获知真实海岸、森林或高地。敌方未知出生方向以地图中心作为探索目标。真实世界负责物理通行和碰撞。局部视角隐藏未探索地形，记住已知地形。Studio 是本地裁判工具，允许切换回全图，不能用作隔离不同用户权限的联机服务。
6. 地图库在 `AOE2_DATA_DIR\maps`。回放和恢复点在 `AOE2_DATA_DIR\simulations\studio`。不要编辑指纹记录，恢复原样本和对应代码或使用新的独立目录重新导入。录制和诊断不用训练接口。

在玩家视角下，重连或刷新时发往浏览器的固定地图地形也按该席位的已探索格过滤。未探索格用普通低地占位。选择全图可回到裁判视角。

### 固定图脚本视野与远处施工

- 使用固定图探索记录的内置控制器会在建筑中心进入视野时核对整块占地。还有未探索格时，优先走到能看见最多未知格的外侧位置，下一次决策重新选址。该操作只查询本席视野记忆。已探索不等于目前可见，移动中的单位仍可能挡住工地。显式要求当下全地基可见的 `survey_building` 保留更严格的条件。普通无探索记录的地图不启用这项勘察。参看[四号席的市场](maps-validation.md#市场下单前还差一格)。
- 使用导入地图的脚本席位每拍更新本席当前可见格和历史探索格，使用格心和允许共享的视野。PER 的 `up-point-explored` 按当前可见、已探索和未知分别返回 15、128、0。资源代码 22 与地图库的探索格计数共用这份记录。数值含义沿用当前模拟器，仍需在家中用同版游戏校准。
- 格心落在视野圆周附近时，每行两端与世界使用相同的平方距离比较。修正前的 `83c7a0e` 中，用实录 A、对局种子 771、时限 5,400 秒、Immortal 在二号席复测，第 1,890 拍的 (113, 113) 和第 2,148 至 2,196 拍的 (65, 107) 共漏报 10 次，含 1 次条件真假变化。不能把坐标先舍入，也不能把视野半径加大。测试同时覆盖格心刚好在视野外的情况。
- 精确路径查询与远处施工先使用本席已见地形、树木和已知建筑。施工候选还要排除当次已预留的占地。查询用的临时开门状态不转给施工。工人途中获知目标格有阻挡时重新选点，保留原工地、截止时间和预留成本。找不到候选位置时记录 `approach_unreachable`，只有执行序号仍属于该次施工的移动才能撤销。每人仍最多尝试八个近处候选点，不能据此断定整片区域不可达。
- 在真实 Immortal 执行社区 `arabia_extra_gold.rms` 的六席诊断局时，旧版 `cbc0c07` 的五名村民收到指向已知树格的伐木场施工移动。复测时导入地图种子 1、尺寸 120、人数 6，按座次交替选择凯尔特和埃塞俄比亚，使用对局种子 771，首席为 Immortal，其余使用内置 AI。在修复前后的前 512 拍，分别核对 9,471 和 8,959 次探索点查询，与本席格心视野不符的次数分别是 812 和 0。查询数含重复访问。这里比较的是模拟器内部一致性，不能推断与原版的差距。
- 固定图上，指定的陆地建筑中心进入视野后，还会检查整个占地的探索记录。缺格时在已知可走区域尝试勘察，发现树木、已知建筑等阻挡时取消该次预留。记忆中的建筑占地会影响下一次选址，移动单位的旧位置不作永久阻挡。未接受建造不会扣取世界库存。
- 对向未知工地的移动，3 秒未前进时，用本席的地图重查路线。隔岸需要继续探路时，只走一段已探索路径。若落脚点比本次最近位置离工地远逾 1 格，停止本轮绕行，等待沿途或工地有新探索、更近的工人出现或原预留到期。不会延长原截止时间。

- 小场景回归可运行 `python -m unittest sim.tests.test_maps_builders -v`。该项检查可走落脚点、视野变化、途中重选、预算、手动接管与脚本查询。仍要用实际脚本和原图重新开局，旧版的恢复点只能交给原版本处理。

### 固定图上以树木为目标的集结点

[官方 185872 更新说明](https://www.ageofempires.com/news/age-of-empires-ii-definitive-edition-update-185872/)区分集结命令的目标对象和位置。导入地图的 PER 席位把城镇中心集结点设在本席已知的树上时，模拟器现在保留该席的资源编号。新村民按原有经济系统寻路、采集和交付。只给坐标仍然执行移动，其他对象保留原有近似处理。设置改为地面、清空集结点或建筑消失时清除目标。已知耗尽时不向旧树桩自动派人。普通队列仍保留命令冲突规则。这个处理在脚本中记录为 `order:fixed-tree-rally`，未核验其他资源、原版拥堵和耗尽后的自动改派。

复测使用实录 A、对局种子 771、时限 5,400 秒、二号席 Immortal。旧版 `a428e69` 第 446 和 448 拍收到指向同一已知树的命令，却只保存了坐标。第 492 拍出生的村民连续 276 拍停留在出生点。新局中同一村民第 493 拍开始移动，第 529 拍携木，第 578 拍向城镇中心交付 10 木。第二人第 645 拍交付 7 木。第 3 人在采到木材前被脚本改派。只统计改派前的实际入账，不能从这组数推断整局产量差。建议分别用每版原程序回放，检查第 512 拍的状态，并在集结命令和出生之间恢复。

```powershell
& $py -B -X utf8 -m sim.maps play $m.id --ai immortal,builtin --swap 1,2 --seed 771 --limit-s 5400 --ticks 1100 --checkpoint 470 --save --ack-diagnostic
& $py -B -m unittest sim.tests.test_maps_rally sim.tests.test_maps_pair sim.tests.test_host_rally
```

### 村民收到走向树格的点移动

从固定地图开局，PER 发出动作号 1 的 `up-target-point`。如果目标格在本席的地图记忆中有树，陆地采集者会尝试走到离该格中心最近的已探索空地，范围以该单位的视野为限。这个近似会记录 `order:fixed-tree-edge`。若没有本席已知且能到达的落脚格，保留失败原因 `no_eligible_direct_order`。本席尚未发现的树、采集命令、建筑集结点和普通士兵走原有逻辑。抵达空地不会给工人添加伐木任务。脚本需要另行下达采集指令。

动作 1 发出时目标仍未知、世界确认了该条命令的执行序号、脚本允许近似时，固定图上的陆地采集者还会复查后续进展。`order:fixed-tree-stall` 记录至少 3 秒未动后针对已知林木的一次处理。`order:fixed-forest-detour` 记录空手村民的一次近距离探路持续偏离，脚本可在下次扫描改派。后者限原目标距离不超过两倍视野，实际距离已比出发时多一个视野以上且目标仍未探索。起点和当前位置的直线都需仅被已知树木阻断。若客户端重新发令，哪怕目标相同，旧指令也不再接管。参见[真实密林复测](maps-validation.md#村民一直移动却没有收入)。

固定图中的 65 号鹿和 48 号野猪仍按静态狩猎点扣减食物。只有原文件的对象引用、状态、位置和投影对应时，本席已发现的资源才能按具体物种进入 PER 查询。其他猎物保留通用来源。它们不会自行受惊或追逐，不能据此认定赶鹿、引猪或驻军射击已实现。

纯 Python 普通点移动只在同一拍的规划阶段复用相同已知网格、版本、起点格、精确终点、介质和朝向的绕行结果，每个单位仍持有独立路径。请在新目录保存对照局，继续用原程序读取历史恢复点。实图测试只读取本地持有的上述黑海编辑器文件。缺少游戏材料时，末项会跳过。

```powershell
$env:AOE2_TEST_PROFILES = $env:AOE2_PROFILE_DIR
$env:AOE2_MAP_EDITOR = 'D:\Private\Black Sea__s000.aoe2scenario'
& $py -B -X utf8 -m unittest -v sim.tests.test_maps_rally.MapTreeMoveTest sim.tests.test_path_invalidation.InvalidationTests sim.tests.test_maps_local.RealEditorOpening.test_black_sea_worker_approaches_known_tree_without_harvesting
```

## 复测入口

```powershell
& $py -B -m unittest sim.tests.test_maps sim.tests.test_maps_http
$env:AOE2_TEST_PROFILES = $env:AOE2_PROFILE_DIR
$env:AOE2_MAP_SAMPLES = 'D:\Private\map-fixtures'
& $py -B -m unittest sim.tests.test_maps_local
$env:AOE2_MAP_RECENT = 'D:\Private\recent-recordings'
& $py -B -m unittest sim.tests.test_maps_modern
$env:AOE2_MAP_RMS_CASES = 'D:\Private\community-rms'
$env:AOE2_MAP_TRIG = 'D:\Private\Math Trig July 2026.rms'
& $py -B -m unittest sim.tests.test_maps_rms
# 可选，两个变量只指向有权使用且与测试清单相符的公开实验目录
$env:AOE2_MAP_DE_STUDY = 'D:\Private\de-study'
$env:AOE2_MAP_LAYOUT_CASES = $env:AOE2_MAP_DE_STUDY
& $py -B -m unittest sim.tests.test_maps_editor_cases sim.tests.test_maps_layout
```

公开合约测试使用替身。真实输入测试要求自行放置 [aoc-mgz 公开测试集](https://github.com/happyleavesaoc/aoc-mgz/tree/2592a1b0c548ef94abb9ce91be61ed093e5b8994/tests/recs) 的 `de-62.0.aoe2record` 并验证摘要。另可放置 [chapter_1.aoe2scenario](https://github.com/ptazithos/aoe2-probe/tree/7a960162d4c468b662fb01eb1fd765aa29adffdc/resources) 和 [simple_arabia.rms](https://github.com/kroffske/aoe2-rms-with-llm/tree/c67eed8fe84ab09b0992a40ff146291ec8fd1d91/maps)。跨进程 AI 测试读取 `AOE2_STUDIO_AI` 和可选的 `AOE2_MAP_AI` 注册键，默认 `immortal`。缺材料时用例跳过，不能据此判定通过。 新版测试单独读取 `AOE2_MAP_RECENT`。只提供主样本即可跑 188329 固定图。对照 6 份公开实录时，将 [test_bench](https://github.com/chris-h-sg/aoe2-squire/tree/9c7bc1a88da2be0de9919e366f78631a4bf75094/test_bench) 和 [mgz PR 147](https://github.com/happyleavesaoc/aoc-mgz/pull/147) 中的目标文件按 [测试清单](../sim/tests/test_maps_modern.py) 命名，并逐一核对 SHA-256。

网页改动在 `studio` 中运行 `npm ci`、`npm test`、`npm run build`。对一个**空的隔离数据目录**启动 Studio，在另一终端设置 `STUDIO_TEST_URL` 为打印出来的回环地址、`AOE2_MAP_SAMPLE` 为上述实录文件路径、`AOE2_MAP_AI` 为控制器键，再运行 `npm run test:maps`。可附加 `AOE2_MAP_SOURCES` 目录、`AOE2_MAP_BLOCKED` 剧情场景、`AOE2_MAP_RMS` 简化脚本、`AOE2_MAP_FULL_RMS` 上述社区示例路径（实测预览与换边）、`AOE2_MAP_UNSUPPORTED` 未支持的 RMS、指向 `examples/maps` 的 `AOE2_MAP_TEMPLATE`（四席选文明、分队、依赖导入与开局）、`AOE2_MAP_DE_STUDY`（可选，包含 `probes` 和 `scenarios` 两个目录，用于中立建筑、密林、零村民警告和带初始工人的对照）以及 `AOE2_MAP_SHOTS` 截图输出目录。测试会真实导入地图、运行两边 AI、保存和恢复，请不要指向正在使用的 Studio。
