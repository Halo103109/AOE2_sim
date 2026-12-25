# 在模拟器里接入本地 PER

`sim.per` 是实验性的 PER 子集解释器。复制整个 `sim/` 到空目录后，可以用 Python 3.11 标准库运行。只读取显式选择的本地文本，控制器只接收本席 `View` 并返回 `Order` 元组。当前核验覆盖合成脚本和本项目自研的 0.5.6 包。官方 AI、Immortal 和完整 Genie 运行语义均未验证。

## 从命令行检查

在包含 `sim/` 的目录运行。下面的合成脚本只申请训练村民。默认检查语法、对象与能力缺口，显式给出 `--seconds` 才实际执行。示例使用新文件名。

```powershell
'(defrule (can-train villager) => (train villager))' | Out-File -Encoding utf8 -NoClobber sample.per
py -3.11 -m sim.per --seat 2=sample.per
py -3.11 -m sim.per --teams 1,1,2 --seat 3=sample.per --humans 1,2 --seconds 45 --no-auto-gather
```

从本项目根目录可直接核验发行包，不需要解压。第一次检查缺口，第二次接受已列出的近似和缺失项，在标准规则下测接单、付款、交回资源和完工。

```powershell
$entry = '3=candidates/AOE2_BOT-Commanders-056.zip!resources/_common/ai/AB-Control.per'
$sha = 'ecaa67d21be8dd8a112e9639baa7461f925c08357bf8c5d24eb8d65532cffa16'
py -3.11 -m sim.per --teams 1,1,2 --humans 1,2 --seat $entry --archive-sha256 $sha --rules sim/standard.json --seed 56
py -3.11 -m sim.per --teams 1,1,2 --humans 1,2 --seat $entry --archive-sha256 $sha --rules sim/standard.json --seed 56 --seconds 120 --allow-partial
```

- 可重复指定 `--seat 席位=文件`。CLI 的其他席位保持静止，`--humans` 只设置脚本所见的身份。短程执行限 1 至 120 个游戏秒且不超过对局上限。Python 接口可以接管完整对局。
- `--teams 1,1,2` 表示前两席同队，独立席用 `-`。也可用 `--config 文件.json` 传入整个 `sim.match.Match` 的参数对象，例如 `{"teams":[null,7,7],"terrain":"coast","ages":[2,1,1],"rotation":1}`。两者选一。镜像用 `--reverse`，开局表用 `--openings`。
- `--numbers 3,1,2` 表示 PER 的 1、2、3 依次指代模拟器的 3、1、2。默认编号相同。脚本自身只枚举某些玩家号时，需要把实际席位映射进脚本识别的范围。对象别名可由 `--aliases` 指定 JSON 字典。
- ZIP 只读取一个精确匹配的未加密成员，路径使用正斜线。可用 `--archive-sha256` 核对归档，校验值由调用方提供。同一命令的 ZIP 共用一个预期摘要。CLI 将单份文本限制在 8 MiB。建议仅选择已授权并核实来源的脚本。

本次示例核对中，`AB-Control` 有 756 条规则、52 种不同操作。第三席在 120 秒内有 3 条建造、5 条训练、9 条采集被接收，0 条被拒，完工两座住房、一座伐木场、四名村民。交回 70 食物和 20 木材。这里的 `accepted` 和 `rejected` 统计提交给内核的命令，完工与交回量见 `summary`。其他席位空闲，此结果只检查接口。不同参数和版本可通过输出中的源文件、规则及开局摘要区分。

## 在普通对局和会话中分配席位

```python
from sim.match import Match, setup
from sim.per import parse, for_match
from sim.run import run
from sim.session import Session

cfg = Match(teams=(4, 4, 8), limit_s=90)
program = parse("(defrule (can-train villager) => (train villager))")
w, bots = setup(cfg, seed=9)
bots[3] = for_match(program, cfg, 3, seed=9)
report = run(w, bots, interval=cfg.interval)
print(report["players"]["3"]["produced"])

# 手动提交前两席命令。新一局使用独立寄存器。
bot = for_match(program, cfg, 3, seed=9, humans=(1, 2), numbers={1: 3, 2: 1, 3: 2})
game = Session.match(cfg, manual=(1, 2), policies={3: bot}, seed=9)
game.step({1: [], 2: []})
print(game.frame(3).orders, game.receipts(3))
branch = game.fork()
```

用 `load(path)` 读取单份 UTF-8 PER，或给 `parse` 传字符串或字节。编译后的 `Program` 可共享。每个席位独享一个控制器。自选规则、开局或镜像时，给 `setup`、`Session.match` 及 `for_match` 传同一组 `rules`、`book`、`seed` 和 `reverse`。地图生成使用同一种子，只给脚本公开地形与出生点。可采资源仍通过每席观察发现。会话复制回调及寄存器，分叉各自演进。会话保存的是可重放的外部命令。恢复历史命令不等于恢复 PER 的内部记忆。

竞技场或手工地图直接使用 `Controller(program, Seat(owner, terrain_rows, starts, teams=teams), rules=rules)`。调用方提供公共地形和出生点。 `starts`、`teams` 均按模拟器席位号索引，允许不连续正整数，队号 `None` 表示独立席。省略 `teams` 时依据每次 `View.allies` 判断关系。地图起点和地形属于此接口约定的公共信息，无法用于要求隐藏出生点的评估。只把本席观察传给控制器，主机随后将返回值交给 `World.issue` 或 `World.advance`。避免重复提交同一拍的结果。

## 覆盖与诊断

`bind(program, rules, aliases=None)` 返回对象映射和 `Coverage`。也可检查 `bot.coverage`。缺失已知对象、事件、只保存数值的战略数和本地消息默认阻止执行。使用 `allow_partial=True` 才会进入相应的降级路径。近似项由 `approximate` 单列，不触发该门槛。未知指令、参数形式、错误对象类别及未经映射的陌生对象始终报错，即使所在规则永远不触发。

| 范围 | 实际执行语义 |
| --- | --- |
| 文件与规则 | 支持 BOM、分号注释、引号文本、顺序声明的标量 `defconst`、`defrule`、条件合取和嵌套 `and`、`or`、`not`。拒绝预处理、导入、跳转、XS 和其他未实现命令。具体允许的参数见 [language.py](language.py)。 |
| 时间与记忆 | 每次观察按源顺序完整扫描一次，更新立即可见。整数目标 1 至 16000，带符号 32 位赋值、加减和比较。支持 `disable-self`、定时器、`game-time`、`up-get-fact` 的 0 和 28。计时使用游戏拍，条件在扫描时检查。异常时整次扫描不提交。相同观察重复调用只返回缓存，换局用 `reset()`。 |
| 玩家与对象 | `active_players` 给出仍在场玩家，旧观察为空时回退到公开名单。支持真人标记、阵营、焦点、目标玩家、`civ-selected`。可用 `civilizations={42:"regional"}` 映射脚本文明号。仅 `View.civ` 影响实际规则。对象参数按类别转译，例如 `38` 对应骑士，`904` 近似为村民。可用 `aliases={"artisan":"villager"}` 扩展。见 [bindings.py](bindings.py)。 |
| 经济与生产 | 支持资源、人口、时代、单位和建筑计数、前置、生产与研究、升代、农田续种。普通计数看已完成对象，`-total` 还包括地基、队列和本轮已申请项。同一轮预留费用和排队人口，每个执行者至多一个命令。默认只选空队列，启用对应队列战略数时最多五项。文明价格、禁用项、替代生产者和已完成科技从本席推导。 |
| 辅助操作 | 选址和分配工人复用模拟器的公共助手。四种采集百分比按相对权重分配空位，没设置时采用开局表。默认启用自动采集。设置 `auto_gather=False` 可只测显式指令。关闭自动采集不影响显式建造请求。自动采集只选走得到的资源点，见[权限说明](../gather-access.md#谁有权改派)。 |
| 搜索与战斗 | 本轮直接控制列表每侧至多 240 项，己方按可行动对象搜索，其他席仅按当下可见目标搜索。支持距离过滤、排序、对象删除、选中、坐标和点命令。动作状态只识别施工，远端证据限 `building_workers`。列表每轮重新建立。对手数量同样仅计可见对象。过往记忆不能提供当前攻击句柄。 |
| 近似边界 | `attack-now` 按设置的组大小、组数与百分比选兵，优先当前可攻击目标，否则向公开出生点或附近可走地形推进。巡逻映射为一次攻击移动，未重建原生队形、姿态和往返。对象命令限默认攻击。点探索只接受当前可见测试。城镇受袭用可见战斗单位靠近开局中心估计。 |
| 缺口 | 无收款、嘲讽或信号输入时相关条件为假。检索信号与威胁数据写入缺失值 `-1` 并记录原因。聊天、嘲讽、发信号及日志只进入本地 `outbox`。狩猎、探索编组及部分工人上限等只保存战略数。自研包七个入口在参考规则下各有 9 个对象缺失，在标准规则下均剩 `flare`，仍有事件和战略数缺口。 |

控制器提供 `goals`、`strategic`、`timers`、`disabled`，最近一轮的 `fired` 以 1 为首条规则编号。 `blocked` 记录本地无可用执行者、缺预算、失效目标或无事件通道等情况。命令被内核拒绝应另查主机回执。扫描成功只表示产生了意图。

## 验证

```powershell
py -3.11 -m unittest discover -s sim/tests -p "test_per_*.py"
# 以下一组仅在完整项目中运行，需要本项目发行 ZIP。旧解释器的独立对照另需 NumPy。
py -3.11 -m unittest discover -s tests -p "test_sim_per_candidate.py"
```

测试覆盖多席切换、隐藏单位不影响命令、失去视野、费用与排队人口、文明差价、研究完成前后、进程内分叉、命令重放和来源摘要。自研包与旧解释器的寄存器一致性只在五个固定观察时刻检查，不能推断实机指令的一致性、胜率或微操水平。
