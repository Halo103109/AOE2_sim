# Rust 科技内核（`aoes_research_*`）

[Rust](src/research.rs) · [适配器](research.py) · [对照程序](research_check.py) · [测试](../tests/test_native_research.py) · [基础 ABI](abi.md)

科技、文明修正和升级映射的可选原生实现。默认关闭，Python 仍是规则依据。内核只做计算，扣款、事件、回执、随机数和存档都留在 Python。

## 启用

```python
from sim.native import use_native
from sim.native.research import use_research

with use_native("/abs/path/libaoes_native.so") as api, use_research(api) as research:
    ...
    print(research.report())
```

- 只用 `use_native` 时行为与以前完全相同，不会启用科技内核。
- 基础 ABI 仍为 v1，原有五个符号不变。本扩展用独立的 `aoes_research_version()`，当前为 1。
- 旧动态库仍可用于 `use_native`。对它调用 `use_research` 会抛出 `RuntimeError`，不会静默改用 Python。

## 覆盖

| 内核 | 对应的 Python | 内容 |
|---|---|---|
| `profile` | `Rules.profile`、`civilizations.derive` | 文明修正、科技按研究顺序叠加、触发效果、整数取整、成对攻防类别、采集速率、补给量、升级线、禁用与重复研究 |
| `admit` | `economy._queue` 的研究分支 | 队列、未知或过期科技、重复、地点、年龄、前置、禁用、资源，按原顺序给出第一个拒绝原因 |
| `convert` | `economy._complete_tech` 的单位部分 | 单位类型、按比例保留的 HP、已付款队列、人口、住房和预留人口 |
| `reach` | `progression.reachable_items` | 年龄、前置、替代前置和禁用下的可达集合 |

位置、命令、路径和队列进度不传给内核，因此升级不会改动它们。规则中没有团队共享科技，每个席位独立计算，对照夹具会检查盟友不受影响。

不覆盖：

- `plan_target`、`next_actions` 等规划打分，仍为 Python。其中的 `Rules.profile` 调用会用内核。
- PER 的 `research-status` 等脚本查询、训练和建造的合法性检查。
- 光环、连发中断、已有农田的补给缩放，仍由原模块在 `_complete_tech` 中处理。
- `sim.batch` 和 `sim.native_check` 的命令行没有加入这个开关。

## 回退与计数

`report()` 给出 `calls`（进入原生函数的次数）、`completed`（采用的结果）和 `fallbacks`（`内核/原因`）。

| 原因 | 含义 |
|---|---|
| `invalid` | 规则本身拒绝该输入，由 Python 抛出原有异常 |
| `unsupported`、`integer_range`、`not_finite` | 数值超出精确范围，例如绝对值大于 2^53 的整数 |
| `unknown_name` | 状态里有规则表以外的名称 |

`Rules.profile` 接受只能遍历一次的可迭代对象，内容在开头保存一次，原生路径和 Python 回退使用同一份。

`convert` 的输出先检查长度、编号、标志和合计，全部通过后才写入世界。`completed` 只统计已完整解码的结果，格式错误抛出 `RuntimeError`，世界不变。

除 `invalid` 外，`use_research(api, strict=True)` 会抛出 `Unsupported`。返回 `-1` 或未定义的状态说明缓冲区或动态库有错，始终抛出 `RuntimeError`。规则文件中的未知属性仍由 `Rules` 在载入时拒绝。

`Rules.apply` 会忽略 `groups` 中不存在的名称，这是原有行为，内核保持一致。

## 接口

所有长度都是元素数。输入为 `uint64_t` 字流，逐字检查边界。输出缓冲区长度必须恰好等于结果长度，出错时不写入。每次调用不保留状态。

```c
uint32_t aoes_research_version(void);
int32_t aoes_research_profile(const uint64_t *rules, size_t nr, const uint64_t *faction, size_t nf,
                              const uint64_t *researched, size_t nt, uint64_t *out, size_t no);
int32_t aoes_research_admit(const uint64_t *graph, size_t ng, const uint64_t *aliases, size_t na,
                            const uint8_t *flags, size_t nf, const uint64_t *state, size_t ns);
int32_t aoes_research_reach(const uint64_t *graph, size_t ng, const uint64_t *aliases, size_t na,
                            const uint8_t *flags, size_t nf, const uint64_t *state, size_t ns,
                            uint8_t *out, size_t no);
int32_t aoes_research_convert(const uint64_t *kinds, size_t nk, const uint64_t *units, size_t nu,
                              uint64_t *out, size_t no);
```

返回值：`1` 成功，`-1` 参数或运行错误，`-3` 超出精确范围，`-4` 规则拒绝。`admit` 成功时返回 `0` 到 `5`：接受、队列不可用、未知或过期、重复、锁定、资源不足。

编码约定：

- **数值**占两个字：标记 0 加 `int64`，或标记 1 加 `double` 的位模式。这样 Python 的 `6` 和 `6.0` 不会混淆。成本、人口等固定为整数的字段只占一个字。
- **列表**先写行数，再写各行。
- **编号**先类型后科技，顺序与规则文件相同。`rules` 内的目标写成 `(0 类型, 1 科技, 2 分组; 编号)`。
- **属性编号**见 `research.py` 的 `ATTRIBUTES`，资源顺序为食物、木材、黄金、石头。
- **`flags`** 每项一个字节：1 已完成，2 已研究，4 排队中，8 禁用。

| 字流 | 布局 |
|---|---|
| `rules` | 是否扩展规则，类型数，科技数，分组数，补给数；各类型；各科技；4 个速率；补给量 |
| 类型 | 分组，有占地，可采集，远程，占人口，最小射程，18 个属性，4 项成本，攻击类别，护甲类别 |
| 科技 | 时间，4 项成本，分组，固定增量，升级对，效果，速率，补给 |
| 效果 | 目标，加数，乘数，成本系数 |
| `faction` | 禁用项，替换对，效果，速率，初始补给，触发（科技，效果） |
| `profile` 输出 | 各类型（是否改动，18 个属性，成本，攻击值，护甲值）；各科技（是否改动，时间，成本）；速率；补给量；升级线（数量，补零到类型数） |
| `graph` | 类型数，科技数，各项偏移；每项为年龄、新年龄、有占地、水上、生产地、前置、可选前置、所需数量、替代前置 |
| `admit` 的 `state` | 未完工，队列长度，项目，所在建筑类型，年龄，4 项成本，4 项库存 |
| `reach` 的 `state` | 允许水上，有年龄上限，上限，起始类型 |
| `kinds` | 每类型 8 个字：升级后类型，定义是否改变，新旧 HP、人口、住房（先旧后新） |
| `units` | 每单位：类型，HP，已完工，队列数，各任务（项目，人口） |
| `convert` 输出 | 每单位：类型，HP，是否改变，各任务（项目，人口）；最后是人口、住房、预留人口的增量 |

## 验收

```sh
cargo test --offline --manifest-path sim/native/Cargo.toml
cargo build --offline --release --manifest-path sim/native/Cargo.toml
python -E -S -B -m sim.native.research_check /absolute/path/to/library
SIM_NATIVE_LIBRARY=/absolute/path/to/library python -S -B -m unittest sim.tests.test_native_research
```

`research_check` 只用仓库内的公开规则和虚构升级，每拍比较两种后端的状态、规则表、事件、回执和各席观察。

- **夹具**：同拍竞争、重复与失效研究、文明禁用、盟友隔离、弓兵线、1258/35 两级冲车、受伤和排队中的升级、保存后跨后端恢复与分叉。
- **随机对照**：随机规则和研究顺序下的 `profile` 与 `reach`，异常文本也须一致。
- **短对局**：内置控制器的常规局。

首个差异、预期情形消失、任一内核未执行或出现意外回退都会报错。该程序不测速度。性能须在独立机器上另行测量，每次调用的打包成本也要计入。
