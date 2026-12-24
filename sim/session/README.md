# 可保存、分叉和续玩的模拟会话

`Session` 负责把同一轮里各席位的命令一起交给模拟器。普通局、竞技场和手写场景共用这个接口。运行只需 Python 3.11 标准库。以下命令从项目根目录执行，不需要游戏进程、训练环境或网络。

## 手动席与内置控制器同局

```python
from sim import Order
from sim.match import Match
from sim.session import Session

cfg = Match(teams=(8, 4, 8), strategies=("rush", "balanced", "boom"))
game = Session.match(cfg, manual=[1, 3], seed=42)

# 主机分别把视图交给每一席。第 2 席由内置控制器操作。
views = {k: game.observe(k) for k in game.required}
worker = next(u for u in views[1].own if u.kind == "villager")
food = next(n for n in views[1].resources if n[1] == "food")
turn = game.step({1: [Order(worker.id, "gather", food[0])], 3: []})
print(turn, game.receipts(1))

other = game.fork()
other.step({1: [], 3: []}, ticks=1)
assert other.tick == game.tick + 1
signature = game.save("match-1.json")     # 只创建新文件
again = Session.load("match-1.json", expected=signature)
assert again.frame(1) == game.frame(1)
```

- `seats` 列出实际席位，`active` 是未出局且仍可行动的席位，`required` 是当前必须提交命令的手动席。队友先出局不影响其他席位继续下令。所有手动席必须同时提供一批命令。明确给出空列表表示保持当前命令。
- 每轮先在同一时刻取得各自的 `View`，再调用策略，最后一起交给 `World.advance`。未指定 `ticks` 时使用开局配置的决策间隔，手写场景默认 1 秒，可传 `interval` 覆盖。间隔必须是物理拍的整数倍。提前结束时停在实际终局拍。超时不判胜，外部停止调用 `step` 只会暂停。
- `game.turn` 包含决策序号、物理拍、模拟时间、状态和获胜席位。初始决策序号为 0。每席的 `frame(k)` 包含当前观察、产生这次观察的上一批己方命令和接单结果。开局的场景预置命令属于开局定义，第 0 帧命令列表为空。
- 目标只使用本席的可见接触句柄、已知资源句柄或己方编号。不可用敌方裁判编号、别席编号、旧目击或未见资源直接下令。手写场景开局仍沿用模型原本的对象标签。主机可传 `Order` 或同字段的字典，组内顺序会影响同一笔预算的使用次序。
- 漏交、越权、坐标格式错误或回调抛异常时整轮不提交。合法格式的游戏内拒单正常消耗这轮时间，例如同一单位重复下令会收到 `conflict`，资源不足会收到 `resources`。阻塞或无处下船只报告 `rejected`。受理表示命令已进入模拟，之后仍可能因路径、战损或目标消失而失败。

## 竞技场与手写场景

```python
from sim.arena import Arena, Army
from sim.session import Session

fight = Session.arena(Arena(Army("knight:3"), Army("pikeman:5"), distance=7), seed=8)
while not fight.done:
    fight.step()

shore = Session.scenario("sim/examples/shore.json")
assert shore.required == (2, 7)
shore.step({2: [], 7: []})
```

`match` 和 `arena` 既接受相应的 dataclass，也接受 JSON 对象或显式配置文件路径。各席位、队伍、地图、开局和规则由模拟器配置决定。手写场景可以直接传 `sim.scenario.v1` 对象。省略 `manual` 时，有内置控制器的席位自动操作，其余未绑定策略的席位默认手动。显式指定 `manual=()` 时，剩余没有控制器的席位只保持现令。

普通局可用 `Match(civs=("north", ""), ages=(3, 2), cap=83)` 分席选择文明与时代。竞技场的每支 `Army` 和场景中的每个 `Slot` 各自接受 `civ`、`age`。非空文明名需由传入的 `rules` 定义，空字符串沿用基础规则。本席 `View` 包含自己的 `civ`、`disabled`、`pop_cap` 以及公开的 `active_players`。存档保留整套规则和普通局的开局表，续玩时可以脱离原配置文件。

## 接入受信任的本地策略

```python
from sim import Order
from sim.session import Session

class Patrol:
    def __init__(self):
        self.turns = 0

    def __call__(self, view):
        self.turns += 1
        return [Order(u.id, "guard") for u in view.own if not u.inside]

game = Session.arena({"left": "knight:2", "right": "pikeman:3"},
                     policies={2: Patrol()}, manual=[1])
game.step({1: []})
branch = game.fork(manual=[1, 2])  # 两席都接管，原局不变
branch.control(manual=[2])         # 完整替换绑定，第 1 席交回内置策略
```

回调只收到本席的不可变视图，返回可迭代的命令。使用无外部状态的纯函数或可深复制的可调用实例。状态放在实例内，随机流也应当属于实例。会话会复制策略，避免分叉、失败重试或同一个模板分配多席时互相影响。接管期间不推进原内置策略的私有记忆，交回时从之前的记忆与当前观测继续。

存档只保存外接策略实际发出的命令。加载时这些席位与手动席共同列入 `manual`。可给 `Session.load(..., policies={席位: 已恢复的策略实例})`，只对之后的步骤生效。还原外接策略自己的状态由调用方负责。加载后也可以用 `control` 重新分配所有席位。不会从存档加载 Python 代码或对象。

## 命令行跨进程操作

```powershell
py -3.11 -m sim.session new scenario shore-0.json --config sim/examples/shore.json
py -3.11 -m sim.session show shore-0.json --seat 2
'{"2":[],"7":[]}' | py -3.11 -m sim.session step shore-0.json shore-1.json --orders -
py -3.11 -m sim.session step shore-1.json shore-2.json --hold --steps 4
py -3.11 -m sim.session verify shore-2.json
py -3.11 -m sim.session replay shore-2.json --seat 7
py -3.11 -m sim.session step shore-2.json fork.json --at 2 --ticks 1 --hold

py -3.11 -m sim.session new arena arena-0.json --left knight:3 --right pikeman:5
py -3.11 -m sim.session step arena-0.json arena-1.json --steps 10
py -3.11 -m sim.session new match ordinary-0.json --manual 1 --seed 42
```

`--orders` 接收 JSON 文件名或标准输入 `-`。对象的键是十进制席位编号，值为命令列表。可以传这样的对象数组逐轮执行。`--hold` 显式令所有手动席保持现令。`--manual all`、`--manual none` 或 `--manual 1,3` 可重新分配手动席。`--at` 使用决策序号，`--ticks` 指每轮物理拍数。`replay` 按行输出单席 JSON，包含初始和最后一次观察。

## 恢复与核验

- `save` 返回内容 SHA-256。可信来源给出摘要时，用 `expected` 或 CLI 的 `--expected` 单独核对。`dumps` 与 `loads` 可直接收发 UTF-8 JSON 字节。内置摘要用于发现损坏。能修改文件的人也能重算摘要，不能据此认证作者。
- 文件内嵌输入、种子、规则、开局、每轮外部席位、命令、接单和校验信息。保持 JSON 字段顺序，一些配置按输入顺序遍历。读档不按档内字符串打开任何路径。不依赖某一版源码摘要，调用方需提供行为兼容的模拟器，已知断点见[跨版本读取](#跨版本读取)。
- 从头重建世界和内置控制器，重新计算原生决策、全部接单、每轮状态与统计、事件序列及所有席位观察。首次不一致会报 `ReplayError`。即使指定 `at=N`，仍验证其后全部记录。返回第 N 轮末局面，按原记录下一轮的外部席位接管。即时分支用 `fork`，磁盘恢复需要重跑历史。
- `Session.verify(path)` 返回已核验的终态或暂停态。`Session.replay(path, seat)` 完成整档核对后才返回单席帧。主机专用的存档、摘要、`referee_report()` 和 `referee_events()` 可含隐藏信息。不要把它们交给玩家或策略。主机负责将请求绑定到授权席位。进程内 Python 插件必须可信，视图接口不提供沙箱。
- `Limits` 提供可配置的字节、轮次、拍数、命令数、场地、实体和规则开销上限。各构造器和恢复接口都接受 `limits=`。大型可信实验可以显式调整。面对陌生大文件还应使用外部内存和时间限制。

## 跨版本读取

提交 `85603a4` 起有以下两处断点。受影响的存档跨版本读取时会报 `ReplayError`，新旧两个方向都如此；在保存它的版本中仍可正常核验。请用原版本读取，不要改写存档。程序不迁移旧档，也不放宽核验。

- **伤害事件**　配置了范围武器（`battlefield.weapons`）或移动弹体（`projectiles`）时，`damage` 事件新增 `splash` 字段，事件摘要随之改变。用到其中任一配置且含伤害的存档不兼容，未用这两类配置或没有伤害的存档不受这一项影响。扣血、死亡和局面校验值不变，不会补造来源。
- **自动布阵**　通过 [`sim.armies` 工厂](../armies.md)建局时，自动排布的间距和自动地图尺寸改按起始时代、文明和科技生效后的半径计算。生效半径与基础半径不同的编队，初始坐标或地图可能随之改变。例如公开合成规则中，半径 0.45 的冲车开局即升级为半径 0.9，相邻间距旧版约 1.10 格，新版为 1.86 格。这类存档即使停在第 0 拍，没有移动、伤害或范围武器，也会报 `replay mismatch at initial.state`。未升级或升级后半径不变的编队不受这一项影响。

启用 [`bursts`](../bursts.md) 的存档不能由更早的版本读取，会以 `unknown systems` 拒绝。未启用时不受影响，与 `d031ef4` 双向可读。

## 声明式工厂

```python
from sim import Grid, Slot, World
from sim.session import Session

def line(config, *, seed, rules, reverse):
    slots = [Slot(k) for k in config["ids"]]
    width = 10 * (len(slots) + 1)
    w = World(Grid.plain(width, 20), slots, rules=rules, seed=seed, trace=True)
    for i, slot in enumerate(slots, 1):
        x = i * 10
        w.spawn(slot.id, config["unit"], (width - x if reverse else x, 10))
    return w, {}

factories = {"line-v1": line}
session = Session.create("line-v1", {"ids": [3, 9, 17], "unit": "scout"},
                         factories=factories)
restored = Session.loads(session.dumps(), factories=factories)
```

工厂返回新的第 0 拍世界和按席位组织的内置控制器。场景设置须能放进纯 JSON。工厂只用所传种子与配置，不应读取环境时钟或共享可变对象。模式名由主机显式映射，不需要修改全局注册表。CLI 只支持随包提供的三种模式。
