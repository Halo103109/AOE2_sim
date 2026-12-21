# AOE2 Sim 战局观察室

[查看器](viewer/) · [模拟器](README.md) · [隔离与交互测试](tests/test_viewer.py)

用 Python 3.11+ 和标准库生成一个可离线打开的 HTML。地图、几何标记、每帧观测和操作控件都在同一文件中。页面不访问网络、不读游戏资产、不运行训练程序。它显示模拟器的定时采样，无法代替决定版实测。

[混战回放与弹道对照](combat.md)介绍如何显示在途弹、落点与光环。裁判层使用每拍的即时状态，采样过稀会看不到短暂的效果。需要精确计数请同时使用 `--trace` 的对局结果。

## 生成示例

在包含 `sim/` 的目录运行。下列命令只写新文件，不会启动窗口或游戏。输出路径已存在时换新名称。

```powershell
py -3.11 -m sim.viewer arena --left knight:6,crossbowman:5 --right pikeman:7,archer:6 --right-ai focus --terrain choke --seconds 60 --seed 771 --output build/viewer/arena.html
py -3.11 -m sim.viewer arena --left knight:4 --left-civ cavalry --left-age 3 --left-tech bloodlines --right knight:4 --right-civ maritime --rules sim/standard.json --seconds 60 --seed 771 --output build/viewer/arena-civs.html
py -3.11 -m sim.viewer match --teams 1,1,2 --strategies rush,boom,balanced --terrain coast --spacing 28 --seconds 1800 --every 5 --seed 771 --output build/viewer/coast-2v1.html
py -3.11 -m sim.viewer match --teams 1,1,2 --civs agrarian,-,cavalry --ages 1,2,3 --strategies rush,boom,balanced --terrain coast --rules sim/standard.json --seconds 600 --every 5 --seed 771 --output build/viewer/coast-civs.html
py -3.11 -m sim.viewer scenario sim/examples/shore.json --output build/viewer/shore.html
py -3.11 -m sim.viewer scenario sim/examples/shore.json --seat 2 --output build/viewer/shore-seat-2.html
```

- `arena` 使用自选兵种、数量、科技和控制器，可用 `--left-civ`、`--right-civ`、`--left-age`、`--right-age`（默认时代 4）分别指定双方文明与时代。可选开阔地、窄口、海面与岸线。双方按当前竞技场规则交战。
- `match` 接受队伍与策略列表，并支持按席传入 `--civs`（逗号分隔，`-` 表示不指定文明，保留槽位并拒绝空槽；首位为 `-` 时写成 `--civs=-,cavalry`）与 `--ages`（每席正整数，不超过开局档支持的时代数）。上述例子有三席，两席结盟。每个独立阵营用 `-` 表示，例如 `--teams=-,-,-`。队伍数量和成员数由输入确定。可用 `--openings` 选择外部开局配置。
- `scenario` 使用 [sim.scenario.v1 示例](examples/shore.json) 中的地图、单位、命令、时钟与席位。`--seconds` 可以提前截断。没有额外自动控制器接管。
- 各模式都支持 `--rules <文件>` 传入 `sim.rules.v1` 规则。默认使用[参考规则](reference.json)。文明键只在当前规则中有效（例如示例中的 `agrarian`、`maritime`、`cavalry` 仅存在于 [standard.json](standard.json)，默认参考规则未定义文明）。较高的起始时代仅设定该席时代并生效对应规则内的升代技术，不代表自动解锁全部单位，也不会绕过文明禁用或建筑与科技前置。命令参数见 `py -3.11 -m sim.viewer arena --help` 等各自的帮助。

## 数据来源和对局趋势

在页面顶部切换“战局地图”和“数据统计”。下拉框和表格列名都能切换指标，停留在曲线上查看数值，点击图表跳到最近的采样时刻。折线按实际模拟时间排列。采样间的连线只帮助阅读，缺失的帧不参与统计。切回地图会保留播放时刻和观察视角。

- 规则来源按完整的规则内容指纹识别。内置参考档和扩展示例档带有简化参数。标有 DAT 188329 的转换档使用已核对的本机数据和模拟器支持的映射。基础模板仍受文明、时代与近似机制影响。未识别的档案显示“来源未核实”，文件名不作证据。
- 采集设置另有指纹，包含采集工种和田地绑定。导出记录的 `rules` 和 `harvest` 字段可分别核对两项指纹。例如常规 DAT 单位规则配内置 `combined.json` 时会显示“常规转换档 · 示例采集”。“通用采集”表示没有启用分工采集模块。旧记录没有采集字段时保持原标注，无法据此确定工种设置。“采集来源未核实”表示设置未登记。标注只核对输入来源，不能认证外部记录或证明实机精度。
- 工种转换档同时核对单位规则和采集指纹。两者都匹配时显示“工种采集 · 待实机校准”。切换到示例采集或改动田地绑定后，界面会分别显示两个来源。对局中的具体数值还取决于席位的文明、时代、已完成研究与工作地点。
- 兵力统计有攻击力、无建筑占地且不承担采集的单位，包含驻军和载具中的战斗单位。战船是兵力的子集。采集单位包括村民和渔船。战损只累计符合兵力定义的损失。总损失包含经济单位和建筑。船内和驻军各自统计采样时占用的空间，无法据此推算登陆次数。旧帧缺字段时隐藏相应的指标。
- `--stats` 默认打开最后一帧的数据页，播放会从头开始。网址末尾加 `#map` 或 `#stats` 也可以选择初始面板。`--highlights` 在裁判时间轴上标记首次采样到的升代、战损、战船、船坞、运兵和冲车等变化，并标出采样兵力峰值。需要精确时刻时使用下文的显式事件标记。单席导出拒绝 `--highlights`。
- 对照示例使用相同的种子和开局。第二条命令需先按项目资料准备本机常规转换档。两局都使用开放规则，没有选择特定文明。两种规则可能得到不同赢家。

```powershell
py -3.11 -E -S -B -m sim.viewer match --teams 3,7 --strategies rush,boom --terrain open --seed 77 --seconds 4200 --openings sim/combined.json --every 3 --stats --highlights --rules sim/standard.json --output build/viewer/open-demo-77.html
py -3.11 -E -S -B -m sim.viewer match --teams 3,7 --strategies rush,boom --terrain open --seed 77 --seconds 4200 --openings sim/combined.json --every 3 --stats --highlights --rules build/sim-data/catalog-v1/match.rules.json --output build/viewer/open-catalog-77.html
```

## 看什么

1. 拖动时间轴或按左右方向键逐帧查看。空格播放或暂停，切换播放倍速不会重跑模拟。时间按游戏秒显示。结束时区分达到时限、采样结束和出现胜负。
2. 点选地图上的单位、建筑和资源，或使用右侧对象下拉框。可查看生命、施工、运输、命令与排队。菱形表示骑兵、箭头表示远程兵、船形表示船，资源用树形、矿石等标记。用加减按钮缩放，放大后可拖动地图，全图键复位。
3. 选择本席时，暗色区域表示当前视野外。视野复选框控制所选己方对象的视野轮廓。关闭它也不会显示隐藏敌军。同盟视野依照该局的外交与共享规则投影。视角变化或目标离开视野后，旧选择不会保留其详情。
4. 地图包含高程（`grid.heights`）、浅滩（`=`）或悬崖（`#`）时，画布与下方图例仅在对应数据存在时展示地势分层、浅滩渡口与悬崖阻挡；平图与旧记录保持原有显示。存在动态森林阻挡时，画布与图例按帧同步展示树木阻挡变化（单席视角中视野外的已知记忆格会随战争迷雾变暗）。
5. 席位统计显示食物、木材、黄金、石料、人口、时代、在场部队和训练队列。训练数为累计产出，排队数是当前队列长度，损失为累计死亡或被摧毁的对象数。长列表可滚动。驻留在其他对象中的单位不重复画在地图上。
6. 有标记的记录在裁判视角下显示“关键事件”。点一个事件会暂停并跳到该帧。左右小按钮依次查看，事件栏可以横向滚动。高亮的是当前或最近经过的事件。切换到任一席位后会清除事件文字、按钮和额外裁判帧。如果刚好在两帧之间，回到本席最近的上一帧。

**向别人提供单席观测时，应直接用 `--seat` 导出。** 默认文件有完整裁判信息和各席观测，切到某一席后，其他视图仍存在文件内。带 `--seat` 的文件从生成阶段只保留指定席位，没有裁判层或其他席位的库存、队列和损失。公共地表（`terrain`）与非零高程（`heights`）按模型设定公开；动态森林仅在非空时按帧输出——裁判视角取 `grid.forest`，各席仅取该席记忆层 `world.routes[seat].forest`，不导出其他席位记忆、未见森林或全局修订号，为空时不增加字段或可见性标志。仅导出 `View.visible` 中的当前接触和本时刻更新的资源。敌军使用本席接触句柄，不包含裁判编号、私有命令、升级数值或藏兵信息。己方生产与死亡统计按本席单独汇总。

## 采样和验证

`--interval` 决定控制器观察间隔。改变它可能影响模拟结果。`--every N` 仅每 N 次观察留一帧，始末帧总是保留，不改变控制频率。快速命中、转向和短暂接触可能发生在两帧之间。图标大小为辨识调整过，不能据此量射程。帧数据超过 64 MiB 时需缩短片段或增大采样步幅。

外部工具也可调用 `sim.viewer.capture(world, controllers, interval=1, every=2, seat=2)`，再将返回值交给 `sim.viewer.save(record, "report.html")`。采样通过 `sim.run.run(sample=...)` 推进传入的世界。如需保留初态，请先分支。

### 可选的裁判标记

标记只附加到已经采集的裁判记录。以下例子只依赖 `sim/`，不执行外部策略。时间单位是仿真步数，需使用真实存在的帧，不能把 9.75 秒发生的事件填到 10 秒帧。

```python
from sim import Grid, Slot, World, viewer

world = World(Grid.plain(18, 12), [Slot(2), Slot(5)], hz=4, limit_s=8)
world.spawn(2, "knight", (5, 6))
world.spawn(5, "pikeman", (10, 6))
record = viewer.capture(world)
tagged = viewer.marked(record, [
    {"tick": 0, "label": "初始位置"},
    {"tick": 16, "label": "观察第 4 秒", "note": "切换席位，比较双方可见目标。"},
])
viewer.save(tagged, "build/viewer/marked.html")
```

- 每份记录可附加 1 至 64 条标记。时间为严格递增的整数，标题 `label` 最多 24 个字符，可选的 `note` 最多 96 个字符。两者只接收单行可打印纯文本。无裁判层的记录拒绝标记，直接写入 `markers` 也会在导出时复核。
- 若需查看常规采样之间的瞬时事件，可由采集工具在实际时刻增加一帧，只保留该帧的 `views["ref"]`，并附上同刻标记。首尾帧和普通采样仍要包含全部原有席位。额外裁判帧不会出现在单席时间轴。使用 `--seat` 时应在源头只采集本席常规帧。
- 当下令立即改变位置时，应核对采样发生在下令前还是下令后。例如卸载命令当场生效时，要在接单后取图，才能看见刚走上岸的部队。与原始记录复核时仍按原实验的时序比对指标。

```powershell
py -3.11 -m unittest sim.tests.test_viewer -v
```

浏览器检查需要显式指定本机 Chrome 可执行文件。测试使用临时独立配置和自生成页面，以无界面模式检查桌面与 390 像素窄屏的视角隔离、资源选择、曲线跳转、时间轴、缩放和播放。不会连接现有用户窗口。

```powershell
$env:SIM_VIEWER_CHROME = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
py -3.11 -m unittest sim.tests.test_viewer.ViewerBrowserTests -v
```
