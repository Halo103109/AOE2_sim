# PER 开局扫描与原生回退对照

[研究工具](../tools/per_scan_study.py) · [独立测试](../tests/test_per_scan_study.py) · [原生 AI 统计定义](../sim/native/ai.md) · [首轮观测](verification.md#2026-12-26)

D02、D05 第一阶段。先问一个可以复测的问题。若 `Machine.scan` 占了大部分时间，其中有多少时间花在复制状态、调用宿主和执行规则上？打开原生 AI 后，还有多少步留给 Python？同一输入只改变探针或 AI 后端。任何行为差异都使计时对照失效。

## 公开复测

在仓库根目录使用 Python 3.11 以上版本。默认只用标准库和公开输入，JSON 写到标准输出。每次启动单独进程。前两条应退出 0，第三条应退出 2。

```sh
python3 -E -S -B -m tools.per_scan_study --case script --seed 771 --seconds 60 --window 15 --repeats 2
python3 -E -S -B -m tools.per_scan_study --case services --seconds 4 --window 2
python3 -E -S -B -m tools.per_scan_study --case services-strict --seconds 4
```

可选 Rust 只启用 `use_native_ai`。在 Linux 上用当前检出的可信源码构建，其他平台替换动态库文件名。最后两条是零覆盖反例，均应退出 3。

```sh
cargo build --offline --release --manifest-path sim/native/Cargo.toml
LIB="$PWD/sim/native/target/release/libaoes_native.so"
python3 -E -S -B -m tools.per_scan_study --case script --seed 771 --seconds 60 --window 15 --repeats 4 --native "$LIB"
python3 -E -S -B -m tools.per_scan_study --case script-small --seed 771 --seconds 60 --window 15 --repeats 4 --native "$LIB"
python3 -E -S -B -m tools.per_scan_study --case services --seconds 4 --window 2 --native "$LIB"
python3 -E -S -B -m tools.per_scan_study --case services --seconds 4 --window 2 --minimum 1 --native "$LIB"
```

- `script` 和 `script-small` 复用 [ai_check](../sim/native/ai_check.py) 的常规局、合成 PER 和 XS，含寄存器、循环、随机数、世界查询和派工。两席同时决策，2 Hz，每 6 拍扫描一次，局内上限 900 秒。
- `services` 的两条规则分别查询公开目录缺少的编号和尝试训练村民。两席各自绑定，每 2 拍扫描一次。首条有可原生起步的真条件，接下来的世界查询需要 Python。`services-strict` 使用同样的程序，拒绝近似。
- 所有场景都通过 [Battle.advance](../sim/studio/battle.py) 无界面运行。默认种子 771，双席、开放陆图、黑暗时代。区间为半开拍号，含第 0 拍，末段允许不足一窗。只要世界结束就停止，`stop` 区分实验截断 `window`、游戏超时 `clock` 和自然结束 `natural`。

## 本机已登记脚本

仅供持有合法转换档和授权脚本的本机复核者使用。示例中的变量由本机设置，`PROFILES` 指向 `live-v1` 的父目录，`AI_KEY` 是登记代号。手写清单使用 `--ai-config`，页面导入的包使用 `--data-dir` 指向 Studio 数据根目录。两者同时指定时手写登记优先。

首轮脚本使用极限（`extreme`）。复查时请显式指定难度，省略该参数会使用 CLI 默认的极难（`hardest`）。

```sh
python3 -E -S -B -m tools.per_scan_study --profiles "$PROFILES" --ai-config "$REGISTRY" --ai "$AI_KEY" --civ franks --difficulty extreme --seed 771 --seconds 60 --window 15 --repeats 2
python3 -E -S -B -m tools.per_scan_study --profiles "$PROFILES" --data-dir "$STUDIO_DATA" --ai "$AI_KEY" --civ franks --difficulty extreme --seed 771 --seconds 60 --window 15 --repeats 2 --native "$LIB" --minimum 8
```

两席用同一登记，分别展开。沿用 `converted.load`、脚本目录核验、Studio 建局、清单中的近似与派工设置，常规局 2 Hz，每 2 拍决策一次。做原生对照时，两次运行应选同一份登记。先核对规则、开局、目录、对局与每席脚本指纹、决策周期和难度。缺输入或登记失败会停止。工具不会自动读取本地配置来替换公开场景。

登记模式只输出输入指纹、固定类别、时段计数和耗时。世界和解释器摘要、逐拍摘要、具体规则、指令、近似原因原文、单位、命令参数、回执内容、文件名、登记代号和异常原文不出现在该模式的报告中。命令行本身含有本地信息，请勿分享命令历史。工具不保存对局，不启动服务或训练，`training_eligible` 恒为假。

### 只改变原生扫描门槛

以上面使用 `--data-dir` 的原生组为基准，固定同一份登记和动态库，只把 `--minimum` 从默认值 8 改为 1。

```sh
python3 -E -S -B -m tools.per_scan_study --profiles "$PROFILES" --data-dir "$STUDIO_DATA" --ai "$AI_KEY" --civ franks --difficulty extreme --seed 771 --seconds 60 --window 15 --repeats 2 --native "$LIB" --minimum 1
```

1. 先核对两组输入指纹和库摘要一致，均为 `status=matched`、`checked_ticks=120`。逐窗核对 `execution.calls.scan` 和 `execution.rules_native`，两者都大于 0 才能确认该窗有原生规则覆盖。VM 合计步数包含重复访问和跳过，`steps_outside_rust` 也不能当作未执行的规则条数。
2. 两组都先看同窗的纯 Python 无探针对照（`timing.python.plain_ns`）。第一轮在原生组之前，第二轮在其后。若前后波动与门槛组间的 `timing.native.plain_ns` 差值相当，先增加两组重复次数再判断。
3. 用 `time.get_clock_info("process_time").resolution` 查看进程 CPU 时钟的标称分辨率（秒）。`plain_cpu_ns` 以纳秒记录，若样本频繁为零或呈明显阶梯，避免据此判断微小差异。回退次数只说明频度，交还后的 Python 独占耗时看 `timing.native.exclusive_ns.python_resume`，不能按次数估算。

## 先核验，再计时

1. 固定一份已绑定的初态，每局从其深拷贝开始，重建 Battle 和可选原生 AI 上下文。世界从第 0 拍推进前开启事件跟踪，以开局事件计数为基点，逐窗核对新增事件的类型和条数。初始布置在跟踪开始之前。
2. 第 0 轮不计入样本。纯 Python 为基准，各后端各跑一次无计时探针和带计时探针的逐拍核验。两者都用 [诊断工具的只读回调](../sim/studio/diagnose.py) 保留命令及回执。对比初始与逐拍世界校验和、额外的 `commanded`、[席位机器摘要](../sim/per/host_restart.py)、扫描步数与触发序列、XS、批处理、近似登记、命令、含 `Row.serial` 的回执及事件。直接序列化回执元组会遗漏执行序号。
3. 随后每个后端做 `--repeats` 组配对计时。奇数轮先 Python、先无探针，偶数轮两种顺序都反转。每窗直接调用一次 `Battle.advance(n)`。计时轮都移除逐拍回调，无探针组也没有内部计时包装。各窗末仍核对世界、命令执行记录、机器、事件序列、决策与下单及拒单统计、近似次数。同一后端的原生计数和回退原因还要与该后端的核验轮一致。拒绝累计计数倒退，并要求探针观察到的 Python 接手次数等于绑定报告的 PER 交还次数。
4. 每局从冷的原生程序表开始。装载脚本和动态库、复制整局、装拆探针、读统计、计算摘要、输出都在区间外。首次规则解码和原生程序编译发生在首扫内。段末的世界校验会刷新视野，刷新时间在区间外，比较时应保持分段相同。保留事件跟踪和 Battle 自带统计的成本。
5. `status=matched` 退出 0。`different` 退出 1，`first_difference` 给出首个不符的输入拍和类别，只有窗末才能核实的差异标窗末边界。`failed` 或无效参数退出 2。退出 1、2 都不发布计时窗。请求原生但整局没有原生规则访问时为 `uncovered`，退出 3，仍可查看回退路径。`native=not_loaded` 表示未启用，显式库加载失败标为 `load_failed`。

## 怎样读一窗

`windows[].seats` 与 `execution` 是一局内该窗的计数。前者按席位，后者为原生上下文跨席位的增量。后端没启用时，没有回退原因可计。各段以实际拍数和扫描次数为准，零次扫描的时段也保留。

- `steps` 是 VM 扣掉的规则预算，含重复访问、停用规则和快速跳过的步数。`batched` 是其中的批处理步数。`fired` 只数触发。宿主拦截 `blocked`、提交到世界的 `commands`、`receipts` 与拒单 `rejected` 分列。
- `calls.scan` 计真实入库，包括重试。`rules_native` 用绑定报告的 Rust 访问数，含未触发和已停用的访问。`steps_outside_rust = sum(steps) - rules_native`。要有原生扫描且访问数为正才能标记该窗 `executed`。编译、布局、选址、劳力配额、目标查询不能证明原生扫描完成了任何规则。
- `fallback` 按绑定的交还原因计次。指令名折叠为 `command`，另列 `short-stretch`、`service-loop`、整扫拒绝等，非 PER 查询归入 `non_per`。一次交还可能覆盖多个预算步。`error-or-approximation` 只说明原生拒绝继续。实际近似取已提交扫描的 `approximation_counts`，含试算时真实发生的调用，不外推跳过的循环。`unavailable_or_unknown` 只汇总缺项、不可用资源和未知私有事实三个前缀。

每个后端的 `timing` 有三种不同口径，单位纳秒。

| 字段 | 用法 |
|---|---|
| `plain_ns`、`probed_ns`、`probe_delta_ns` | 每对整段墙钟和带探针减无探针的有符号差。比较后端只看同轮无探针样本。负差可能来自调度、缓存或 GC，不能当作提速。另列进程 CPU 时间 `plain_cpu_ns`、`probed_cpu_ns`，独立阅读 |
| `samples`、`exclusive_ns` | 所有带探针计时轮的调用次数和独占墙钟合计。每次进入和退出切换归属，含探针自身扰动。缺项按 0 读。独占时长之和严格等于 `sum(probed_ns)` |
| `inclusive_ns` | 同批带探针样本的嵌套总时间。控制器包含扫描，扫描可包含原生运行、宿主服务和近似登记。只能单独求占比，不能互加或再加到独占项 |

独占时间按以下边界解释。

| 区间 | 内容 |
|---|---|
| `driver`、`observe`、`issue`、`acknowledge`、`step` | Battle 其余工作、取观察、世界收单、控制器结算、世界推进 |
| `controller`、`frame`、`scan` | 控制器中扫描外的工作、扫描帧初始化含状态复制、扫描中剩余的 Python 工作。最后一项仍含谓词准备、控制流、寄存器和 Python XS 等，无法单独估算每条规则 |
| `service_begin`、`service_finish`、`service_fact`、`service_action`、`service_unique` | 宿主准备和收尾、按实际调用位置区分的 `Services.invoke`、文明常量解析。收尾可包含辅助派工。操作计数可能来自批处理，不能替代真实服务调用数 |
| `fact_approximation`、`approximation` | 宿主条件调用内及其他位置的 `Frame.approximate` 登记成本。查询本身的其余工作留在相应调用区间 |
| `native_prepare`、`native_close`、`native_run`、`native_scan_call` | 会话准备含首次编译、寄存器收尾、原生运行封装中除扫描调用外的工作、扫描调用含绑定和跨语言开销。无法从这里分离纯 Rust 指令时间或失败规则的回滚耗时 |
| `python_resume` | 原生返回一个仍需处理的规则后到下次运行或关闭之间的 Python 扫描工作。整扫拒绝时从会话返回到服务收尾前。嵌套服务和近似登记另计。它测到交还后的工作量，无法据此推算消除回退能节省多少时间 |

探针临时包装类方法，随上下文退出还原，只供独立单线程进程使用。改写服务实例方法会使 `adapted` 失效，开启 `detail` 也会强制 Python 扫描。这两种方式都会改变要测的原生路径。工具依赖当前版本的内部回调和原生会话边界，升级后需重跑覆盖与差异反例。

## 公开实测与可推翻的结论

首测提交 `3082775b399f7ecec2d375a1f8eebc4c8fccbad2`，基于 `d0f79edb1260892ba3c6e02f9aebb8b6e8eefcdc`。Linux x86-64，Python 3.12.3，Rust 1.85.0，release，AI ABI 2。在临时目录用同一份未修改的 crate 离线构建，使用 rust-lld，库 SHA-256 为 `8fee004688f05f6d82082a5e15eef768cb9e34e1ad68377ff4627721e273ea40`。编译器、链接器和构建环境可能导致不同的库摘要。

### 合成寄存器与 XS 负载

上面的 `script` 命令分别跑过纯 Python 和指定库两种模式。两者逐拍摘要均为 `374e1dd7c5f5aff6b423eabfc666446f50bc9c738081b173bed36c2e33ca1c95`，第 120 拍世界摘要为 `a3b0ce092a87ae304627f0f31b88cea0c8b4098d028eca98f0f63d071615e7bc`。在同一版本和输入下，任一摘要变化都需要重新定位差异。以下数据来自首测指定库的四对计时，内含独立 Python 对照。

每窗 15 游戏秒、30 拍，每局两席合计 10 次扫描、4,650 步、1,104 次触发、10 次 XS 调用。每窗每个后端各有 4 次无探针和 4 次带探针计时。表中耗时为整窗墙钟毫秒中位数，差值先逐对相减再取中位数。工作量列均为单局两席合计。

| 拍区间 | Python 无探针 | Python 探针差 | 原生组无探针 | 原生组探针差 | 命令 / 回执 / 事件 | 原生扫描调用 / 规则步 | 交还指令 / 短段 |
|---|---:|---:|---:|---:|---:|---:|---:|
| [0, 30) | 393.8 | −61.5 | 263.7 | −17.4 | 8 / 8 / 16 | 40 / 4,632 | 6 / 12 |
| [30, 60) | 472.6 | −18.3 | 317.1 | −9.1 | 4 / 4 / 12 | 40 / 4,624 | 8 / 18 |
| [60, 90) | 616.0 | −53.8 | 257.1 | −28.1 | 2 / 2 / 12 | 40 / 4,636 | 4 / 10 |
| [90, 120) | 438.6 | +44.5 | 297.5 | +47.8 | 2 / 2 / 8 | 40 / 4,626 | 8 / 16 |

**扫描占比高，仍有明显的复制与服务成本。** 按四轮带探针的全部窗口合计，每个后端有 160 次扫描、120 次条件服务、32 次动作服务和 480 次世界推进。以各自带探针墙钟总和为分母，Python 扫描含子调用占 82.59%，拆开为扫描其余工作 51.05%、帧初始化 17.72%、宿主服务 13.82%。世界推进另占 6.39%。这一样本支持优先复测扫描内部的 Python 工作。若换用本机脚本后帧初始化或服务独占时间超过扫描其余工作，就应改变优化优先级。

**调用次数无法推断规则覆盖。** 原生组每局 160 次扫描入库、18,518 个原生规则访问步、40 次原生 XS 调用。两席 VM 合计 18,600 个预算步，与原生访问数相差 82 步。绑定另记 26 次指令交还与 56 次短段，脚本近似为 0。另有 40 次配额、6 次选址调用。四轮带探针的原生组里，交还后 Python 区间共 328 次，独占 15.37 毫秒，占 0.35%。原生扫描调用占 5.55%，原生运行封装的其余工作占 10.33%，宿主服务占 18.93%。因此仅计跨语言入口会遗漏大量封装和服务成本。

**速度证据只适用于这组输入。** 每轮先合计四窗，无探针 Python 墙钟为 1,464、2,369、2,199、2,014 毫秒，原生组为 920、850、1,163、1,752 毫秒。进程 CPU 时间的中位数分别为 610 和 376 毫秒。四对无探针中原生组用时均较短，包含了配额和选址的变化。共享机器同时有其他任务，Python 每轮探针墙钟差从 −449 到 +681 毫秒，不能给出稳定的探针成本或通用提速倍率。复测若无探针对照方向反转，应如实报告。

**独立复跑。** 增加计数倒退和交还次数交叉检查后，在 `17be0623aa0e794ecefab063a685f205bdc3b295` 重跑上述七条实验命令。排除版本与耗时，全部报告字段和探针样本数与首测相同。大脚本 Python 扫描占 81.98%，扫描其余工作占 50.98%。四对无探针墙钟中位数变为 Python 735 毫秒、原生组 488 毫秒。复跑时墙钟明显缩短，扫描占比相近。应分别判断工作量和耗时的复现情况。

### 反例

- 从 `script` 的 407 条规则换成 `script-small` 的 19 条，初始和第 120 拍的世界摘要都保持相同，逐拍摘要变成 `2618e761b5e0516261d575603b8d0e7b9c91a549ecfa3c32daf8226dcf606907`。只验最终世界会漏掉脚本状态变化。原生组同样每局入库 160 次，原生规则访问降为 2,998 步。Python 带探针扫描仍占 73.38%，帧初始化占 27.03%，宿主服务占 19.37%，扫描其余工作降至 26.97%。第三对无探针墙钟原生组 1,079 毫秒，Python 905 毫秒，方向与大脚本相反。可见扫描总占比和调用次数都不足以预测每次运行的收益。
- 同一个 `services` 程序运行 4 秒，两席共 8 扫、16 步、8 次缺项近似和 2 份回执。纯 Python、门槛 8 和门槛 1 的逐拍摘要相同，均为 `d79cb86fb71003a539b62ce0a0dc5bf57cb05899efe65c45f423eb5a6fb21524`。
- 门槛 8 时编译和布局各 2 次，扫描入库 0 次，短段与指令交还各 8 次。门槛 1 时入库 8 次，指令交还 16 次。两者原生规则步均为 0，均返回 `uncovered`。这直接否定“发生过扫描调用就完成了原生规则”的推断。
- `services-strict` 在第 0 拍第 1 席拒绝近似，返回 `failed`。独立测试另只改回执的执行序号，工具报告首差为第 0 拍的 `receipts`。另一次仅在计时对照改变命令记录，窗末复核同样拒绝出具计时。
- 测试里的登记使用临时公开替身。没有读取或运行真实转换档与私有脚本，不能据此重现既有 98.3% 的观测。这里不评价中后期、内存、六模块联合性能、游戏真实性或训练资格。

```sh
python3 -E -S -B -m unittest tests.test_per_scan_study
SIM_NATIVE_AI_LIBRARY="$LIB" python3 -E -S -B -m unittest tests.test_per_scan_study
```
