# 野生动物：独立个体、行为和生成

[实现](wildlife.py) · [公开演示参数](wildlife.json) · [测试](tests/test_wildlife.py) · [Studio 测试](tests/test_wildlife_studio.py) · [采集](harvest.md) · [系统分派](systems.md)

默认不启用。旧开局、旧存档和诊断配置的指纹与行为不变，[冻结记录](tests/wildlife_frozen.json)取自加入本模块之前的 main。

> **数值来源**　仓库自带的 `wildlife.json` 是公开演示参数，不是原版数值。行为是有界近似，不代表原版完整规则。

## 启用

```powershell
py -3.11 -E -S -B -m sim match --rules sim/standard.json --openings sim/combined.json --wildlife --seed 17 --seconds 900
```

`--wildlife 文件` 换用自己的参数文件。Studio 在「常规对局」勾选「野生动物」。代码中使用 `wildlife.opening(book, profile)`，它返回一份新开局，摘要与原开局不同，原开局不被修改。开局必须已有 `harvest` 系统。来源为 `herd`、`hunt` 的通用食物点会被独立动物替代，浆果、鱼和农田不变。因此食物总量与原开局不同，两者的胜率和经济结果不能直接相比。

## 四类行为

| 行为 | 演示物种 | 规则 |
| --- | --- | --- |
| `herd` 可驯养 | 羊、山羊、火鸡 | 沿用[羊群对象](../docs/script-host.md#一群牲畜与多个可选对象)的归属、争夺和移动。不能被攻击，也不反抗 |
| `prey` 狩猎 | 鹿 | 先击倒才有食物。受击未死时背向猎人逃跑。给出 `alarm_radius` 时，有人靠近也会逃跑 |
| `defensive` 受击反抗 | 野猪、西猯 | 先击倒才有食物。受击前不动，受击后追咬攻击者，可以被引走。目标离出生点超过 `leash` 时放弃并返回 |
| `predator` 主动攻击 | 狼、美洲豹 | 看见 `sight` 内的陆地单位就追咬，同样受 `leash` 限制。没有食物，也不是资源点 |

- 采集单位对活的鹿或野猪执行 `gather` 时按 `hunters` 的射程和装填时间出手，所需次数由生命和攻击决定。击倒后由 `sim.harvest` 接管采集和腐败。食物只有这一本账。
- 有攻击力的单位在武器够得到猛兽时自动还手，占用自己的装填时间。
- 动物造成的伤害记为 `damage` 事件，`weapon` 是物种名，行为者编号为 0。阵亡原因为 `wildlife`。击倒和出手分别记为 `wildlife_killed`、`hunt_strike`、`wildlife_struck`。
- 报告的 `systems.wildlife` 按物种列出放置、存活、击倒、归属、出手、咬击、致死单位数，以及剩余、已采和腐败的食物。

## 参数文件 `sim.wildlife.v1`

| 字段 | 内容 |
| --- | --- |
| `provenance` | `kind` 为 `illustrative` 或 `converted`。后者必须有 `rules_sha256`，可附 `build`、`note` |
| `species` | 物种名到数值。`{"as": "sheep"}` 表示同数值的替代物种，画面仍显示自己的名字 |
| `hunters` | 单位名到 `range`，可选 `damage`、`reload`，缺省时用该单位规则里的攻击和装填 |
| `sources` | 每种动物沿用哪个已有采集来源的速率和腐败 |
| `replaces` | 被替代的通用来源 |
| `groups` | `species`（多个时每图抽一种）、`count`、`distance`、`spread`、可选 `terrains` |

各行为的必填数值：

| 行为 | 必填 | 可选 |
| --- | --- | --- |
| `herd` | `food`、`speed`、`capture_radius` | |
| `prey` | `food`、`speed`、`hp`、`flee_distance` | `armor`、`alarm_radius` |
| `defensive` | `food`、`speed`、`hp`、`attack`、`reload`、`reach`、`leash` | `armor` |
| `predator` | `hp`、`speed`、`attack`、`reload`、`reach`、`leash`、`sight` | `armor` |

未知数值写 `null` 或省略。载入时一次列出所有未知项并拒绝开局，不会代填。唯一的例外是羊的 `speed` 和 `capture_radius` 为 `null` 时，取原开局 `livestock` 里已有的值。

## 生成

- 同一种子、地形、席位数和间距总是得到相同的动物。抽样使用独立的随机流，不改变世界其他抽样。
- 优先给所有席位相同的相对偏移，按各席朝向镜像。地形不允许时，各席在相同距离上分别选角度。
- 每只动物都在从本席起始单位步行可达的空地上，离自己的城镇中心比离别人的近，不落在水面、森林、障碍或其他资源上。
- 有一席放不下时，所有席位都不放这一组，并记入 `unplaced` 和 `wildlife_unplaced` 事件。
- 演示参数在海岸图不放狼，群岛图不放野猪和狼。

## 观测和显示

- 席位的 `View.wildlife` 只含当前视野内的动物。猛兽没有编号。走进迷雾的动物只留下最后见到的资源点。
- 裁判画面的 `views.*.wildlife` 每行有物种、行为、动作、位置，以及适用时的生命、食物和归属。相应的食物点带 `species`。
- 没有启用本模块的观测和画面不增加任何字段。

## 转换档

Studio 先核验固定的规则和开局指纹，再派生带动物的开局。`live-v1/wildlife.json` 存在时使用它，并要求 `kind` 为 `converted` 且 `rules_sha256` 等于当前规则指纹。不存在时使用演示参数并在界面标明。该文件目前没有固定摘要，所以界面写明「指纹未经仓库核验」。配置摘要写入世界状态和 `meta.wildlife.config`，数值不同的两局不会有相同的状态摘要。

转换端发布新档需要：

1. 从本机资料导出每个物种的食物量、生命、速度、护甲、攻击、装填、射程、视野、驯养距离、逃跑和追击范围。查不到的写 `null`。
2. 导出村民的狩猎射程、对动物的伤害和装填，以及各物种的采集速率和腐败。
3. 导出各地图每席的动物种类、数量和距离。
4. 写入 `rules_sha256`，与 `rules.json` 放在一起。
5. 核对后把该文件的摘要固定到 `sim/converted.py`，并补一份对照记录。

## 已知近似和未实现

- 没有对猛兽的攻击命令，单位只会自卫。城镇中心、箭塔等建筑不射击动物。
- PER 脚本能分辨动物资源点的来源，但看不到猛兽，也没有对应的威胁事实。
- 狩猎不检查弹道和遮挡，不计散布。对动物的伤害只用基础攻击减单一护甲，不使用成对攻击类别。
- 腐败从第一次采集开始，不从击倒时开始。
- 动物之间、动物与单位之间没有碰撞。
- 内置策略不会按危险程度挑选猎物，可能派少数村民打野猪并受损。
- 视野内的猎物不会成群受惊，也没有繁殖、尸体外观变化和物种特有技能。
- Rust 内核没有本模块的专用实现，行为由 Python 执行。
