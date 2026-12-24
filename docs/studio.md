# Studio 实时演练

在独立模拟器根目录双击 **Studio.cmd**。默认打开本机网页，退出时可关掉启动窗口。可直接点「开始演练」，也可以先在「场景预设」选择空白战场。演练和回放都在本机运行。

![自由布兵和掷矛手基础数据](studio-images/arena.png)

## 两种模式

**自由布兵（Arena）**　先选左侧阵营，再选兵种和数量，点击战场布置。右键结束连续放置。搜索支持中文名和内部编号。框选后可拖动、改所属方、改初始生命、复制或删除。新阵营可以选择队伍、文明、时代、已研究科技、战术和阵型。预设含塔前交锋、远程对射、狭口、舰队和岸堡。地图宽 8 至 192 格，高 8 至 128 格。草地、水域和岩壁会影响实际通行与部署。开场检查占地、水陆、碰撞和每方兵力，最多放 1,500 个对象。

**常规对局**　逐席配置控制器、文明、难度、队伍、起始时代和内置策略。支持独立阵营、组队、2 对 1 等不对称配置。两个模式的界面均接受 2 至 32 席，受地图、对象和脚本自身限制。地图有开阔陆地、海岸和群岛，可调整种子、出生间距、镜像、人口、起始资源和时限。预览使用当前配置实际生成的地图与城镇中心位置，按面板尺寸缩放。地图上限为 250,000 格，尺寸在生成地形前按席位数、间距和地图类型算出，超限时直接提示尺寸并拒绝（如开阔陆地 32 席、间距 50 为 544×544）。采用征服胜利，超时单列未决。

![常规局与可选本机脚本](studio-images/lobby.png)

两种模式共用一份表单和场景 JSON，另一模式专用的字段会被接受但**不校验、不生效，也不逐项提示**。自由布兵忽略 `terrain`、`spacing`、`cap`、`stock` 及席位的 `strategy`、`difficulty`；常规局忽略 `rows`、`units` 及席位的 `tactic`、`formation`、`techs`。例如常规局填写 `techs` 不会预先研究科技。直接使用控制协议时请自行核对，未知字段名仍会报错。

| 控制方式 | 作用 |
| --- | --- |
| 空格 | 开始、暂停或继续 |
| 0.25×、0.5×、1×、2×、4×、8×、16×、最大 | 改变推进速率。右下角显示实测速率，实际值受机器负载和脚本复杂度影响 |
| 单步 / 下一决策点 | 暂停时推进一拍或前进至最近的决策边界 |
| 滚轮 / Alt 拖动 | 缩放和平移，点选单位可检查当前行动、目标、冷却与队列 |
| Ctrl+D / Del / Ctrl+Z / Ctrl+Y | 部署阶段复制、删除、撤销、重做 |
| 暂停 → 全图视角 → 干预演练 | 增援移动单位或拖动已有部队，不扣资源，回放写入操作记录 |
| 时间轴 / 数据统计 | 查看当前视角最近的观测。继续运行从当前世界状态出发，不会覆盖历史 |

模拟器每秒推进 4 拍自由布兵或 2 拍常规对局。每拍先收集所有到期席位各自可见的观测，再统一提交指令、处理各自的回执并推进物理状态。倍速只控制时间调度，显示和回放允许减少采样。运行中切换到玩家视角只接收该席的实时观测。此工具面向本机裁判，存在初始场景及全图回放，不能用作保密的联网玩家端。

## 数值和难度

两个模式共用本地 Build 188329 的联合转换档。经济配置提供资源、工种、文明和开局。战斗配置提供攻击前摇、弹道、范围伤害、6 种额外攻城单位与 5 项科技。常规局保留经济及地形高差，自由布兵关闭开局经济。规则含 143 种单位或建筑、113 项科技、56 个文明。升代单独配置，因此有 110 项非升代科技列在面板。选兵时可查基础数值。开局后的攻击、护甲和生命取当局单位属性。命中率不等于对移动目标的实测命中率，飞行、散布、碰撞和伤害分布仍需校准。

- 内置经济策略有六档难度，对应约 10、6、3、2、1.5、1 秒一次决策。“极限”表示内置策略的最高频率，不代表官方极限的实际水平。
- 可选 PER + XS 包收到本席难度符号，每秒扫描一次。符号与运行期 `difficulty` 条件的名称一致，对应关系见下表。本机导出的 AB-Core 0.6.0、AB-NetK 0.7.5 使用实验近似和辅助派工。受限操作可在决策详情查看。脚本出错会显示席位、时刻和原因，停止演练。不会换用内置控制器接手。
- 席位文明是唯一来源，预览、世界、脚本符号、回放和报告都使用它。清单用 `civ`（或 `defines` 中的 `…-civ`）指定文明时，席位必须明确选择同一文明。「通用」或其他文明会在建局前拒绝并说明原因，不会自动代选。界面在切换到该脚本后只列出这个文明，原席为「通用」时会预选它。原席已选其他文明时保留原值并提示「请重新选择文明」，须手动改选。清单文明不在转换档内时 Studio 拒绝启动。未指定文明的脚本可用于「通用」席位，此时不会定义任何文明符号。
- 使用 `require_civ` 的脚本启用时，如原席使用「通用」，界面默认选择已核验的不列颠，可手动修改。现有 55 份文明的特色单位和科技编号通过交叉核对。意大利特色科技的时代仍有歧义，仅限制需要这些编号的脚本。编号核验不保证全部脚本服务可用。
- 开阔陆地、海岸和群岛分别将阿拉伯、海岸、群岛作为 PER 的地图标签。默认地图大小标签按席位数选择，起始资源标签为低资源。自定义库存使用实际输入。标签仅供条件判断，地图生成器和行为模型仍有近似。参见[脚本能力边界](script-host.md)。

| Studio 难度 | 载入符号 | 运行期条件 |
| --- | --- | --- |
| 最简单 `easiest` | `DIFFICULTY-EASIEST` | `(difficulty == easiest)` |
| 标准 `standard` | `DIFFICULTY-EASY` | `(difficulty == easy)` |
| 中等 `moderate` | `DIFFICULTY-MODERATE` | `(difficulty == moderate)` |
| 困难 `hard` | `DIFFICULTY-HARD` | `(difficulty == hard)` |
| 极难 `hardest` | `DIFFICULTY-HARDEST` | `(difficulty == hardest)` |
| 极限 `extreme` | `DIFFICULTY-EXTREME` | `(difficulty == extreme)` |

「标准」在脚本里叫 EASY，依据社区维护的[载入符号表](https://airef.github.io/tables/load-if.html)，未在游戏内核验。

## 安装和数据

界面随 Python 包预编译，运行不需要 Node、GPU 或网络服务。在模拟器根目录执行以下命令安装可选依赖。

```powershell
py -3.11 -m pip install ".[studio]"
```

按照 [Bot 转换工具说明](https://github.com/Halo103109/AOE2_BOT/blob/main/docs/studio.md) 从已核验的本机输入导出一次。或将已有的配套文件放在 `data/profiles/live-v1/`。需要 `rules.json`、`openings.json`、`systems.json`、`lookup.json`。开启需要文明编号的脚本时还需要 `civilizations.json`。仓库不发布这些文件。使用其他路径时修改本机 `.env`，也可显式指定参数。

```powershell
py -3.11 -B -E -X utf8 -m sim.studio --profiles D:/sim-data --data-dir D:/experiments
py -3.11 -B -E -X utf8 -m sim.studio --builtin-only --no-browser --port 8621
```

- 路径优先级为命令行、环境变量、本机 `.env` 和默认目录。相对路径从工作目录解析。指定 `AOE2_PROFILE_DIR` 时填写 `live-v1` 的父目录。Studio 总会验证规则、机制和索引，找不到或不匹配时拒绝启动。仅载入当前规则和机制匹配的 Studio 回放。
- 在已配置工作目录中，`sim`、`sim.viewer`、`sim.armies`、`sim.session new`、`sim.per`、`sim.batch`、`sim.matrix` 的新任务和 `sim.timeout_report` 也使用转换配置。不同的自定义输入不能混入。历史回放、专用基准、未配置的旧版无界面入口和低层 Python 库保留原有兼容性，不能直接作为本次演练验收。调用低层库时显式传入 `sim.converted.load("match")` 或 `sim.converted.load("arena")` 返回的规则和配置。
- 可在 `AOE2_STUDIO_AI` 或 `--ai-config` 指定可信的本地脚本清单。清单键为控制器代号，值含 `label`、`root`、`entry`，可选 `per_root`、`xs_root`、`defines`、`sha256`、`approximate`、`gather`、`civ`、`require_civ`。根路径相对清单解析，压缩包可指定摘要。网页只接收代号。用 `--builtin-only` 可跳过本机清单。
- 服务只监听 `127.0.0.1`，默认随机端口，只允许一个控制页面。意外关闭页面会暂停，重新连接同一个地址可以继续。关闭服务前请保存。

## 回放与验证

「保存场景」导出可编辑的开局 JSON。「暂停并保存」、对局结束或返回配置时写入全图回放，默认目录为 `data/simulations/studio/`。回放库显示最近 100 个文件，保留设置、结果、干预记录、初末状态摘要和采样帧。初始采样每 0.25 秒一次自由布兵、每 2 秒一次常规局。达到预算会降低采样频率并保留开头和结尾。回放用于观察，不作为恢复任意时刻世界状态的存档。

![岸堡演练兵力统计](studio-images/statistics.png)

开发验证使用临时输出目录，避免把测试回放写入个人对局库。第一组命令从模拟器根目录执行。第二组在另一个终端设置上一步输出的本机地址，使用安装的 Chrome 或 Edge。可用 `STUDIO_BROWSER` 指定浏览器程序。

```powershell
$env:AOE2_TEST_PROFILES=(Resolve-Path data/profiles).Path
py -3.11 -B -E -X utf8 -m unittest sim.tests.test_studio_live sim.tests.test_studio_http
Set-Location studio
npm ci --ignore-scripts
npm run build
npm test
Set-Location ..
py -3.11 -B -E -X utf8 -m sim.studio --no-browser --data-dir (Join-Path $env:TEMP ([guid]::NewGuid()))
```

```powershell
Set-Location studio
$env:STUDIO_TEST_URL=Read-Host '本机临时演练地址'
npm run test:e2e
```

界面美术由本项目用代码绘制。前端包的许可说明包含在 `sim/studio/static/notices.txt` 内。

### 比较 Studio 与批处理的终态

在模拟器根目录运行。公开回归使用随仓库发布的规则，不读游戏数据：
```sh
python -B -m unittest -v sim.tests.test_studio_parity.Portable
```
这会通过真正的 `sim.batch` 命令行，比较固定种子 37、三席 2 对 1 的常规局与自由布兵，各跑正向和镜像；用 Studio 的逐拍驱动组件独立推进，逐场对照最终世界摘要。另查缺档和错误规则时 Studio 进程在公布地址前退出。公开回归不认定联合转换档可用。

安装 Studio 可选依赖后，再运行公开替身联调：

```sh
python -B -m unittest -v sim.tests.test_studio_packages sim.tests.test_studio_standin
```

它把随仓库发布的规则、开局和示例机制排成 `live-v1` 目录，只在测试进程内替换固定摘要，然后启动真实服务。内容包括 12 场常规局与自由布兵的 WebSocket 推进、回放读回及正反向批处理对照，各文件缺失或错误时在监听前退出，以及难度、文明、实际造价和地图预算。产品代码没有对应开关，未修改的入口仍会拒绝这份目录。**替身通过不代表真实 Build 188329 可用**，也不替代 `Joint`、`Live` 和 `Transport` 中需要真实档内容的断言。

有合法本机联合档时增加以下验收。需要安装 Studio 可选依赖，环境变量取 `live-v1` 的**父目录**：

```powershell
$env:AOE2_TEST_PROFILES=(Resolve-Path data/profiles).Path
python -B -m unittest -v sim.tests.test_studio_parity.Joint
```

它启动与 `Studio.cmd` 相同的 Python 入口，读取首页和目录，用控制页面的 WebSocket 协议逐拍推进四场，再经 HTTP 读回保存的回放。常规局对照批处理的 `match`，自由布兵对照 `armies`（不是采用另一套默认部署的 `arena`）。在全图视角下逐字段比较回放首末帧与相应的 WebSocket 实时帧，不只比较拍号；另核对规则、两套配套机制、队伍、胜负、玩家统计及终态摘要。新进程和回放使用临时目录。这是服务协议验收，不替代浏览器点击测试、完整对局、可恢复的进程存档或游戏内标定。输出 `skipped` 表示未验，不能记作通过。
