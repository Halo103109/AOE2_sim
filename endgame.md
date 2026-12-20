# CORE-07 · 多队投降、征服、奇观与计时胜利

[入口](endgame.py) · [测试](tests/test_endgame_settlement.py) · [模拟器](README.md)

`sim.endgame.Endgame(config)` 是一个独立的结算模块，负责处理投降、淘汰、奇观持有计时和时间到后的决胜。模块只读写 `World` 的公开状态，不改动 `World`、CLI、存档或胜利配置的接口。它只依赖 Python 3.10+ 标准库和 `sim/` 现有代码，可以随 `sim/` 单独复制。接入 World、CLI 和存档的工作留给主控。

## 调用顺序

```python
from sim.endgame import Endgame

eg = Endgame(config)                 # config 为 JSON dict，非法时立即抛出 ValueError
w._finish = lambda: None             # 主控接入前的做法：关闭 World 自带的结算
reason = eg.resign(w, owner)         # 只登记申请，返回 "" 或拒绝理由
w.step(intents)                      # 全体移动、伤害与经济结算
eg.finish(w)                         # 处理投降和 defeated，写入 w.outcome 与 w.event
eg.standings(w)                      # 供裁判端使用的公开结算信息
eg.state(); Endgame.load(state)      # 完整的 JSON 状态及恢复
```

- `finish(w)` 每拍调用一次，放在 `World.step` 的移动、伤害、生产之后，相当于替代原来的 `World._finish`。同一拍重复调用、世界拍数落后于状态、席位或队伍不一致，以及世界已经由别处结算时，都会抛出 `ValueError`，避免不同时间线的状态混在一起。结算完成后再次调用会原样返回 `w.outcome`。
- 第一次调用 `finish` 时会对照 `w.rules` 检查依赖规则的配置，包括单位组或兵种名、建筑名、沙盒模式下的非法组合，以及竞技模式至少要有两方。
- 分支对局时，要把世界和结算器一起复制，用 `deepcopy(w)` 加 `deepcopy(eg)`，或者用 `deepcopy(w)` 加 `Endgame.load(eg.state())`。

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
| `alive.producers` | `true` | 能生产任一兵种的已完工建筑是否计入，与原有行为一致。 |
| `alive.economy` | `false` | 能生产采集单位、可以恢复经济的已完工建筑是否计入。 |
| `alive.buildings` | `[]` | 另外指定计入存活的建筑名。 |
| `alive.foundations` | `false` | 上述建筑在未完工时是否也计入。 |
| `resign.allowed` / `resign.mode` | `true` / `remove` | `remove` 直接清除单位，不产生死亡事件，也不计战损；`kill` 让每个单位以 `reason="resigned"` 阵亡并计入战损。 |
| `eliminated` | `keep` | 被淘汰席位的残余建筑如何处理。`keep` 保留原有行为，建筑留在场上但不再行动；`remove` 和 `kill` 的含义同上。 |
| `wonder` | `null` | 奇观规则：`kinds` 为非空建筑名列表，`hold_s >= 0`，`tie` 为 `draw` 或 `continue`。 |
| `time.limit_s` | `null` | 时间上限，单位为秒，按拍向上取整。为 `null` 时使用 `World(limit_s)`。 |
| `time.tiebreak` | `timeout` | 时间到后的处理：`timeout` 与原有行为一致，`score` 按积分决胜，`draw` 判平局。 |
| `score.weights` | units、buildings、delivered 各为 1 | 各积分项的权重。权重可以为负，未列出的项按 0 计。 |
| `score.aggregate` | `sum` | 队伍得分的合成方式：`sum`、`mean` 或 `max`。不对称组队时可用 `mean` 平衡人数差异。 |
| `score.margin` | `0` | 与最高分相差不超过该值的队伍视为并列。 |

出现未知键、类型错误（包括用布尔值代替数字）、NaN、无穷大、负的持有时间、空的奇观列表或未知选项时，都会抛出 `ValueError`。沙盒模式不判定胜负，因此不能同时配置奇观或非 `timeout` 的决胜方式。

## 每拍结算顺序

1. **投降**：处理上一拍以来登记的全部申请，同一拍有多个申请时按席位号升序处理。投降席位被标记为 defeated，单位按配置清除或阵亡，顺序为先驻军，再移动单位，最后建筑。随后作废该席位发出的在途炮弹，以及所有射向被清除单位的炮弹。人口、预留人口、住房、网格和农田账目都按 `World.kill` 的方式扣减，`sim.economy.audit` 可以通过。投降后的席位不能再下达命令，敌方追击的目标会随视野更新消失。
2. **淘汰**：在竞技模式下，没有存活单位的席位被标记为 defeated。存活判定方式为：`last_standing` 计入任何实体，`conquest` 按 `alive` 配置计入。
3. **奇观计时**：计时器绑定到建筑实例 ID，记录建成时的所有者和类型。只有已完工且所有者未被淘汰的奇观才会计时。建筑被摧毁、所有者变更或所有者被淘汰时，计时器立即作废。拆掉后在原地重建会得到新 ID，必须从头计时；被夺取的建筑则从夺取当拍起为新主人重新计时。
4. **判定**，按以下优先级：
   - 存活的阵营不超过一个，并且没有需要等待的在途炮弹：剩一方时该方胜，无人存活时判平局。
   - 否则检查奇观：恰好一个阵营的奇观持有满 `hold_s` 时，该阵营胜。多个阵营在同一拍满期，说明它们是同一拍完工的：`tie="draw"` 时判平局，`tie="continue"` 时继续对局，直到只剩一个阵营仍持有满期奇观。
   - 否则检查时间：拍数达到上限时按 `time.tiebreak` 处理。

## 结果约定

`w.outcome` 始终包含 `status` 和 `winners`。`winners` 按席位号升序排列，平局和超时时为空列表。

| status | reason（`detail` 或 `standings`） | 含义 |
| --- | --- | --- |
| `win` | `conquest` / `last_standing` | 只剩一个阵营。 |
| `win` | `resign` | 同上，且决定胜负的这一拍有投降生效。 |
| `win` | `wonder` | 奇观持有满期。 |
| `win` | `score` | 时间到，按积分唯一领先。`scores` 给出各阵营的总分。 |
| `draw` | 模式名或 `resign` | 最后一击同时阵亡，或全体同拍投降，没有阵营存活。 |
| `draw` | `wonder` / `score` / `time` | 奇观同时满期、积分并列，或配置为时间到判平。`tied` 列出并列的席位。 |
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

席位得分等于各项乘以对应权重后求和，阵营得分按 `aggregate` 合成。`standings(w)` 同时给出权重、合成方式、各阵营在计时的奇观及其剩余秒数、各席位的状态（active、resigned 或 eliminated）和是否有待处理的投降，以及剩余时间。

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
- 积分决胜的权重、合成方式、容差和并列；
- JSON 恢复与分支重放、时间线保护；
- 非法配置与非法状态。

## 限制

- `World` 目前没有转换或夺取建筑的机制。测试中直接改写建筑所有者来模拟这种情况。
- 积分项只使用 `World` 中已有的统计。击杀归属依赖事件追踪，因此暂不计入。
- 模块不负责关闭 `World._finish`。主控接入时需要用本模块替换原有结算调用，或在调用前关闭它。
