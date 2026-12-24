# 独立复查：学习证据导出

- 基线：`1a6055459985c6581eb00af166b3e605643bf37d`（已合入版本）
- 范围：`tools/rl_training_eligibility.py`、`tests/test_rl_training_eligibility.py`、`docs/rl-training-eligibility.md`，以及它们依赖的引擎事件与重放代码
- 性质：只审查。没有修改功能代码、测试或原文档，等待人工审核

## 结论

**不是整体 PASS。** 单份存档的导出与校验未发现会误放行的缺陷；分叉组比较有两个中等缺陷，会放行无效比较。

| 验收点 | 结果 |
|---|---|
| 付款、退款归属 | PASS，另有 1 个低级缺陷（F3：建造损失漏记） |
| 终局裁定 | PASS |
| 含未决分支的比较被拒 | PASS |
| 同父分叉只比较真实差异 | **未通过**（F1、F2） |
| 分席观察与裁判证据隔离 | PASS，另有文档不符（F6） |
| 不生成标签或训练许可 | PASS，`training_eligible` 恒为 `false` |

建议在 F1、F2 修复前，不要把 `fork` 的空拒绝列表当作 Q 证据可用。

## 发现

行号均指基线中的 `tools/rl_training_eligibility.py`。F1–F5 由下文脚本复现。

### F1（中）同一批命令换个顺序，就被当成不同的执行

位置：382–393 行。`debits` 按命令顺序做摘要，没有先归一化。

复现：两个分支都是“训练民兵 + 造房”，只交换两条命令在列表里的次序。两支的单位、库存、双方 `View` 和事件集合完全相同，只有事件日志的先后不同。结果 `refusals == []`，命令行 `fork` 退出码为 0。

预期：`fork_no_executed_difference`。文档第 56 行要求“实际扣款不同”。

影响：零差异的比较会以有效 Q 证据的形式交给下游。

建议：对扣款做与次序无关的比较，并补一条换序测试。

### F2（中）分叉后由外部继续下不同的命令，不会被拒绝

位置：370–373 行。这里只比较各回合由谁控制（`external`），不比较命令。

复现：1 号席在分叉回合选择训练民兵或不训练。下一回合两席仍是外部控制：甲支由 2 号席认输，乙支由 1 号席认输。2 号席到此为止看到的画面在两支中完全相同，命令却不同。两支胜者相反，`refusals == []`。

影响：胜负其实由后续人工命令决定，却会归因于分叉动作。按来源声明，两支是同一个控制器，工具没有发现这与命令矛盾。带随机性的控制器也会造成同样结果，所以不能断定存档造假，但比较不成立。

建议：分叉后仍有外部席位时默认拒绝；或至少在某席观察历史相同而命令不同时拒绝，并在文档写明其余情况无法核验。

### F3（低）认输清场时，未完工建筑的损失没有记录

位置：119–125 行。`_Jobs.follow` 只处理 `death`，而认输的默认清场方式 `remove` 写的是 `removed`（`sim/endgame.py:365`）。

复现：下地基后认输。`remove` 时该笔付款的 `refund`、`completed`、`lost` 全为 `null`，像是仍在施工；改用 `kill` 时 `lost` 正确。训练队列不受影响。

影响：扣款金额和对账仍正确，只有建造的去向缺失。

建议：工地的 `removed` 与 `death` 同样处理。

### F4（低）同一局可以绕过 `match_duplicate`

位置：413 行，只比较整份存档的摘要。摘要包含末尾的席位分配，它不影响已发生的对局。

复现：终局后调用一次 `control(manual=())` 再保存。两份存档的 `turns` 和 `final_state` 相同，`match` 不同，`audit_set` 没有报告重复。

影响：同一局会被重复计数。两份仍属同一家族，不会因此跨分区。

建议：另按 `final_state` 查重。

### F5（低，待确认意图）组内可以有两个都不付款的分支

位置：392 行，只要求全组至少有两种扣款。

复现：“训练民兵 / 移动村民 / 不动”三支一起比较时无拒绝；单独比较后两支则得到 `fork_no_executed_difference`。

影响：下游若做组内两两比较，会用到工具单独拒绝的那一对。文档只说明“不付款的对照分支有效”，没有说明能否有多个。

### F6（低，文档）模型输入文件的字段比文档写的多

位置：269–271 行；文档第 21 行。

`inputs-seat<N>.json` 的文件头还有 `match`、`root`、`family`、`seed`，文档只列出决策编号、席位、时刻和 `View`。`match` 是含终局的存档摘要，决策编号也会随对手的隐藏状态变化。它们不直接泄露内容，但不应进入特征。

建议：在文档中写明只有 `rows[].view` 可以编码，或把这些标识移到裁判文件。

### 已知边界，不计为缺陷

- `fork` 不重放存档。改动裁判文件并重算摘要后，`verify` 报 `MISMATCH`，`fork` 仍返回 0。文档已说明只能比较可信文件，所以必须先逐份 `verify`。
- 证据目录里多出的文件（例如 `inputs-seat3.json`）不影响 `verify: MATCH`。它只检查裁判文件列出的席位。

## 核验通过的行为

| 场景 | 结果 |
|---|---|
| 两座兵营同时训练，库存只够一次 | 一笔 `paid`，一笔 `not_charged`，没有重复扣款 |
| 双方同时买同一兵种，仅一方取消；再交换席位 | 退款只归取消方，换边后一致 |
| 按序号取消队列中的第二项 | 退款归第二项，第一项正常完工 |
| 取消施工中的房屋 | 部分退款 22/25 木，归属正确 |
| 重播农田：完成、中途取消 | 分别记为完工、退款 52/60 木 |
| 开局命令与首回合同在 tick 0 | 没有混淆；取消开局民兵时，退款没有记到首回合的长矛兵上 |
| 仅改变对手的隐藏库存 | 本席全部 `View` 不变 |
| 来源声明换成 `referee` | `verify` 报 `MISMATCH`，两席 V、Q 都受影响 |
| 内置对局，种子 3 和 11（其一换边），约 800 秒 | 两席逐项扣款之和等于引擎账本的 `spent` |

内置对局中没有发生退款或队列损失，这两项只由小场景覆盖。

## 测试记录

环境：Linux，Python 3.12.3，未设置 `AOE2_BOT_ROOT`。

| 项目 | 通过 | 跳过 | 失败 |
|---|---|---|---|
| `tests.test_rl_training_eligibility` | 32 | 4 | 0 |
| 相关内核回归，14 个模块 | 151 | 0 | 0 |
| `tests.test_sim_bundle`、`tests.test_sim_portable`（加入本报告后） | 11 | 0 | 0 |
| `smoke` | `PASS`，退出码 0 | | |

跳过的 4 项都是 `HandoffTests`，需要 AOE2_BOT 检出。

14 个模块在 `sim.tests` 下：`test_session` `test_session_replay` `test_session_continuity` `test_accounting` `test_construction` `test_endgame` `test_endgame_settlement` `test_economy` `test_research_clock` `test_concurrent_production` `test_repair_under_fire` `test_fortifications` `test_information` `test_system_accounts`。

## 复现脚本

在仓库根目录运行，只用公开参考规则，数秒内完成。断言描述的是**基线的现状**，修复后相应断言应当失败。

```sh
sed -n '/^```python$/,/^```$/p' docs/reviews/sim-evidence.md | sed '1d;$d' | python3 -S -B -
```

```python
from sim import Order
from sim.session import Session
from tools import rl_training_eligibility as rl


def yard(cleanup="remove"):
    game = Session.scenario({
        "schema": "sim.scenario.v1", "map": {"width": 32, "height": 20}, "seed": 5,
        "victory": "conquest", "limit_s": 60,
        "slots": [{"id": 1, "age": 2, "stock": [400, 400, 200, 0]}, {"id": 2}],
        "units": [{"label": "b", "owner": 1, "kind": "barracks", "pos": [8.5, 10.5]},
                  {"label": "h", "owner": 1, "kind": "house", "pos": [4, 10]},
                  {"label": "v", "owner": 1, "kind": "villager", "pos": [12, 10]},
                  {"label": "e", "owner": 2, "kind": "villager", "pos": [28, 10]}],
        "systems": {"endgame": {"resign": {"allowed": True, "mode": cleanup}},
                    "construction": {}}}, manual=(1, 2), interval=1)
    ids = {u.kind: u.id for u in game.observe(1).own}
    return (game, Order(ids["barracks"], "train", item="militia"),
            Order(ids["villager"], "build", point=(14, 12), item="house"),
            Order(ids["villager"], "move", point=(14, 10)))


def play(parent, orders, loser=2):
    """One intervention by seat 1, then `loser` resigns."""
    game = parent.fork(manual=(1, 2))
    game.step({1: orders, 2: []})
    seen = game.observe(2)
    leave = Order(game.observe(loser).own[0].id, "resign")
    game.step({k: [leave] if k == loser else [] for k in (1, 2)})
    return game, seen


def referee(game):
    return rl.export(game.dumps(), family="review", origins=rl.scene_origins())["referee"]


parent, train, build, move = yard()

# F1: the same two commands in another order
(a, _), (b, _) = play(parent, [train, build]), play(parent, [build, train])
assert [a.observe(k) for k in (1, 2)] == [b.observe(k) for k in (1, 2)]
assert sorted(map(repr, a.referee_events())) == sorted(map(repr, b.referee_events()))
assert rl.compare_forks([referee(a), referee(b)])["refusals"] == []

# F2: later external commands decide the match, although seat 2 saw the same thing
(a, seen_a), (b, seen_b) = play(parent, [train], loser=2), play(parent, [], loser=1)
assert seen_a == seen_b
rows = [referee(a), referee(b)]
assert [r["terminal"]["winners"] for r in rows] == [[1], [2]]
assert rl.compare_forks(rows)["refusals"] == []

# F3: an unfinished building removed by a resignation
for cleanup, lost in (("remove", None), ("kill", 5)):
    game, _, site, _ = yard(cleanup)
    row = referee(play(game, [site], loser=1)[0])["turns"][0]["seats"]["1"]["payments"][0]
    assert (row["refund"], row["completed"], row["lost"]) == (None, None, lost)

# F4: one match saved twice
game, _ = play(parent, [train])
again = game.fork()
again.control(manual=())
x, y = referee(game), referee(again)
assert x["match"] != y["match"]
assert (x["turns"], x["final_state"]) == (y["turns"], y["final_state"])
assert [r["refusals"] for r in rl.audit_set([x, y])] == [[], []]

# F5: two unpaid siblings pass beside a paid one, but not alone
rows = [referee(play(parent, orders)[0]) for orders in ([train], [move], [])]
assert rl.compare_forks(rows)["refusals"] == []
assert rl.compare_forks(rows[1:])["refusals"] == ["fork_no_executed_difference"]
print("F1-F5 reproduced")
```

## 未验证范围

- 与 AOE2_BOT 的对接，包括 4 项跳过的测试、样本构建和拟合。
- Windows 权限、Python 3.12 以外的版本。
- 原生（Rust）加速路径。`engine_fingerprint` 只计入 `.py` 和 `.json`，不含 Rust 源码；这是读代码所见，没有实测其影响。
- 自定义 `factories`。工具把它们的席位当作内置控制器，不要求来源声明；命令行无法触发。
- 三席以上、结盟、贸易、修理后续扣款、牲畜和奇观等规则组合。
- 内核全量测试。本次只运行上表所列模块。
- 真实游戏对局。没有读取私有资源，也没有运行训练。
