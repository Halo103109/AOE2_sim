# Rust 命令执行

[Rust 实现](src/command.rs) · [Python 适配器](command.py) · [对照检查](../command_check.py) · [测试](../tests/test_native_command.py) · [C ABI v1](abi.md)

可选模块，接管 `World.issue`：同拍多席排序、目标句柄换算、冲突、合法性、资源与人口预约、动作状态转换和回执。回执的[执行序号](../gather-access.md#依据执行序号)与 Python 相同，由 Python 侧在每条命令结算时写入。默认仍走 Python 的 `World._issue`，它也是对照基准。模块不做 AI 决策，也不重写战斗、经济和科技的数值规则。

```python
from sim.native.command import use_commands

with use_commands("/abs/path/to/libaoes_native.so") as api:
    world.step({1: orders})
    print(api.report())
```

- 只接受显式传入的本地绝对路径，规则与 `use_native` 相同。两者互不开启，可以嵌套使用。
- crate 的 `aoes_version` 仍为 1，原有五个符号不变。命令接口另有 `aoes_command_version`，当前为 1。没有该符号的旧库可继续用于 `use_native`，传给 `use_commands` 时直接报错。
- Rust 返回错误时抛出 `RuntimeError`，不会改走 Python。处理方法见[出错边界](#出错边界)。
- 世界对象不保存任何原生状态，存档、分叉和续跑可在两种实现之间切换。

## 分工

| 步骤 | 执行者 |
|---|---|
| 攻击和采集句柄换算、同一单位的冲突、多席结算次序、回执次序 | Rust `aoes_command_schedule` |
| 单位归属、驻扎、出局、视野、队列长度、重复科技、人口上限、付款能力、退费、农田占用、地基占位、登船容量 | Rust `aoes_command_execute` |
| 同一批内的库存、预留人口、队列项目和农田占用的逐条变化 | Rust `aoes_command_execute` |
| 价格、前置条件、生产建筑、结盟、武器能否命中、采集资格、存放点、地形、视距 | 原有 Python 规则模块，结果以事实位传入 |
| 种子和拍数决定的席位优先级 | `sim.contention`，结果作为排序键传入 |
| 写入世界、扣款、退款、事件 | Python，和参考路径共用 `sim/economy.py` 中的函数 |

每段执行完后，适配器核对 Rust 账本与世界中的库存和预留人口，不一致即报错。

## 出错边界

一批命令可能分几段提交：成功的 `build` 或 `renew` 会改变地图，需由 Python 执行的命令也会隔开前后两段。每段在 Rust 返回并通过检查后才写入世界，段与段之间没有整批回滚。

| 何时出错 | 异常 | 世界 | 处理 |
|---|---|---|---|
| 还没有任何命令结算 | `RuntimeError` | 没有改变 | 可以关闭本模块后用 Python 重发整批 |
| 已有命令结算 | `PartialBatch`（`RuntimeError` 的子类） | 已结算的命令已扣款、入队并写入事件 | **不要重发整批**，否则会重复扣款。从发令前的快照继续 |

`PartialBatch.settled` 按执行次序列出已结算的 `(席位, 命令, 理由)`，理由为空表示接受。`unsettled` 列出没有回执的命令。已接受的 `retire` 在整批末尾才执行，此时尚未执行。

Python 规则模块自身抛出的异常不包装，与不启用本模块时相同。测试用替身触发上述错误，只检验适配器的处理，不代表真实库出现过这些错误。

## 覆盖范围

Rust 裁决：`idle` `move` `assault` `guard` `attack` `train` `research` `cancel` `gather` `drop` `build` `renew` `finish` `board` `retire`，以及未知动词和冲突。`command.rs` 中 29 种拒绝理由和 13 种动作转换都有直接用例，`command_check` 缺少任何一种即失败。

以下命令仍由 Python 执行，逐条计入 `report()["python"]`：

| 原因 | 内容 |
|---|---|
| `module` | 已启用的附加模块动词：交易、外交、姿态、巡逻、修理、集结、庇护、治疗、圣物、投降等。冲突和次序仍由 Rust 判定 |
| `unload` | 卸载要改动多名乘客的位置 |
| `livestock` | 牲畜使用负数编号的独立命令 |
| `fortifications` | 启用城防模块时的 `build`，会替换已有墙段 |
| `point` `range` `type` `order` | 坐标、整数或字段类型无法精确装入数组。`order` 也包括单位当前命令中的字段，例如 `item` 是列表 |
| `stale_node` | 资源点已不在世界中，保持原有异常 |
| `override` | 子类或实例改写了命令入口，整批交给 Python |

`range` 和 `type` 如在排序前发现，整批由 Python 执行。空批次不调用 Rust，也不计数。移动、采集、建造等命令在后续各拍的推进不属于本模块。

## 数组布局

`Z=size_t, L=int64_t, D=double, I=uint32_t, J=int32_t`。长度均为元素数。指针、对齐、溢出和重叠检查与 [ABI v1](abi.md) 相同。所有整数的绝对值不得超过 2^53。出错返回 `-1`，不写输出。

```c
I aoes_command_version(void);
J aoes_command_schedule(const L* requests, Z, const L* seats, Z, const L* handles, Z,
                        I settings, L* out, Z);
J aoes_command_execute(const L* orders, Z, const D* order_points, Z,
                       const L* units, Z, const D* unit_points, Z,
                       const L* seats, Z, const L* visible, Z, const L* jobs, Z,
                       const L* claims, Z, const L* sites, Z, const L* blockers, Z,
                       Z width, Z height, L* out, Z, L* ledger, Z);
```

`schedule` 成功返回 1：

| 数组 | 每行 |
|---|---|
| `requests` | 席位下标、单位、动词、目标、是否为带数额的援助 |
| `seats` | 玩家编号、优先级、已知资源点数量 |
| `handles` | 席位下标、公开句柄、单位编号 |
| `settings` | 位 0 姿态、位 1 庇护、位 2 独立集结 |
| `out` | 四列依次存放，各 n 个：结算次序、换算后的目标、冲突、回执次序。采集目标为资源点下标或 -1 |

`execute` 返回已裁决的命令数。成功建造或重播后提前返回，适配器更新地图后重新打包余下命令：

| 数组 | 每行 |
|---|---|
| `orders` | 席位、单位、动词、目标、有无坐标、项目、冲突、事实位、人口、四种价格 |
| `units` | 编号、席位、所在容器、剩余工时、已用容量、队列长度、标志位、容量、资源点、上次采集点、当前命令的动词/目标/有无坐标/项目、队首人口、队首项目、队首四种已付资源 |
| `seats` | 出局、人口上限、人口、预留人口、四种库存、`visible` 起止下标 |
| `jobs` `claims` | 席位与排队项目；席位、村民与采集点 |
| `sites` `blockers` | 命令行号与地基格；被单位或资源占用的格 |
| `out` `ledger` | 理由、动作；每席预留人口与四种库存 |

`order_points` 和 `unit_points` 每行为 x、y。项目和资源点使用本次调用内的小整数编号，因为农田资源点编号超过 64 位。动词、理由、动作和各标志位的编号以 `command.rs` 中的常量为准，测试逐项核对 Python 副本。

## 验证

```sh
cargo test --offline --manifest-path sim/native/Cargo.toml
cargo build --release --offline --manifest-path sim/native/Cargo.toml
python -E -S -B -m sim.command_check /abs/path/to/libaoes_native.so --output commands.json
SIM_NATIVE_LIBRARY=/abs/path/to/libaoes_native.so python -E -S -B -m unittest sim.tests.test_native_command
```

`command_check` 分为 `plain`、`modules`、`priority`、`matches`、`scripts` 五组，可用 `--group` 在不同进程中并行。前三组在同一夹具中运行逐条指定预期理由的命令、无法装入数组的输入和随机批次，分别对应原引擎、启用七个模块、按席位优先级结算。`matches` 和 `scripts` 运行内置控制器与 PER+XS 短局，再把它们实际发出的命令延迟重发或交给另一席，另查分叉和存档续跑。每批比较回执、事件和世界校验和。输出包含 Rust 调用次数、按动词和结果统计的覆盖矩阵、动作转换次数，以及全部 Python 回退。

未设置 `SIM_NATIVE_LIBRARY` 时跳过需要真实库的测试。检查只证明行为一致，不测速度。打包数组有固定开销，小批命令可能比 Python 慢，加速效果需另行测量。
