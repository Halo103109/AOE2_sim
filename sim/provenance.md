# 属性溯源：文明与研究如何逐步改变数值

[`provenance.py`](provenance.py) 回答“这个数从哪来”。它列出文明、研究和升级对属性的每一步修改，包括来源、目标、字段、改前、改后和顺序。用于离线裁判和排查规则，对应[路线图](../ROADMAP.md)第二阶段 B01、B03、D06 和 [openage 核对](../docs/openage-research.md)的建议 2。

- **只读，按需调用。** 不写文件，不产生日志。对局、会话和命令行入口都不导入它。
- **不另写算术。** 它运行 `Rules.profile` 的同一段 Python 代码，只在每步之后记录。
- **每次自检。** `check` 分别核对步骤数值、展示值和来源，见[核对范围](#核对范围)。
- **属于裁判侧。** 接口不判断谁能看到结果。不要把对手的研究列表或溯源结果交给玩家控制器。

规则格式见[文明与科技](profiles.md)。

## 命令行

在仓库根目录运行。`--tech` 按研究顺序填写，用逗号分隔。

```sh
python -E -S -B -m sim.provenance --rules sim/standard.json --civ maritime --tech fletching,naval_drill,bodkin_arrow --target galley --field kind --field speed --field attack
```

输出节选：

```text
   4 turn 0  types.galley.speed: 1.43 -> 1.5444  (multiply=1.08)  civilizations.maritime.effects.0
  19 turn 1  types.galley.attack: 6 -> 7  (add=1)  techs.fletching.changes
  25 turn 2  panel.galley.kind: galley -> war_galley  (from=galley to=war_galley)  techs.naval_drill.upgrades
  56 turn 3  types.war_galley.attack: 7 -> 8  (add=1)  techs.bodkin_arrow.effects.0
final galley: kind=war_galley speed=1.5444 attack=8
values against Rules.profile: equal
shown result against Rules.profile: equal
sources against a new trace: equal
```

这一例同时有属性叠加和兵线替换。替换前后攻击都是 7，因为 `fletching` 的目标里有 `galley`，没有 `war_galley`。升级后的 7 是新船型的基础值，原来的 +1 没有带过去。

| 选项 | 作用 |
|---|---|
| `--rules` | 规则文件，省略时用内置 `reference.json` |
| `--civ`、`--tech` | 文明和研究顺序 |
| `--target` | 单位、建筑、科技或资源，可重复。单位会沿兵线追到现在的型号 |
| `--field` | 如 `hp`、`cost`、`cost.gold`、`attacks.3`，可重复 |
| `--changed-only` | 隐藏没有改变数值的步骤，保留被禁用的升级 |
| `--json` | 输出 `sim.provenance.v1` |

退出码 0 表示三项核对都一致，1 表示有差异，2 表示输入无效。

用 `--field` 点名的字段一定有明确答复：

| 情况 | 文本 | JSON |
|---|---|---|
| 数值为 0 或空 | `cost.wood=0`、`requires=()` | `final` 中照常列出 |
| 字段有效，但该目标没有，如没有成对攻防的单位查 `attacks.4` | `attacks.4=(absent)` | 列入 `absent` |
| 字段拼错，如 `cost.wod` | 报错，退出码 2 | 同左 |

不加 `--field` 时，文本的 `final` 行会省略零值和空值，并在行首注明。JSON 始终完整。型号用 `kind` 查看，`name` 不是可选字段。

## Python 接口

```python
from sim import Rules
from sim.provenance import check, report, trace

rules = Rules.load("sim/standard.json")
found = trace(rules, "cavalry", ("bloodlines", "cavalier_line"))
for step in found.history("knight", "hp"):
    print(step.turn, step.path, step.before, step.after)
assert check(found, rules) == []
document = report(found, rules, targets=("knight",), fields=("hp",))
```

查看已有对局的某一席时，传入 `w.rules`、`p.slot.civ` 和 `p.techs`。`p.techs` 是该席真实的生效顺序，已含起始时代带来的时代科技。

| 接口 | 内容 |
|---|---|
| `trace(rules, civ, researched)` | 全部步骤 `steps`、逐项研究小结 `turns` 和最终结果 `result` |
| `Trace.history(name, field)` | 一个名称的完整来历。替换前取旧型号的步骤，替换后取新型号的 |
| `Trace.final(name)` | 现在的数值，`kind` 为实际型号 |
| `replay(found, rules, result=None)` | 只核对步骤数值。返回差异列表，空列表表示一致。`result` 默认取 `Rules.profile` |
| `shown(found, rules, result=None)` | 只核对展示值，即 `found.result` |
| `origins(found, rules)` | 只核对来源链 |
| `check(found, rules, result=None)` | 三者都做。每条差异的 `part` 为 `values`、`shown` 或 `sources` |
| `report(...)` | JSON 文档，含筛选后的步骤、小结、核对结果和未覆盖项 |

## 核对范围

| 核对 | 做法 | 能发现 | 不能发现 |
|---|---|---|---|
| `replay` 数值 | 从基础规则起逐步重放，再与 `Rules.profile` 逐字段比较 | 漏掉有效步骤、前后值不衔接、最终值或替换关系有误。`6` 与 `6.0` 算不同 | 来源写错。互相独立的步骤调换后，数值仍然相同 |
| `shown` 展示值 | 把 `found.result` 与 `Rules.profile` 逐字段比较 | 展示的型号、数值、速率、补给或禁用项与实际不符 | 步骤本身有误 |
| `origins` 来源 | 用同一规则、文明和研究顺序重新生成轨迹，按位置逐字段比较全部 `steps` 和 `turns` | 序号不连续、调序、漏步、伪造的无效果步骤，以及错误的 `path`、`turn`、`operation`、`status`、`reason` 或小结 | 记录器或规则代码自身的错误，因为重新生成时用的是同一份代码 |

- `final` 和 `report` 展示的是 `found.result`。`Trace` 虽然不可变，内层字典仍可被调用方改写，所以要单独核对。先看 `check.equal`，再使用展示值。
- `replay` 和 `shown` 比较最终结果时，也核对每个单位和科技定义内部的 `name`。
- 步骤数或小结数不符时，只报告总数和第一处错位，后面的行都已移位。
- 规则标签或指纹不同，或输入无效时，没有可比较的面板，`check` 直接返回这一条差异。报告中 `equal` 和 `sources` 为 `false`，未运行的 `values` 和 `shown` 为 `null`，文本写作 `not checked`。
- `origins` 不是签名。它能查出记录与规则不符，不能证明记录由谁生成。

## 步骤字段

| 字段 | 含义 |
|---|---|
| `order`、`turn` | 全局顺序，以及第几项研究。文明开局修正的 `turn` 为 0 |
| `path` | 来源在规则中的位置，如 `techs.forging.changes`、`civilizations.X.on_research.feudal.0`。`convert` 与 `conversions` 统一写作 `upgrades` |
| `table` | `types` 单位和建筑，`techs` 科技费用与时间，`rates` 采集速率，`supplies` 补给量，`lines` 原始替换关系，`panel` 替换造成的面板变化 |
| `target`、`field` | 目标与字段。费用按资源拆开，攻防按类别拆开，如 `armors.4` |
| `operation` | 规则声明的运算。同一效果先乘后加。`round: half_up` 表示随后四舍五入为整数。`follows` 表示类别值随面板值同步 |
| `before`、`after` | 改前和改后 |
| `status`、`reason` | 见下表 |
| `resolved` | 仅用于 `lines`。这一步之后，沿替换关系走到底的型号。为空表示此刻成环 |

| 状态 | 原因 | 含义 |
|---|---|---|
| `changed` | | 数值已改变 |
| | `direct_only` | 只有直接映射改变，实际型号不变 |
| `unchanged` | `neutral` | 乘 1 且没有加数 |
| | `zero_base` | 基础值为 0，乘法无效 |
| | `cancelled` | 按规则所写的十进制数计算，乘与加恰好抵消，如 25 × 2 − 25 |
| | `rounded` | 有变化，但被取整或浮点精度抹掉 |
| | `already` | 兵线已经指向该型号 |
| | `no_class` | 面板变了，但成对攻防中没有对应类别，按类别计算的伤害不变 |
| `blocked` | `disabled` | 本文明禁用升级后的型号，兵线不变 |

`lines` 的 `before` 和 `after` 只是一个名称的**直接映射**，不是最终型号。例如先研究攻城冲车（`ram` 与 `battering_ram` 都指向 `siege_ram`），再研究 `capped_ram`，最后一行会是：

```text
lines.ram.line: siege_ram -> battering_ram  (to=battering_ram)  techs.capped_ram.upgrades  [direct link, ram resolves to siege_ram]
```

这不是降级。`battering_ram` 仍指向 `siege_ram`，所以没有新的 `panel` 步骤，最终型号还是 `siege_ram`。实际型号看 `panel` 的 `kind`、`resolved` 或 `Trace.final(name)["kind"]`。

每项研究的顺序是：`changes`、`effects`、文明的 `on_research`、`rates`、`supplies`、`upgrades`。没有任何步骤的研究仍在 `turns` 中列出。

`turns` 还给出四种提示，均不影响计算：

- `repeated`：重复研究。
- `unmatched`：`groups` 中的名称不存在，`Rules.apply` 会直接忽略。
- `premature`：固定前置科技或所需时代排在它后面。
- `absent`：固定前置科技不在列表里。竞技场可以直接指定科技，所以这不一定是错误。

`Rules.profile` 本身不检查前置和时代，对局中由下单流程检查。提示不判断建筑、`requires_any` 和起始时代。

## 重复与非法输入

拒绝条件和异常与 `Rules.profile` 相同。

| 输入 | 有文明或扩展效果的规则 | 仅有基础科技的规则，如 `reference.json` |
|---|---|---|
| 未知文明 | `ValueError` | `ValueError` |
| 未知科技 | `ValueError` | `KeyError` |
| 本文明禁用的科技 | `ValueError` | 不适用 |
| 重复科技 | `ValueError` | **接受，并再次叠加**。标为 `repeated` |

最后一项是既有行为，这里只标明，没有修改。正常对局不会触发，下单和开局时都会拒绝重复科技。

两类规则处理倒序升级的方式也不同。先研究 B→C，再研究 A→B 时，扩展规则让 A 直达 C，基础规则让 A 停在 B。溯源按各自的实际结果记录。

## 与原生后端的边界

- `trace` 始终运行 Python，从不调用 Rust。它解释的是 Python 规则依据，无法说明原生内核的内部步骤。
- `origins` 同样只用 Python。`replay`、`shown` 和 `check` 默认调用 `Rules.profile`。放在 `use_native` 与 `use_research` 内时，比较的是 Python 步骤与原生最终值。内核回退时比较的仍是 Python，需用 `research.report()` 确认 `completed["profile"]` 已增加。
- 逐拍对照和随机对照仍用[原有程序](native/research.md)。

## 未覆盖

以下修正不在 `Rules.profile` 中，报告的 `excluded` 会逐项列出：

| 位置 | 内容 |
|---|---|
| [`auras.py`](auras.py) | 范围光环对移速、攻速和攻击的瞬时修正，以及治疗 |
| [`harvest.py`](harvest.py) | 按采集来源配置的工种速率和载量，包括其中的文明与科技效果 |
| [`combat.py`](combat.py) | 单次命中的类别匹配、兵种加成、最低伤害和溅射 |
| `volley.py`、`bursts.py`、`attack_clock.py`、`projectiles.py` | 驻军箭矢、多段攻击、攻击节奏和飞行 |
| [`world.py`](world.py) | 文明的 `housing` 与 `free_housing` 人口供给 |
| [`economy.py`](economy.py) | 研究完成时的现有生命换算、已付款队列和已有农田 |

因此，溯源结果是**基础面板**，不能当作某一刻的战斗数值。它也不证明规则与原版游戏一致。没有做实机校准。

## 测试

无需安装依赖或游戏，也不联网。

```sh
python -E -S -B -m unittest sim.tests.test_provenance
```

[测试](tests/test_provenance.py)覆盖：

- **公开规则**：`reference.json` 与 `standard.json` 的每个文明，各取空列表、逐项单独研究、正序、倒序和随机顺序，与 `Rules.profile` 比较。
- **扩展夹具**：原生对照所用的公开夹具与随机规则，含成对攻防、触发效果、两级兵线、禁用、取整和补给。
- **数值负例**：逐条删除或改写有效步骤，打乱顺序，换用其他规则，`int` 改成 `float`，以及让替身后端返回错误的数值或名称，都必须报告差异。
- **来源负例**：用两个互相独立的步骤，逐一篡改来源字段和小结、调序、漏步或伪造无效果步骤。数值重放仍然通过，来源核对必须拒绝。
- **展示值负例**：改写结果中的型号、生命、速率、补给或费用，报告必须标明不一致。
- **兼容**：只覆写 `apply(self, types, tech)` 的 `Rules` 子类可正常运行。未启用溯源时，内部调用参数与原来相同。
- **隔离**：读取不改变对局、分叉、事件或规则指纹。正常对局不传观察者，也不导入本模块。
