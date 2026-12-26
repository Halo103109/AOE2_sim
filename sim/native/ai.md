# 原生 AI 决策（`aoes_ai_*`，版本 2）

[绑定](ai.py) · [Rust](src/ai.rs) · [对照工具](ai_check.py) · [测试](../tests/test_native_ai.py) · [ABI v1](abi.md)

可选。默认全部由 Python 执行，Python 也是唯一的语义基准。`use_native_ai` 与 `use_native` 相互独立，可单独或同时使用。ABI v1 的函数、版本号和旧动态库行为都没有改变。旧库没有 `aoes_ai_version`，请求原生 AI 时会按名称明确报错，不会静默改用 Python。

```python
from sim.native.ai import use_native_ai

with use_native_ai("/abs/path/to/libaoes_native.so") as ai:
    match.run(600)              # ScriptMatch、run()、Session 等均无需改动
    print(ai.report())          # 原生调用数、原生规则数，以及留在 Python 的原因
```

只接受显式给出的本地绝对路径。不读环境变量，不搜索路径。

## 原理

**脚本。** 装载、条件编译和 XS 语法分析仍由 Python 完成。Rust 接收展开后的规则记号和 XS 语法树，自行识别指令、操作数前缀、常量、寄存器范围和参数个数，编译成按席位区分的只读程序。扫描时从当前规则开始连续执行。遇到自己不能完整执行的规则，就撤销该规则已做的全部改动，把它原样交回 Python 执行，随后继续。因此：

- 涉及世界写入、近似登记、预算耗尽或报错时，Python 接手续跑。保留原错误文字、规则号和回滚行为。
- 每条规则要么完整由 Rust 执行，要么完整由 Python 执行。
- 预算逐条扣除，XS 指令数、调用深度、数组和日志上限与 Python 相同，没有放宽。

**外部服务。** 原生扫描期间，`frame.goals` 和 `frame.sn` 是由 Rust 同步的寄存器对象。标准服务 `HostServices` 每次都经 `frame` 读取，因此可以使用。其他服务可能缓存这两个字典，或依赖其他 `frame` 字段，所以默认整次扫描都由 Python 执行，计入 `scan:unadapted-service`，在此之前不做任何原生改动。确认服务符合以下条件后，可在该类中声明 `native_registers = True`：

- 每次都经 `frame.goals`、`frame.sn` 读写，不保存这两个对象。
- 不依赖本条规则没有设置过的其他 `frame` 字段。

声明不会被子类继承，在实例上替换方法也会使它失效。扫描结束后，`frame` 恢复原来的字典对象，`pc`、`next`、`op` 与 Python 执行后相同。

**内置控制器。** 只加速 `sim.settlement` 中的三个查询。Python 的 `math.dist` 与原生距离可能差最后几位，因此差值不超过 `1e-9` 的比较一律不在 Rust 中定论。选址返回候选短表，由 Python 用精确距离定夺。攻击目标遇到这种情况时，该单位整体交回 Python。

**可见性。** 传入的只有本席寄存器、本席 `View` 中的单位与资源，以及公开地形。接口没有 `World`、其他席位状态或裁判数据的参数。

## 覆盖矩阵

| 范围 | Rust 执行 | 留在 Python |
| --- | --- | --- |
| 条件 | `true` `false` `goal` `strategic-number` `up-compare-goal/sn/const/flag` `timer-triggered` `up-timer-status` `game-time` `random-number` `player-number`，以及 `and or not nand nor xor xnor`（含短路） | 未适配的世界条件，标志位的大小比较（近似） |
| 动作 | `set-goal` `set-strategic-number` `up-modify-goal/sn/flag` `up-get/set-indirect-goal` `up-get-rule-id` `up-jump-rule/direct` `enable/disable/up-set/up-get-timer` `up-get-precise-time` `generate-random-number` `disable-self` `do-nothing` `up-log-data` `up-change-name` | 训练、建造、研究、搜索、攻击、外交等全部世界指令。遇到这类动作时由 Python 重新执行整条规则 |
| 标准宿主的席位条件 | `player-valid`、`player-in-game`、`stance-toward`、`players-stance`。仅限解析后为 1 到 8 的玩家编号 | 玩家组、自定义范围外编号、依赖组选择副作用的查询 |
| 标准宿主的坐标 | `up-add-point`、`up-get-point-distance` 操作合法的成对目标寄存器 | `up-copy-point` 交回宿主以保留来源。当前点 0、越界寄存器、任一坐标差绝对值大于 2²⁰ 的距离 |
| 两侧均可 | `up-modify-goal/sn` `xs-script-call` `up-get-fact`（`game-time`、`0`、`random-number`） | `up-get-fact` 的其他项 |
| 操作数 | 常量链、对象表常量、`c: g: s:`、脚本自命名战略数 | `my-` 文明常量、数字前缀注解、扩展战略数（近似） |
| XS | 现有子集的全部语句、表达式和内置函数，包括递归、默认参数、数组、随机数、席内日志 | 超过 2^53 的整数字面量、`xsChatData` 输出浮点数、深层嵌套（原生 250 层以上） |
| 随机数 | CPython Mersenne Twister 的 `randint(1, n)` 与 `randrange(n)`，状态逐字往返 | `shuffle`、`choice` 等服务内的抽取，与原生抽取共用同一状态 |
| 内置控制器 | `site` 选址搜索、`quotas` 劳力分配、`fight` 目标选择 | 发展计划、升级、生产、驻防、`assign_sites` 的逐人指派 |
| 其他控制器 | 无 | `sim.per.Controller`（PER 子集）、`CoastalPolicy`、军队控制器、PyTorch π/V/Q，以及外部策略 |

未完成：PER 文件装载与 XS 语法分析、其余世界条件、会话每步的 `deepcopy`。`detail=True` 与 `until=` 的探测扫描整次使用 Python。

## 统计

`ai.report()` 返回：

- `calls`：各入口实际进入动态库的次数，含缓冲区不足后的重试。
- `rules_native`、`xs_calls_native`、`units_native`：由 Rust 完整处理的规则、XS 调用和单位数。
- `python`：留在 Python 的次数，按原因分类。`command:NAME` 表示此处需要宿主解释该指令或操作数，`short-stretch` 表示连续原生规则太少、不值得调用，`scan:unadapted-service` 表示外部服务没有声明适配，`error-or-approximation` 表示规则出错或需要近似，`service-loop` 表示循环交由原有批处理，`controller:*` 表示不支持的控制器。

`use_native_ai(path, minimum=8)` 用静态估计的连续规则数选择调用点。短的纯计算回环也能触发调用。含世界服务的短循环会留给宿主，席位条件能短路的动作允许在运行时判断。`minimum=1` 尝试所有可由原生开始的规则。阈值只改变调度和计数。

一次 `calls.scan` 可能完成多条规则，也可能在首条规则就交还。`short-stretch` 在进入动态库前登记。`service-loop` 在交还循环时登记。比较边界成本时分别看实际进入数、完成数、Python 接手数和计时，不把这些计数相加。

## 调用约定

沿用 [ABI v1](abi.md) 的缓冲区规则：长度为元素数，空指针只能配长度 0，检查对齐、溢出和输入输出重叠，失败时不写输出。返回 `-1` 表示参数无效，`-2` 表示输出空间不足，可放大后重试。

唯一的跨调用状态是只读程序表。句柄由 `aoes_ai_compile` 登记，由 `aoes_ai_release` 释放。未知或已释放的句柄返回 `-1`，不会解引用。

| 函数 | 输入 | 输出 |
| --- | --- | --- |
| `aoes_ai_version` | 无 | `2` |
| `aoes_ai_compile` | `i64` 字流、UTF-8 字符串块 | 一个 `u64` 句柄 |
| `aoes_ai_release` | 句柄 | 无 |
| `aoes_ai_layout` | 句柄 | 每条规则能否原生起步，随后是自命名战略数的字符串号 |
| `aoes_ai_spans`（可选） | 句柄 | 逐规则的连续长度估计，随后为同一组自命名战略数的字符串号 |
| `aoes_ai_scan` | 句柄、扫描头、两组寄存器、计时器、停用表、PER 随机状态、XS 状态、XS 随机状态 | 9 个字的结果头和若干 `[标签, 长度, 数据]` 段 |
| `aoes_ai_sites` | 地形掩码、占用格、间距格、敌军、固定火力 | `[x, y, 是否待定]` |
| `aoes_ai_quotas` | 权重、人数、空位、已占 | 四项配额，随后是首次选中的顺序 |
| `aoes_ai_targets` | 每单位 6 列、每目标 7 列 | 目标下标，`-1` 无目标，`-2` 待定 |

AI 接口版本仍为 2，编译字流另有格式号。绑定探测到 `aoes_ai_spans` 且使用标准 `Services` 时发送格式 2，其余情况发送原格式 1。缺少此可选符号时沿用 `aoes_ai_layout` 的调度，不影响已有的版本、来源和摘要检查。

`spans` 中 0 表示首个条件由宿主处理，−1 表示原生可起步但预期会交还。正数是估计值，闭合回环可记为 `i32::MAX` 或更高。格式 2 在原扫描头末尾追加一个字，低 32 位按玩家编号 1 到 8 各用四位。每组最低位代表存在，次低位代表仍在局中，高两位保存本席观察的立场。焦点与目标寄存器在每次条件求值时读取。位表和输入输出缓冲区只在本次扫描中有效。

编译字流依次包含格式号、席位、字符串长度表、已解析名称对、常量对、XS 开关、全局变量、函数名、函数体、规则。规则树中非负字为子项个数，负字 `-1-i` 为字符串 `i`。扫描头为 `[毫秒, 秒, 上次随机数, 起点, 终点, 剩余预算, 快速模式, XS 调用数]`。结果头为 `[原因, 下一条规则, 剩余预算, 最后规则, 随机数, XS 调用数, 指令名, 访问规则数, XS 完成数]`。“指令名”在原因为 1 时是需要 Python 执行的指令，其余情况是最后执行的操作，没有则为 `-1`。版本 1 的库在后一种情况总是返回 `-1`，因此会被拒绝。段标签见 [ai.rs](src/ai.rs) 的 `run_core` 与 [ai.py](ai.py) 的 `_apply`。

## 验证

```sh
cargo test --offline --manifest-path sim/native/Cargo.toml
cargo build --offline --release --manifest-path sim/native/Cargo.toml
SIM_NATIVE_LIBRARY=/abs/libaoes_native.so python -m unittest sim.tests.test_native_ai
python -m sim.native.ai_check /abs/libaoes_native.so --seconds 120 --repeats 3 --output ai-check.json
```

测试只用公开的合成脚本和内置控制器。随机程序逐次比较寄存器及其插入顺序、计时器、两组随机状态、XS 变量与数组、计数、轨迹、预算和错误文字。整局测试逐拍比较观察、命令、回执、事件、世界、脚本状态和近似登记，核对两种后端写出的快照与重启文件逐字节相同，并交叉恢复和分叉续跑。没有设置库路径时，对照测试显示为跳过，不算通过。

`ai_check` 要求每个案例都有真实的原生工作：脚本案例须有原生扫描、规则和 XS 调用，内置控制器案例须有选址和劳力分配，`battle` 须有目标选择。缺少任何一项会列在 `uncovered` 中，退出码为 1。`--repeats 0` 不运行任何计时对局，也不预热。

`ai_check` 先逐步对照，再交替计时，分别给出控制器内和整局的 CPU 时间。对照通过不代表更快，比值低于 1 表示原生更慢。规则很少的脚本通常没有收益，此时整局耗时主要在会话复制和世界推进。
