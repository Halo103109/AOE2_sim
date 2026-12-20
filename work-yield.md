# 采集消耗与到手量的整数比例

[采集模块](harvest.py) · [经济时钟](economy.py) · [专项测试](tests/test_work_yield.py) · [采集来源说明](harvest.md)

原先每从资源点取走 1 单位，工人就装载 1 单位。[工种说明](../docs/sim-work.md)列出的玛雅、哥特狩猎、鞑靼牧羊和穆伊斯卡团队加成，会把工作速率与资源利用率放在一起改变。本模块只提供可选的换算能力。真实倍率尚未核实，因此没有写入任何文明数值、默认配置或文明判定。

## 配置

在任一来源下按工种加入 `yield_ratios`。下例是公开的人造规则，不对应游戏数值：

```python
from sim.harvest import default_config

cfg = default_config()
cfg["sources"]["berry"]["yield_ratios"] = {
    "villager": {"consumed": 1, "carried": 2, "labor": "carried"},
}
```

| 字段 | 含义 | 约束 |
|---|---|---|
| `consumed` | 资源点每消耗多少单位 | 1 到 1000 的整数，拒绝布尔值与小数 |
| `carried` | 换成多少单位工人货物 | 同上 |
| `labor` | 劳动时钟度量哪一边 | 必填，`"carried"` 或 `"consumed"` |

- `labor: "carried"`：一单位劳动装载一单位货物。收入速度与 1:1 相同，资源点按 `consumed/carried` 消耗，相应变得更耐采或更不耐采。
- `labor: "consumed"`：一单位劳动消耗资源点一单位。资源点消耗速度与 1:1 相同，货物按 `carried/consumed` 增减。实现上将该工种在此来源的每拍工作量乘以 `carried/consumed` 并向下取整到微单位，与其他倍率一样不随频率变化。
- 来源中未列出的工种按 1:1 计算。只要某来源配置了 `yield_ratios`，它的所有节点都走换算路径，不让 1:1 工人绕开未结清的零头。
- 键须在来源的 `gatherers` 内；未知字段、缺 `labor`、越界值均报 `ValueError`。`yield_ratios` 不能与 `growth` 同用。成熟量以资源点单位计，两者的组合规则尚未定义。
- 空字典或不写该字段时导出、指纹、存档和摘要与旧版逐字节相同。测试用改动前代码生成的世界校验和、采集状态摘要和核账摘要做固定比对，覆盖 1 Hz 与 4 Hz。

## 记账

工人装载 `g` 单位货物时，资源点按精确有理数记 `g × consumed / carried` 的消耗。只有整单位才从 `node.amount` 扣除，不足一单位的部分记为该节点的 `owed`，始终在 `[0, 1)` 内，并由节点余量担保（`owed <= node.amount`）。一名工人最多可取 `floor((amount - owed) × carried / consumed)`，同时受携带空间和已完成劳动限制。

- 玩家账：`collected` 仍是实际装入货物的数量，因此原有核账 `collected = delivered + 携带中 + lost` 不变，`sim/accounting.py` 无需修改。
- 节点账：`initial + renewed + upgraded = amount + collected + decayed + destroyed + settled`。其中 `collected` 是因装载而扣除的整单位。
- 换算账：`collected + settled + owed = converted + written_off`。`converted` 按 `carried[席位][工种] × consumed / carried` 由配置重算，不存储，因此伪造的货物数会让审计或读档失败。额外产出或损耗就是 `carried` 与 `converted` 之差，可从状态逐节点核对。
- `settled` 是离开资源点但没有变成货物的整单位，`written_off` 是其中未换算的部分，均显式入账，并发出裁判事件 `harvest_yield_written_off`（`cause`、`amount`、`residue` 分子分母、`remaining`）。

### 什么时候核销

| 情况 | 处理 |
|---|---|
| 余量不足以给当前工人换出一整单位货物，且他已攒满一单位劳动 | 余量全部核销，原因为 `stranded`。工人随后交货或空闲，劳动不再增长 |
| 腐败将要吃到含零头的那一单位 | 先核销这一单位，原因为 `decay`，再按原规则腐败。耗尽事件的原因记为 `decay` |
| 带零头的供给建筑被毁 | 该单位计入 `settled`，其余计入 `destroyed`，原因为 `destroyed` |
| 补种 | 节点余量为零时 `owed` 必为零。换算账跨补种累计，不重置 |

`stranded` 按触发工人的比例判断。若同一节点上另一工种比例更好，本可取走这点余量，此规则仍会核销，这是一项已知的保守简化。

## 已覆盖的情形

`python3 -E -S -B -m unittest sim.tests.test_work_yield -v`，共 16 项：

- 两种劳动口径的逐秒对照：`carried` 口径下货物时间线与 1:1 相同；`consumed` 口径下资源点时间线相同，货物等于精确劳动乘比例后取整。
- 5 种比例在 1 Hz 与 4 Hz 下前 5 秒及采完后的状态完全一致。
- 两名相邻工人在同一拍争最后一单位：1:4 时按单位顺序分得 3 和 1，没有多发；3:4 时剩余四分之一单位被核销，只有一次事件。
- 损耗比例 3:1 的余量核销、劳动不再累积；携带上限及来源 `gatherer_capacities` 对每趟的限制。
- 换岗保留整数货物并清空旧点劳动；死亡损失货物入 `lost`；田地被毁、腐败吃到零头时各自结清。
- 补种后累计、`state()` 与 `from_state` 往返、`fork` 一致、6 种篡改与缺字段被拒绝；`Session` 中途存档重载后 200 拍校验和一致，席位为 3 和 6。
- 席位 2 和 5 共采一个节点，各自 `collected`、库存与节点分席位货物相等。
- 8 个种子随机组合比例、劳动口径、腐败、频率、携带量和工人数，每拍审计，检查零头小于 1、货物不超过消耗所担保的量。无腐败时货物总量恰为 `floor(supply × carried / consumed)`。
- 另以 5 个人为植入的缺陷做了一次性反证：丢掉零头、不核销余量、毁田或腐败不结清、忽略劳动口径，每项都会让测试失败。这类反证不在仓库中保存。

## 边界

- 这是离线合成规则，不代表游戏机制。具体文明是否按 `carried` 或 `consumed` 口径、取整和零头如何处理，都需要实机校准后才能配置。
- 未接入预检（`sim/preflight.py` 不检查 `yield_ratios` 中的工种名是否存在于单位规则），也没有在 `harvest.md`、观察室或原生内核中展示。工种名拼错时该比例不会生效。
- `collected_by_owner` 记录触发整单位扣除的席位。不同席位交替采集时，零头可能由另一席位结清，各席位的实际货物以 `yield.carried` 为准。
- 团队加成、狩猎、牧羊的适用对象与条件仍需另行建模，本模块只提供每个来源每个工种的固定比例。
