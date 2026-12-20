# CORE-07 · 多队投降、征服、奇观与计时胜利

[入口](endgame.py) · [系统分派](systems.md) · [测试](tests/test_endgame_settlement.py) · [世界系统测试](tests/test_world_systems.py) · [模拟器](README.md)

`sim.endgame.Endgame(config)` 负责处理投降、淘汰、奇观持有计时和时间到后的决胜，已通过 `World(..., systems={"endgame": config})` 接入 `World`、`match.setup`、`scenario.reset`、`Arena` 与 `Session` 存取和回放（只启用 `objectives` 而未配置 `endgame` 时也会自动挂接 `Endgame({})`）。模块只读写 `World` 的公开状态，仅依赖 Python 3.11+ 标准库和 `sim/` 现有代码，可以随 `sim/` 单独复制，也可在独立测试中直接实例化调用。

## 调用顺序

常规对局直接通过 `World(..., systems={"endgame": config})` 挂接，实例保存在 `w.systems.endgame`。投降通过 `World.issue` 或 `Session.step` 提交 `Order(actor, "resign")`（`actor` 须为本席单位，`target` 取 `0` 或本席席位号，且不能附带 `point` 或 `item`，否则 `World.issue` 返回 `not_own_seat`，`Session` 在进入引擎前抛出 `ValueError`），每拍结束由 `World._finish` 自动调用 `Endgame.finish(w)`。在 `World(systems=...)` 之外单独驱动本模块时，再按以下顺序调用。

```python
from sim.endgame import Endgame

eg = Endgame(config)                 # config 为 JSON dict，非法时立即抛出 ValueError
w._finish = lambda: None             # 仅在脱离 World(systems=...) 单独驱动时关闭自带结算
reason = eg.resign(w, owner)         # 只登记申请，返回 "" 或拒绝理由
w.step(intents)                      # 全体移动、伤害与经济结算
eg.finish(w)                         # 处理投降和 defeated，写入 w.outcome 与 w.event
eg.standings(w)                      # 供裁判端使用的公开结算信息
eg.state(); Endgame.load(state)      # 完整的 JSON 状态及恢复
```

- `resign(w, owner)` 仅登记申请，接受时返回 `""`，拒绝时返回 `finished`、`disabled`、`sandbox`、`unknown_player`、`defeated` 或 `pending`。
- `finish(w)` 每拍调用一次，放在 `World.step` 的移动、伤害、生产之后，替代原来的 `World._settle`。同一拍重复调用、世界拍数落后于状态、席位或队伍不一致，以及世界已经由别处结算时，都会抛出 `ValueError`，避免不同时间线的状态混在一起。结算完成后再次调用会原样返回 `w.outcome`。
- 第一次调用 `finish` 时会对照 `w.rules` 检查依赖规则的配置，包括单位组或兵种名、建筑名、沙盒模式下的非法组合、竞技模式至少要有两方，以及 `time.limit_s` 与 `w.limit` 是否一致。

## 与 World 的约定

- **时间上限与胜利模式统一**。通过 `World(systems={"endgame": ...})` 挂接时，`endgame.victory` 和 `endgame.time.limit_s` 若已设置会直接作为 `World` 的唯一胜利模式与时间上限。脱离 `Systems` 单独使用时，若配置了 `time.limit_s`，换算成拍数（`w.ticks(limit_s)`）必须等于 `w.limit`，否则第一次 `finish` 会抛出 `ValueError`，为 `null` 时直接使用 `w.limit`。
- **清除回调**。`remove` 模式不经过 `World.kill`，每个单位清除时先扣减人口、住房、网格和载具占用，再调用 `economy.on_death`，之后若 `w.on_removed` 可调用则调用 `w.on_removed(unit)`（此时单位已移出 `w.units`）。`kill` 模式调用 `World.kill(u, 0, "resigned")`，当前 `World.kill` 在 `economy.on_death` 之后同样经 `type(self).on_removed(self, unit)` 触发回调，因此 `World(systems=...)` 与子类重写均会收到移除通知（仅在实例属性上临时替换 `w.on_removed` 时只有 `remove` 模式会调用它）。
- **目标控制**。当 `w.objectives` 存在（不为 `None`）且非沙盒模式时，`World._finish` 会先经 `Systems.settle` 运行 `Objectives.finish(w)` 并把本拍达标阵营（`Slot.side` 整数集合）覆盖写入 `w.goal_sides`，再调用 `Endgame.finish(w)`。脱离 `Systems` 单独使用时须由调用方在每次 `finish` 前自行写入 `w.goal_sides`，出现未知阵营、非整数或非集合值时抛出 `ValueError`，已出局阵营会被忽略。
- **附加生产建筑**。判定“生产建筑”和“可恢复经济的建筑”时，除 `Spec.producer` 外，还会计入类型上可选的 `producers` 元组（通过 `getattr(spec, "producers", ())` 读取），没有这个字段的规则不受影响。科技的生产建筑不计入，与原有行为一致。
- 分支对局时，通过 `World(systems=...)` 挂接后直接调用 `w.snapshot()` 或 `w.fork()` 即可完整复制。单独驱动时需把世界和结算器一起复制，用 `deepcopy(w)` 加 `deepcopy(eg)`，或者用 `deepcopy(w)` 加 `Endgame.load(eg.state())`。

## 配置样例

空配置 `{}` 沿用 `w.victory` 的模式，结算行为与 `World._finish` 完全一致，`outcome`、事件、拍数和 `checksum` 都相同。下面的样例写出了全部字段：

```json
{
  "victory": "conquest",
  "await_shots": true,
  "credit": "team",
  "detail": true,
  "alive": {"units": "all", "garrisoned": true, "producers": true, "economy": false,
            "buildings": ["monument"], "foundations": false},
  "resign": {"allowed": true, "mode": "remove"},
  "eliminated": "keep",
  "wonder": {"kinds": ["monument"], "hold_s": 300, "tie": "draw"},
  "objective": {"tie": "draw"},
  "time": {"limit_s": 3600, "tiebreak": "score"},
  "score": {"weights": {"units": 1, "buildings": 1, "delivered": 1, "losses": -0.5, "wonder": 2},
            "aggregate": "sum", "margin": 0}
}
```

| 字段 | 默认 | 含义 |
| --- | --- | --- |
| `victory` | `null` | `sandbox`、`conquest` 或 `last_standing`。为 `null` 时沿用 `w.victory`。 |
| `await_shots` | `true` | 只剩一方或无人存活时，要等所有在途炮弹落地才结算，与原有行为一致。 |
| `credit` | `team` | `team` 表示同队全员获胜，包括已投降或已淘汰的队友；`survivors` 表示只算仍在场的席位。 |
| `detail` | `false` | 为 `true` 时，`outcome` 额外包含 `reason`，以及按情况附带的 `tied` 和 `scores`。 |
| `alive.units` | `"all"` | 征服模式下计入存活的移动单位，可以写 `"all"`，也可以写单位组名或兵种名的列表，`[]` 表示不计任何移动单位。 |
| `alive.garrisoned` | `true` | 驻扎在建筑或运输船内的单位是否计入。 |
| `alive.producers` | `true` | 能生产任一兵种的已完工建筑是否计入，与原有行为一致。包括类型 `producers` 中列出的附加生产建筑。 |
| `alive.economy` | `false` | 能生产采集单位、可以恢复经济的已完工建筑是否计入，同样包括附加生产建筑。 |
| `alive.buildings` | `[]` | 另外指定计入存活的建筑名。 |
| `alive.foundations` | `false` | 上述建筑在未完工时是否也计入。 |
| `resign.allowed` / `resign.mode` | `true` / `remove` | `remove` 直接清除单位，不产生死亡事件，也不计战损；`kill` 让每个单位以 `reason="resigned"` 阵亡并计入战损。 |
| `eliminated` | `keep` | 被淘汰席位的残余建筑如何处理。`keep` 让建筑留在场上但不再行动，并且结算其生产队列（见下文）；`remove` 和 `kill` 的含义同上。 |
| `wonder` | `null` | 奇观规则：`kinds` 为非空建筑名列表，`hold_s >= 0`，`tie` 为 `draw` 或 `continue`。 |
| `objective.tie` | `draw` | 多个阵营同拍达成目标时的处理：`draw` 判平局，`continue` 继续对局。只在 `w.objectives` 存在时生效。 |
| `time.limit_s` | `null` | 时间上限，单位为秒，按拍向上取整。必须与 `World(limit_s)` 一致；为 `null` 时使用 `w.limit`。 |
| `time.tiebreak` | `timeout` | 时间到后的处理：`timeout` 与原有行为一致，`score` 按积分决胜，`draw` 判平局。 |
| `score.weights` | units、buildings、delivered 各为 1 | 各积分项的权重。权重可以为负，未列出的项按 0 计。 |
| `score.aggregate` | `sum` | 队伍得分的合成方式：`sum`、`mean` 或 `max`。不对称组队时可用 `mean` 平衡人数差异。 |
| `score.margin` | `0` | 与最高分相差不超过该值的队伍视为并列。 |

出现未知键、类型错误（包括用布尔值代替数字）、NaN、无穷大、负的持有时间、非正的 `time.limit_s`、负的 `score.margin`、空的奇观列表或未知选项时，都会抛出 `ValueError`。沙盒模式不判定胜负，因此不能同时配置奇观或非 `timeout` 的决胜方式。

## 每拍结算顺序

1. **投降**：处理上一拍以来登记的全部申请，同一拍有多个申请时按席位号升序处理。投降席位被标记为 defeated，单位按配置清除或阵亡，顺序为先驻军，再移动单位，最后建筑。随后作废该席位发出的在途炮弹，以及所有射向被清除单位的炮弹。人口、预留人口、住房、网格和农田账目都按 `World.kill` 的方式扣减，`sim.economy.audit` 可以通过。投降后的席位不能再下达命令，敌方追击的目标会随视野更新消失。
2. **淘汰**：在竞技模式下，没有存活单位的席位被标记为 defeated。存活判定方式为：`last_standing` 计入任何实体，`conquest` 按 `alive` 配置计入。`eliminated="keep"` 时，地图对象保留，但该席位所有建筑的训练和研究队列立即结算，方式与 `economy.on_death` 相同：释放预留人口，已付资源不退还，记为 `interrupted` 账目和事件，然后清空队列。这样之后不会再出兵或完成研究，也不会因为给已出局席位生成单位而引发异常；建筑以后被摧毁时也不会重复结算。已出局席位的命令一律被 `World.issue` 拒绝。
3. **奇观计时**：计时器绑定到建筑实例 ID，记录建成时的所有者和类型。只有已完工且所有者未被淘汰的奇观才会计时。建筑被摧毁、所有者变更或所有者被淘汰时，计时器立即作废。拆掉后在原地重建会得到新 ID，必须从头计时；被夺取的建筑则从夺取当拍起为新主人重新计时。
4. **判定**，按以下优先级：
   - 存活的阵营不超过一个，并且没有需要等待的在途炮弹：剩一方时该方胜，无人存活时判平局。
   - 否则合并检查奇观和目标：达标阵营为“奇观持有满 `hold_s` 的阵营”与“`w.goal_sides` 中仍在场的阵营”的并集。
     - 并集只有一个阵营时，该阵营胜。`reason` 为 `wonder`、`objective`，或者同一阵营两者同时满足时为 `wonder+objective`。
     - 并集有多个阵营时视为同拍达标。只涉及奇观时按 `wonder.tie` 处理，只涉及目标时按 `objective.tie` 处理。奇观和目标混合时，只有两者都配置为 `continue` 才继续对局，否则判平局，`reason` 写明涉及的规则，`tied` 列出全部达标阵营的席位。
     - 继续对局后，每拍重新判断，直到只剩一个阵营达标。多个奇观同一拍满期，说明它们是同一拍完工的。
   - 否则检查时间：拍数达到上限时按 `time.tiebreak` 处理。

## 结果约定

`w.outcome` 始终包含 `status` 和 `winners`。`winners` 按席位号升序排列，平局和超时时为空列表。

| status | reason（`detail` 或 `standings`） | 含义 |
| --- | --- | --- |
| `win` | `conquest` / `last_standing` | 只剩一个阵营。 |
| `win` | `resign` | 同上，且决定胜负的这一拍有投降生效。 |
| `win` | `wonder` / `objective` / `wonder+objective` | 奇观持有满期、达成目标，或两者同时满足。 |
| `win` | `score` | 时间到，按积分唯一领先。`scores` 给出各阵营的总分。 |
| `draw` | 模式名或 `resign` | 最后一击同时阵亡，或全体同拍投降，没有阵营存活。 |
| `draw` | `wonder` / `objective` / `wonder+objective` / `score` / `time` | 奇观或目标同拍达标、积分并列，或配置为时间到判平。`tied` 列出并列的席位。 |
| `timeout` | `timeout` | 时间到且不决胜，与原有行为一致。 |

- 只有仍有在场席位的阵营才能凭积分获胜。
- 结束时记录 `ended` 事件，其负载就是 `outcome`。
- 阵营标签形如 `team:<队伍号>`，单人席位为 `solo:<席位号>`。

新增事件如下，`actor=0` 表示由裁判发出：

| 事件 | 负载 |
| --- | --- |
| `resigned` | `owner`, `mode`, `removed`（清除的单位数）, `voided`（作废的炮弹数） |
| `defeated` | `owner`；投降时附加 `reason="resigned"`，普通淘汰与原有负载相同 |
| `removed` | 每个被清除的单位一条：`owner`, `kind_name`, `pos`, `reason` |
| `cleared` | 按 `eliminated` 配置清除残余后记录：`owner`, `mode`, `removed`, `voided` |
| `wonder_started` | `actor` 为建筑 ID：`owner`, `kind_name`, `pos`, `due`（预计满期拍） |
| `wonder_reset` | `owner`, `kind_name`, `held`（已持有的拍数）, `cause`（destroyed、captured、defeated 或 changed） |

## 积分项

积分项按席位计算，全部是整数资源总量、计数或秒数，可以直接从 `standings(w)["players"][i]["parts"]` 复核：

| 项 | 计算方式 |
| --- | --- |
| `units` | 现存移动单位的造价之和（四种资源合计） |
| `buildings` | 已完工建筑的造价之和 |
| `delivered` | 累计交付的资源总量 |
| `techs` | 对局中研究的科技数，不含开局赠送的科技 |
| `age` | 当前时代 |
| `losses` | 累计损失单位的造价之和（`World.losses`），通常配负权重 |
| `wonder` | 当前持有时间最长的奇观已持有的秒数 |

席位得分等于各项乘以对应权重后求和，阵营得分按 `aggregate` 合成。`standings(w)` 同时给出权重、合成方式、各阵营在计时的奇观及其剩余秒数、各席位的状态（active、resigned 或 eliminated）和是否有待处理的投降、剩余时间，以及 `objectives`（是否接入了目标）和 `goal_sides`（本拍达标且仍在场的阵营标签）。

## 状态

`state()` 返回 `{"schema": "sim.endgame.v1", "config", "tick", "roster", "pending", "defeats", "wonders", "outcome", "reason", "tied"}`，可以直接用 JSON 序列化。`Endgame.load(state)` 会校验结构并恢复全部状态。尚未处理的投降申请也会保存。

## 复现

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_endgame*.py'
```

测试使用真实的 `World`，关闭其自带结算后直接驱动本模块，覆盖以下场景：

- 与原有结算逐拍比对，包括双杀平局、在途最后一发、队伍获胜计入已淘汰的队友、三种模式的超时，以及超时优先于在途炮弹；
- 非连续席位号、多队与单人混战、三方同时击杀；
- 可配置的存活类别和驻军计入；
- 同拍多席投降、队友投降后盟友继续作战、投降清理驻军、队列、货物、农田、地基和在途炮弹并核对账目；
- 奇观从地基建成后的计时、摧毁与原地重建、易主、同时完工平局或继续、所有者投降或被淘汰；
- 目标控制的单方获胜、排除已出局阵营、淘汰优先、多方同拍、奇观与目标同拍的平局或继续，以及非法 `goal_sides`；
- 附加 `producers` 生产建筑、淘汰席位保留建筑时的队列结算（之后越过训练和研究时间也不出兵）、`on_removed` 回调的时机、`time.limit_s` 与 `w.limit` 不一致时报错；
- 积分决胜的权重、合成方式、容差和并列；
- JSON 恢复与分支重放、时间线保护；
- 非法配置与非法状态。

## 限制

- `World` 目前没有转换或夺取建筑的机制。测试中直接改写建筑所有者来模拟这种情况。
- 积分项只使用 `World` 中已有的统计。击杀归属依赖事件追踪，因此暂不计入。
- 通过 `World(systems={"endgame": ...})` 挂接时，`World._finish` 已自动改由本模块结算。仅在脱离 `Systems` 单独驱动本模块时，才需自行关闭 `World._finish`。
- 与原有结算唯一的差别：原有结算下，被淘汰席位残留建筑中的科技研究会继续进行。本模块在淘汰时结算所有队列，因此研究会中止。不涉及队列的对局，逐拍结果和事件完全相同。
- 测试在 `Spec` 已有 `producers` 字段时直接用规则 JSON 设置该字段；在较早的、没有该字段的 `Spec` 上，改用带该字段的子类代替。
