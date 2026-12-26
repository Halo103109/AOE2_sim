# 独立复查：冲车编号与资源战斗一致性

- **工单**：#13，仅审查，未修改任何功能代码或测试。
- **基线**：`1a6055459985c6581eb00af166b3e605643bf37d`，下文行号均指该版本。
- **范围**：`sim/accounting.py`、`sim/armies.py`、`sim/combat.py`、`sim/tests/test_host_ram.py`、`sim/tests/test_host_resources.py`。为核对调用关系，另读了 `sim/world.py`、`sim/economy.py`、`sim/projectiles.py`、`sim/battlefield.py`、`sim/per/host_catalog.py` 的相关函数。

## 结论

**1258/35 映射、单位计数、实付与退款、伤害和击杀总量：PASS。** 在下列公开案例中未发现重复计数、重复扣费或账目不平。

**战斗统计的溅射分类：未通过。** 发现 1 个中等、3 个低严重度问题，均不改变扣血、库存或胜负结算。F1 影响战报解读，建议优先处理。

| 编号 | 严重度 | 位置 | 问题 |
|---|---|---|---|
| F1 | 中 | `sim/accounting.py:607-609`、`636-639` | 启用移动弹体后，`damage_dealt.splash` 会漏记真溅射，也会把普通拦截命中记成溅射，且对账仍为 `ok` |
| F2 | 低 | `sim/combat.py:127` | 驻军加箭公式不区分近战。规则若允许冲车驻军，每 2 名驻军多打一次完整撞击 |
| F3 | 低 | `sim/accounting.py:1141-1146` | `loss_cost`/`loss_value` 按终局价格重算，后续科技会改写早先的损失 |
| F4 | 低 | `sim/armies.py:811`、`1354-1365` | 自动布阵用升级前兵种的半径，升级后半径更大时出生即重叠 |

## 发现

### F1（中）溅射标签依赖名义到期拍

`fire` 事件的 `impact` 是整轮最后一发的名义到期拍（`sim/projectiles.py` 的 `launch`）。对账以 `(impact, actor)` 查主目标：

- 弹体提前接触目标时查不到，次要目标的真溅射记为 0。
- 弹体恰在到期拍被他人拦截时，查到的主目标不是受击者，普通直接命中被记为溅射。

证据：

- 以引擎自身 `impact.splash` 为准，扫描 3 种频率 × 4 种距离 × 2 种弹道 × 4 种布置，共 96 例，14 例不符。13 例漏记，1 例误记，全部发生在 `line` 弹道。
- 三席含冲车混战，仅启用默认 `projectiles` 与 `timing`、未配置任何范围伤害，种子 1/2/3 仍报告 10/6/7 次溅射命中。旧算法同局均为 0。

影响限于 `splash` 子项。总量、敌我划分、按兵种统计不受影响。现有 `test_splash_sharing_damage_event_and_unknown_source` 只覆盖手写事件，未覆盖移动弹体。

建议：由 `combat.resolve` 在 `damage` 事件写明是否溅射（对账已支持显式 `splash` 字段），或改用 `impact` 事件归类。`sim/raid_report.py:1032-1047` 有相近的推断逻辑，不在本次范围内，未验证，修复时应一并核对。

### F2（低）近战单位套用驻军箭数

`shots = spec.shots + capacity_used // 2` 对所有武器生效。把参考规则的冲车容量改为 4 后，驻军 0/1/2/4 时首击对房屋分别扣 127/127/254/381。

公开参考规则的冲车 `garrison=0`，默认不触发。驻军箭数在 `sim/combat.md` 已声明未校准，因此这里只指出近战适用性，不断言实机应有的数值。可用 `volley.weapons` 把该兵种的 `max_extra` 设为 0 规避。建议默认公式仅用于有弹速的武器，或在规则预检中提示。

### F3（低）损失价值随后续科技变化

阵亡冲车原计 160 木 75 金。之后研究一项使冲车木材价减半的科技，同一次阵亡变为 80 木 75 金。实付账目 `spent` 不变。

`sim/run.py` 的 `loss_value` 用同一公式，两份报告彼此一致，所以这是口径问题而非对账错误。建议在 `sim/accounting.md` 写明“按终局价格估值”，或在死亡时记录当时价格。

### F4（低）布阵半径未跟随升级

构造规则使 `ram`（半径 0.45）经起始科技转为 `battering_ram`（半径 0.9）。4 辆自动布阵后最小中心距 1.1，小于所需的 1.8，与 `sim/armies.md` “互不重叠”的说明不符。固定位置单位使用升级后规格（`sim/armies.py:1316-1331`），两条路径不一致。

参考规则没有冲车升级，默认不触发。建议 `_formation_queue` 先解析席位别名，再用该席位的规格布阵。

## 已核对且通过

| 项目 | 案例与结果 |
|---|---|
| 编号映射 | 只绑 35、只绑 1258、两者都绑、名称互换，共 6 种索引，编号与名称均一一对应。缺失等级不可购买由已有测试覆盖 |
| 升级时计数 | 1 辆现役加 1 个排队的 1258，升级后变为 35：现役/总数由 `1258=1/2` 变为 `35=1/2`，训练完成后为 `35=2/2`，兵线始终不重复 |
| 编组计数 | `ram:2,battering_ram:3` 加起始升级科技，只生成 5 个 `battering_ram` |
| 升级后取消 | 排队时付 160/75，升级后取消仍退 160/75，不按新价 81/23 退款。再次取消返回 `empty`，不重复退款 |
| 生产建筑被毁 | 已付 104 记入 `interrupted`，退款为 0，预留人口归零 |
| 冲突命令 | 同一建筑同拍两条训练均拒绝，库存不变 |
| 同轮预算 | 同轮训练 1258 与 35，总价 241 木 98 金：恰好足够时两条都成交，少 1 木时只成交第一条 |
| 同拍击杀 | 两级冲车同拍击中 30 HP 房屋，实际伤害 30、溢出 154、击杀 1，不重复计击杀 |
| 守恒 | 6 局三席混战逐单位核对：初始 HP 减事件伤害等于终局 HP，造成等于承受，击杀等于死亡，且与 `sim/run.py` 的损失价值和剩余价值一致 |

说明：索引只提供 `battering_ram=1258` 时，内置的 `35 -> ram` 仍保留。两者是不同单位，不构成重复计数，但调用方应提供完整索引。

## 测试结果

环境为 Python 3.12.3、Linux，参数 `-E -S -B -m unittest`，未使用原生后端。

| 批次 | 通过 | 跳过 | 失败 |
|---|---:|---:|---:|
| 范围内两个测试文件，加对账、编组、战斗、经济等 17 个相关模块 | 163 | 0 | 0 |
| 其余 46 个引用相关模块或覆盖弹体与齐射的测试模块 | 426 | 6 | 0 |

跳过原因：2 项 Studio 测试需要 `aiohttp`，其中 1 项还需本机核验过的 live-v1 转换档。4 项需要 `AOE2_BOT_ROOT`。

第一批命令：

```sh
python3 -E -S -B -m unittest sim.tests.test_host_ram sim.tests.test_host_resources sim.tests.test_accounting sim.tests.test_armies sim.tests.test_host_accounting sim.tests.test_raid_report sim.tests.test_raid_evidence sim.tests.test_combat_projection sim.tests.test_host_groups sim.tests.test_host_catalog sim.tests.test_civ_research_effects sim.tests.test_economy sim.tests.test_repair_accounting sim.tests.test_system_accounts sim.tests.test_field_combat sim.tests.test_optional_combat_modes sim.tests.test_blast_targets sim.tests.test_projectiles sim.tests.test_construction
```

## 最小复现

在仓库根目录把下列代码存为仓库外的文件，以 `PYTHONPATH=. python3 -B 文件` 运行。只用公开参考规则和合成修改，不写入仓库。

```python
from math import hypot
from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize
from sim.armies import setup


def duel(systems, target, others, hz, ticks):
    raw = Rules.load().export()
    raw["types"]["archer"]["accuracy"] = 1
    w = World(Grid.plain(24, 16), [Slot(1, age=3), Slot(2, age=3)], hz=hz, trace=True,
              rules=Rules.from_dict(raw), systems=systems)
    a = w.spawn(1, "archer", (5.5, 8.5))
    t = w.spawn(2, *target)
    for row in others:
        w.spawn(2, *row)
    w.observe(1)
    w.issue({1: (Order(a, "attack", w.contact_id(1, t)),)})
    for _ in range(ticks):
        w.step()
    engine = sum(d for e in w.events if e["event"] == "impact" for _, d in e["splash"])
    r = summarize(w)
    return engine, r["players"]["1"]["combat"]["damage_dealt"]["splash"]["actual"], r["reconciliation"]["ok"]


line = {"projectiles": {"weapons": {"archer": {"mode": "line"}}, "default": None}}
area = {**line, "battlefield": {"weapons": {"archer": {"radius": 1.5, "falloff": "flat"}}}}
print("F1 missed (engine, reported, ok)", duel(area, ("ram", (8, 8.5)), [("knight", (8, 9.6))], 10, 30))
print("F1 false  (engine, reported, ok)", duel(line, ("knight", (9, 8.5)), [("knight", (8, 8.5))], 4, 12))

raw = Rules.load().export()
raw["types"]["ram"]["garrison"] = 4
for crew in (0, 1, 2, 4):
    w = World(Grid.plain(24, 16), [Slot(1, age=3), Slot(2, age=3)], hz=4, rules=Rules.from_dict(raw))
    house, ram = w.spawn(2, "house", (12, 8)), w.spawn(1, "ram", (10.4, 8), garrison=crew)
    w.issue({1: (Order(ram, "attack", w.contact_id(1, house)),)})
    for _ in range(8):
        w.step()
    print("F2 crew", crew, "house damage", 550 - w.units[house].hp)

raw = Rules.load().export()
raw["techs"]["cheap"] = dict(producer="workshop", age=3, seconds=1, cost=[0, 0, 0, 0],
                             effects=[dict(targets=["ram"], cost=dict(wood=.5))])
w = World(Grid.plain(24, 16), [Slot(1, age=3), Slot(2)], hz=2, rules=Rules.from_dict(raw))
shop, ram = w.spawn(1, "workshop", (8.5, 8.5)), w.spawn(1, "ram", (3, 3))
w.kill(w.units[ram], 0)
loss = lambda: summarize(w)["players"]["1"]["combat"]["deaths"]["loss_value"]
before = loss()
w.issue({1: (Order(shop, "research", item="cheap"),)})
w.advance(until=2)
print("F3 loss before/after later research", before, loss())

raw = Rules.load().export()
raw["types"]["battering_ram"] = dict(raw["types"]["ram"], radius=.9)
raw["techs"]["up"] = dict(producer="workshop", age=3, seconds=1, cost=[1, 0, 0, 0],
                          convert=["ram", "battering_ram"])
w, _ = setup(dict(seats=[dict(id=1, age=3, techs=["up"], roster={"ram": 4}),
                         dict(id=2, roster={"ram": 1})]), rules=Rules.from_dict(raw))
mine = [u for u in w.units.values() if u.owner == 1]
print("F4 min gap", round(min(hypot(a.x-b.x, a.y-b.y) for a in mine for b in mine if a is not b), 3),
      "required", 2 * w.spec(mine[0]).radius)
```

基线实际输出：

```text
F1 missed (engine, reported, ok) (4.0, 0, True)
F1 false  (engine, reported, ok) (0, 2, True)
F2 crew 0 house damage 127
F2 crew 1 house damage 127
F2 crew 2 house damage 254
F2 crew 4 house damage 381
F3 loss before/after later research 235 155
F4 min gap 1.1 required 1.8
```

## 未验证范围

- 没有真实 DAT、实机录像或私有规则参与，**不宣称 1258/35 的数值、驻军效果或伤害精度已与实机对齐**。测试中两级冲车的不同数值只用于区分身份。
- 422、548 两级冲车、原生 Rust 后端、Studio 联合转换档和 AOE2_BOT 合约未实测。
- 未运行全部测试，仅运行上表列出的范围。未运行正式训练或游戏。
- 守恒案例为短局合成混战，不含治疗、再生与修理。修理和交易账目由已有测试覆盖。

## 建议

1. 优先为 F1 单开修复工单，并以上述漏记和误记两例作为回归测试。
2. F2、F4 在引入允许冲车驻军或含冲车升级的规则前处理。
3. F3 先明确文档口径。

以上均待人工审核，本次不提交修复。
