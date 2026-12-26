# SIM-05 · CPU 批量运行与逐局校验

[入口](batch.py) · [测试](tests/test_batch.py) · [多模式测试](tests/test_batch_modes.py) · [原生批量测试](tests/test_batch_native.py) · [原生绑定](native/binding.md) · [模拟器](README.md)

同一组任务可在一个进程内串行运行，也可由多个独立进程分局执行。每局重新初始化地图、席位、控制器、单位与随机流。支持竞技场（`arena`）、普通对局（`match`）、局部场景（`scenario`）、多人自选编成（`armies`，含编队行军）与三种海岸对抗（`coastal`：`lure` / `blockade` / `landing`）。所有后端共用同一模拟内核与各模式原生控制器。校验只回答批量执行是否改变了结果。

## 快速复现

从 `sim/` 的上级目录运行 Python 3.11，无需额外依赖。结果路径选用新文件名，避免覆盖旧实验。

```powershell
py -3.11 -m unittest discover -s sim/tests -p test_batch.py -v
py -3.11 -m sim.batch --workers 2 --verify --repeats 8 --output build/bench/run-1.json
```

默认 `--workers 1`。多个进程时使用 [ProcessPoolExecutor](https://docs.python.org/3.11/library/concurrent.futures.html#processpoolexecutor) 与 `spawn`，每个工作进程重建一次不可变规则。只向子进程分发声明式输入。直接在 Python 中调用时使用可导入的脚本和标准入口保护。

```python
from sim.batch import run_batch, compare

if __name__ == "__main__":
    jobs = [
        {"id": "field", "mode": "arena", "seed": 71,
         "config": {"left": "knight:3", "right": {"roster": "pikeman:5", "tactic": "focus"}}},
        {"id": "coast", "mode": "match", "seed": 72, "reverse": True,
         "config": {"teams": [1, 1, 2], "strategies": ["rush", "balanced", "boom"],
                    "terrain": "coast", "limit_s": 90, "hz": 2, "interval": 3}},
    ]
    serial = run_batch(jobs)
    parallel = run_batch(jobs, workers=2)
    print(compare(serial, parallel)["all_match"])
```

也可以把任务表保存为 JSON，运行 `py -3.11 -m sim.batch my-jobs.json --workers 2 --verify`。

```json
{
  "schema": "sim.batch.v1",
  "profiles": {"base": "sim/reference.json"},
  "jobs": [
    {"id":"sea", "mode":"arena", "profile":"base", "seed":77,
     "config":{"left":"galley:2", "right":"fire_ship:2", "terrain":"water", "limit_s":30}},
    {"id":"test", "mode":"scenario",
     "config":{"schema":"sim.scenario.v1", "map":{"width":24,"height":16},
               "slots":[{"id":3},{"id":8}], "limit_s":8,
               "units":[{"label":"rider","owner":3,"kind":"knight","pos":[4,8]},
                        {"label":"target","owner":8,"kind":"villager","pos":[7,8]}],
               "orders":[{"owner":3,"actor":"rider","verb":"attack","target":"target"}]}}
  ]
}
```

- 每行 `id` 须为唯一非空字符串，也是两轮结果的配对键。缺少 ID、重复 ID、空表或非法并行度会拒绝整个批次。输出顺序遵循原表。行级 `seed` 优先，缺省时：`scenario` 取 `config.seed` 或 `0`，`coastal` 沿用 `config.seed` 或 `CoastalConfig` 默认值（`41`），其余模式为 `0`。换边须另给 ID：`arena`、`match`、`armies` 通过行级 `reverse` 控制；`coastal` 若提供行级 `reverse` 则覆盖，否则保留 `config.reverse`（默认 `false`）；`scenario` 须显式镜像几何。
- `config` 必须是内联 JSON 对象（不接受文件路径），分别对应 [Arena](arena.py)、[Match](match.py)、[sim.scenario.v1](scenario.py)、[sim.armies.v1](armies.py)（含席位 `formation` 编队与 `rotation` 轮换）或 [CoastalConfig](coastal.py)（`kind` 取 `lure` / `blockade` / `landing`，控制周期取 `interval_s`）。`armies` 与 `coastal` 直接复用各自 `setup` 与默认 `Limits()` 预检，不另做控制器或物理。`book` 仅允许在 `match` 模式作为内联对象传入，默认使用 [openings.json](openings.json)。结果采用统一的 [run.report](run.py) 字段，不含各模式额外的进度表。
- `--rules` 指定默认规则。命名的 `profiles` 可用内嵌 `sim.rules.v1` 或相对任务表的 JSON 路径。Python 的 `rules` 和 `profiles` 也接受 `Rules` 实例。缺少兵种、开局不兼容、未知模式/参数、非法 `interval` 对齐、超预算或未知规则会按单行 `unsupported` 隔离报告，绝不自动套回参考档或取消同批其他任务。

`armies` 与 `coastal` 行示例（`config` 为内联对象）：

```json
{
  "schema": "sim.batch.v1",
  "jobs": [
    {"id": "armies-2v1-rev", "mode": "armies", "seed": 7, "reverse": true,
     "config": {"schema": "sim.armies.v1", "limit_s": 24, "interval": 1,
                "seats": [{"id": 2, "team": 1, "roster": "pikeman:4"},
                          {"id": 5, "team": 1, "formation": "line", "roster": "archer:4"},
                          {"id": 9, "team": 2, "tactic": "focus", "roster": "knight:4"}]}},
    {"id": "coastal-landing", "mode": "coastal", "seed": 67, "reverse": false,
     "config": {"kind": "landing", "limit_s": 30, "interval_s": 1.0}}
  ]
}
```

## 可选本地原生内核

批量执行支持显式启用 C ABI v1 本地动态库，用于单进程或多进程（`spawn`）的常规局、竞技场与局部场景批次：

- **调用方式**：Python 传入 `run_batch(..., native_library=abs_path)`，命令行传入 `--native-library <abs-path>`。缺省时行为与输出格式完全不变（不加载动态库，不在 `summary` 添加原生字段）。
- **信任边界**：只接受宿主显式传入的受信任本地绝对路径（`str` 或 `os.PathLike[str]`），校验规则与 [sim.native](native/binding.md) 一致；绝不读取环境变量，绝不从任务表 JSON、单局 `jobs[*]`、场景或回放文件读取库路径。输出 JSON 也不记录本机库路径。
- **装载与隔离**：
  - `workers=1`：在当前进程仅装载一次，运行结束后（含异常退出）恢复原有外部 `sim.native` 上下文；每局在独立 `copy_context()` 中执行，防止单局异常或上下文变动泄漏到后续任务。
  - `workers>1`：先在主进程预检路径与 C ABI v1 装载（验证后立即退出上下文，不污染主进程），再仅把路径字符串传入各 `spawn` 子进程，绝不 `pickle` 动态库句柄；每个工作进程仅在初始化阶段装载一次并服务其后续全部任务。
- **失败与统计**：无效路径、缺库、ABI 版本不匹配、缺符号或装载失败一律显式报错，不在主进程或子进程静默退回纯 Python，也不会在子进程池内循环重启 worker。启用原生库时，`summary["native_calls"]` 汇总批次内各原生接口（`visible`、`straight`、`route`、`advance`）的实际调用次数；该字段不影响 `rows`、`trajectory`、`state` 与 `compare()` 结果。
- **按 worker 取证**：`summary["native"]` 分别列出各 worker 与各局的调用、完成、重试、失败和回退次数，以及每个 worker 实际装载的库信息。每个 worker 都完成过四个内核、库来源一致且已核对时，`status` 才是 `pass`，否则为 `incomplete` 并在 `problems` 列出缺口。合计数不能替代单个 worker 的覆盖。命令行同时使用 `--verify` 与 `--native-library` 时，逐局一致但状态为 `incomplete` 会返回退出码 3。各字段含义见[覆盖证据](native/binding.md#覆盖证据)。
- **六模块按需组合**：命令行增加 `--native-modules <all|core,command,combat,research,economy,ai>`（或 Python 传入 `run_batch(..., native_library=abs_path, native_modules=...)`）时，主进程先核验路径、所选模块版本及源码标识，再仅传递路径、模块名与摘要给各 `spawn` worker；每局显式隔离全部六个上下文变量，防止跨局或跨后端混用，并在 `summary["native_modules"]` 按 worker、按局与全局汇总实际调用、完成、回退及未使用原因。缺省 `--native-modules` 时保留原有 `core` 路径与字段兼容。
- **对照校验**：`--verify` 会将当前配置（含 `--workers` 与可选 `--native-library`）与独立的单进程纯 Python 基线（在干净 `Context` 中运行，`sim.native.current()` 恒为 `None`）逐局比对。若同时指定 `--output`，目标文件已存在时直接拒绝覆盖并返回退出码 2。

### 不支持的模式与限制

- `sim.batch` 仅支持 `arena`、`match`、`scenario`、`armies`、`coastal` 五种内联 JSON 批处理模式，不支持未知模式或以文件路径作为 `config` / `book` 的隐式输入，也不覆盖 `sim.session` 交互/回放会话、`sim.per` 独立入口、`sim.viewer` 观战界面或 `sim.matrix` 矩阵自动展开。
- 不支持在任务表、单局 JSON、场景/回放数据或环境变量中声明原生库路径；不支持相对路径、裸库名、网络路径（`//...`、`\\...`）、`bytes`、空串、含 NUL 路径、自动搜索库路径或装载失败静默回退。
- 不支持 `pickle` 或跨进程传递 `NativeAPI` / `ctypes.CDLL` 对象；未显式传入 `native_library` 时，`workers>1`（`spawn`）不会继承父进程外部的 `with use_native(...)` 上下文。
- 主模拟循环已接入 `sim.native`（`World._visibility` 经 `sim.native.engine.visibility` 调用 `visible`，`Grid.straight`（曼哈顿格距 `> 3`）与 `Grid.route` 调用 `straight` / `route`，`combat.move` 经 `sim.native.engine.steering` 调用 `advance`；短距离直线检查留在 Python）；启用原生库时 `summary["native_calls"]` 反映批次内各接口的实际触发次数。

## 如何判读

`--verify` 分别执行指定后端与单进程纯 Python 基线并逐局比对。省略 `--output` 会打印全部结果，指定输出时终端只列摘要。逐局数据在 `rows`，逐局比对在 `comparison.rows`。

| 检查 | 含义 |
|---|---|
| `same.job / rules / outcome` | 配对输入和规则指纹相同，胜方、超时或平手相同 |
| `same.trajectory` | 逐控制周期对全部事件和每个现存单位的位置、生命、载具、携带量做有序摘要，比较采样次数、事件总数和滚动 SHA-256。包含初态及终态。纯场景每秒采样一次。两个采样点之间仍保留事件的顺序与发生拍数，不逐拍保存所有连续位置 |
| `same.state / report` | 比较终局 `World.checksum()` 和全局报告。终局检查包括随机流、排队、弹丸和玩家记忆 |
| `tick_error / hp_error / stock_error` | 分别为结束拍数绝对差、按玩家与兵种合计后最大的剩余生命绝对差、按玩家与资源计算的最大库存绝对差。总体取可配对局的最大值，没有可配对局时留空 |

通过条件是整表逐项完全一致。`unsupported` 与 `error` 分开记录输入不兼容和执行错误。失败或缺失的局标为 `uncompared`，不计作胜负也不能通过校验。任一失败或比对不通过时，命令先输出结果再返回退出码 1。命令行或整表结构错误返回 2。单局异常隔离不涵盖操作系统强杀或进程池崩溃。需要看事件细节时，用原配置和种子单独开启追踪。

## 本机性能记录

2026-12-20，Windows 10，Python 3.11.5，内置参考档。每个种子有 8 局，野战、窄口、海战各跑两个朝向，另有一局岸堡场景和一局两人对一人的开局。竞技场限 90 游戏秒、4 Hz，阵形扰动 0.12 格。岸堡场景限 60 秒。普通对局限 90 秒、2 Hz，陆地与沿岸交替。8 个种子为 71 至 78。重复运行同一批只用于计时。每轮时间包括装载规则、进程启动和回收、轨迹摘要、结局检查，不包括比对与最终写盘。

| 64 局重复 | 单进程秒 | 双进程秒 | 单进程局/秒 | 双进程局/秒 | 双进程每秒推进拍数 |
|---|---:|---:|---:|---:|---:|
| 1 | 2.677 | 1.720 | 23.909 | 37.215 | 6227 |
| 2 | 2.641 | 1.721 | 24.234 | 37.196 | 6223 |
| 3 | 2.724 | 1.696 | 23.497 | 37.729 | 6312 |

每轮共 10,708 拍、19,838 条事件和 2,633 次轨迹采样。48 局决出胜方，16 局到时停止。三轮的单进程与双进程均为 64/64 一致，结束拍数、剩余生命和资源库存最大误差均为 0。双进程中位吞吐约为单进程的 1.56 倍。单独的 8 局启动试跑中，单进程耗时 0.355 秒，双进程耗时 0.486 秒。小批次优先直接运行。

本机单进程峰值为 25.67 至 25.92 MiB，双进程测试的主进程为 25.99 至 26.26 MiB，每个工作进程为 25.04 至 25.58 MiB。Windows 用 [PeakWorkingSetSize](https://learn.microsoft.com/en-us/windows/win32/api/psapi/ns-psapi-process_memory_counters) 取进程自启动以来的峰值。串行执行器与主进程是同一进程。并行执行器在每局完成时上报峰值，不同进程各自的最高值不能当作同一时刻的总占用。主进程保留所有结局，工作进程按控制周期清理已摘要的事件。以上结果只适用于该短局混合负载，不能据此预计长局、大军团或模型训练的吞吐。

本轮 `Rules.fingerprint` 为 `f78108ffa1e8861df764187050b287775558f6647a0fa1d6cd5e5069215e2fd4`。三次 64 局结果的 `sim.rules.digest(report["rows"])` 均为 `21206e79849fe435dbce164e56ca113e5a18b1c9e8e80df5521ee30a3afdd535`。更改内核、开局、参数或评测脚本后，应重做对照并区分不同版本。
