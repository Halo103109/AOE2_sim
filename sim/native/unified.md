# 统一启用与核对六组原生模块

[入口](unified.py) · [对照工具](unified_check.py) · [测试](../tests/test_native_unified.py) · [基础 ABI](abi.md)

一个动态库包含六组模块，每组有自己的开关、版本号和回退规则。默认全部使用 Python，Python 也是唯一的对照标准。

| 名称 | 单独的开关 | 内容 |
|---|---|---|
| `core` | [`use_native`](binding.md) | 视野、寻路、直线检查、同拍移动 |
| `command` | [`use_commands`](command.md) | 命令校验、排序、资源预约和回执 |
| `combat` | [`use_combat`](combat.md) | 伤害、弹体和范围伤害结算 |
| `research` | [`use_research`](research.md) | 文明与科技数值、研究准入、单位升级 |
| `economy` | [`use_economy`](economy.md) | 账目、采集、施工、维修和贸易计算 |
| `ai` | [`use_native_ai`](ai.md) | PER+XS 寄存器规则、内置控制器的三个查询 |

```python
from sim.native.unified import provenance, use_modules

with use_modules("/abs/libaoes_native.so", ("command", "combat")) as kit:
    world.step(intents)
    print(kit.report())
print(provenance("/abs/libaoes_native.so"))
```

不写模块名时启用全部六组。这个入口只是嵌套各自的开关，不改变任何模块的行为。

`report()` 对每组给出：

- `backend`：实际执行者。只有真正进入过动态库才是 `rust`，仅仅启用仍为 `python`。
- `calls`：进入各原生函数的次数。
- `completed`：完成的原生工作，单位由各模块定义。
- `fallback`：留给 Python 的工作，按原因分类。

`provenance()` 给出库的 SHA-256、大小、`rustc` 版本、源码标识、各组版本号、平台，以及当前检出的 commit 和 tree。`library.problems` 为空，表示库报告的源码标识与当前检出的 Rust 源码一致，标识的算法见 [`aoes_build`](abi.md#aoes_build)。库内没有记录 commit，所以只有此项为空且 `dirty` 为 `false` 时，才能把库与 commit 对应起来。

## 模块之间的重叠

`command` 与 `research` 都实现了研究准入。两者同时启用时，由命令内核在本批账本中裁决研究命令，`research.admit` 只处理命令模块交回 Python 的那些。两份实现按相同顺序给出相同理由，核对工具逐拍比较。科技完成、数值叠加和单位升级始终由 `research` 处理。

## 核对

```sh
python -m sim.native.unified_check /abs/libaoes_native.so --output unified.json
SIM_NATIVE_LIBRARY=/abs/libaoes_native.so python -m unittest sim.tests.test_native_unified
```

每个场景先用 Python 运行，再分别启用单个模块和全部模块。每拍比较单位、弹体、事件、回执、各席观察、账目、随机状态、观察器数据和世界校验和。半程各复制一次，交换引擎后继续。

| 场景 | 内容 |
|---|---|
| `deadline` | 两座建筑在同一拍被摧毁，另一席的研究和训练恰好在这一拍到期。死亡建筑的已付任务计入损失，不产生科技和单位。存活建筑的已付弓兵改为升级后的兵种，保留原价和剩余时间。含高低地、偏弹和范围伤害 |
| `mixed` | PER+XS 脚本对内置控制器，双方开局带兵，由 Studio 的 `Battle` 驱动。另比较页面画面和完整恢复点 |
| `herd` | 牲畜离开共享视野。旧位置可见且已空，新位置不可见 |
| `harvest`、`building`、`trade` | 采集与耗尽、施工与维修、买卖与贡品 |

以下任何一项都会使检查失败，退出码为 1：

- 任何一拍有差异。
- 场景应触发的原生函数没有被调用，或模块没有完成任何工作。
- 运行全部场景后，仍有原生函数从未被调用。
- 场景没有出现它要检验的现象。
- 库不是由当前检出的 Rust 源码构建的。

场景都很短，只证明这些情形下结果一致，不证明整局一致，也不说明速度。`--scene`、`--engine` 可缩小范围，此时不检查“从未调用”。`--jobs` 是同时运行的进程数，默认 2。

## 模拟器运行入口与同场测速

[运行接线](runtime.py) · [同场测速](bench.py) · [接线测试](../tests/test_native_runtime.py)

默认仍全部使用 Python。仅接受由本机当前源码编译、通过 `aoes_build` 源码标识核验的受信任本地绝对路径；缺库、目录、相对/网络路径、ABI 或模块版本不符、源码过期或启动后文件变更均直接拒绝，不静默回退到 Python。所有支持原生参数的 CLI 均禁用参数缩写（`allow_abbrev=False`），`sim.armies` 按解析后的非路径字段重建公开 `argv`，公共输出、保存文件、日志、回放与 API 均不写入本机库路径。

- **无界面命令行**：`sim`（`match` / `arena` / `scenario`）、`sim.armies`、`sim.session`（`new` / `step` / `show` / `replay` / `verify`）及 `sim.studio.diagnose` 接受 `--native-library <绝对路径>` 与可选 `--native-modules <all|逗号分隔模块>`（缺省为 `all`）。
- **多进程批处理**：`sim.batch` 保留原有 `--native-library`（`core` 路径与旧诊断）；增加 `--native-modules` 后按所选模块在每个 `spawn` 工作进程装载一次，逐局隔离全部六个上下文变量，输出 `summary.native_modules`（按 worker、按局、汇总的调用/完成/回退与库源码状态），`--verify` 在干净 `Context` 中运行纯 Python 基线对照。
- **Studio 启动**：`python -m sim.studio` 接受 `--native-library`、`--native-modules`（默认启动预设，未指定时默认 `python`）、可重复的 `--native-preset`（管理员白名单，如 `core`、`core+combat`、`all`、`fast=core,combat`）及 `--no-native`；也支持本机 `.env` 中的 `AOE2_STUDIO_NATIVE_LIBRARY` / `AOE2_STUDIO_NATIVE_MODULES` / `AOE2_STUDIO_NATIVE_PRESETS`。界面只允许选择启动时配置好的组合，禁止通过网页、API、场景或回放传入路径或下载执行库；无库或校验异常时不展示 Rust 选项并明示原因。全图裁判视角与离线回放展示实际启用与调用过的模块、调用/完成/回退计数、Python 回退或未使用原因及库源码匹配状态；战争迷雾坐席视角仅展示与隐蔽对手行为无关的静态后端配置和已验证库身份，不暴露全局调用、回退或命令类别统计。

```sh
# 纯 Python 基线（无界面 / Studio / Studio 尽快模拟）
python -B -m sim.native.bench --scenes per_xs,skirmish,battle,economy_tech --modes headless,studio,studio-fast --repeats 1

# 具备本机编译库时的 Python vs Rust 单组与组合同场对照测速
# 全六模块覆盖场景（per_xs, skirmish）可加 --require-executed（预期退出码 0）；
# 专项场景 battle 不适用 ai（audit(w) 会调用 economy.balanced）、economy_tech 不适用 combat，全四场景混跑时勿加 --require-executed（若强加则预期退出码 3）。
python -B -m sim.native.bench --native-library /abs/libaoes_native.so \
  --configs python,core,command,combat,research,economy,ai,core+combat,all \
  --scenes per_xs,skirmish --modes headless,studio,studio-fast \
  --repeats 3 --require-executed --output data/native-bench-full6.json
```

`sim.native.bench` 在同一引擎、种子、AI、时限与步数下对每个场景/模式先建立独立纯 Python 参考（不受 `--configs core,python` 顺序影响），分别执行一致性校验与干净计时（墙钟、CPU、进程 RSS 峰值与独立 Python 堆峰值、单拍耗时与整局吞吐），并将 Studio 的画面帧数与模拟拍速分开报告。完整逐拍校验要求非空且连续的 `1..ticks` 轨迹并与终局世界校验和一致，且对已知 `requested_ticks` 的入口核验合法终局（区分自然早胜/平、恰到时限、超时短跑/越界与无终局截断）；关闭逐拍验证（`--no-verify-ticks`）时仍跨后端比较最终 `world` / `events` / `orders` / `receipts` 校验和、终止时刻与结果；缺少 Python 参考、轨迹截断/断档、非法提前超时/越界或未实际执行比较时绝不标 `exact_match` / `parity_ok`，报告明确区分 `per_tick_match`、`final_state_match`、`unverified` 与 `mismatch`，并如实标明独立验证轮与各计时轮各自核验的字段（计时轮不挂接 `World.issue` 以避免干扰计时，故核验 `ticks`/`outcome`/`world`/`events` 而非 `orders`/`receipts`）。当短测进程 CPU 时间中位数为 `0s`（低于系统时钟分辨率）时，派生的 CPU 吞吐与 `cpu_speedup` 返回 `null` 并注明分辨率不足（零分子与零分母均不外推）。不作未经测量的速度承诺；`economy` 等细粒度模块在短场景下可能慢于 Python。
