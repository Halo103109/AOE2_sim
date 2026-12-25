# 原生内核 Python 绑定（C ABI v1）

[实现](__init__.py) · [测试](../tests/test_native_binding.py) · [模拟器](../README.md) · [原生 AI 决策](ai.md)

本页的 `use_native` 只启用视野、寻路和移动。命令、战斗、科技、经济和 AI 各有独立开关，见[统一启用与核对](unified.md)。

Python 3.11 标准库通过 `ctypes` 访问可选的 [C ABI v1](abi.md)。默认走 Python。在 `use_native` 作用域中，`World` 打包可见性查询，`Grid` 处理寻路和长距离直线检查，`combat` 处理同拍移动与软碰撞。短距离直线检查留在 Python。控制器、订单、资源、伤害和结算在两种运行方式中相同。

## 加载策略与上下文边界

- 对外入口为 `from sim.native import use_native, current`。
- `import sim.native` 无任何副作用：不装载动态库、不探测路径、不读取环境变量。
- `current()` 默认返回 `None`，仅在 `with use_native(absolute_dll_path) as api:` 作用域内通过 `contextvars.ContextVar` 暴露当前 `NativeAPI`。
- `use_native(path)` 只接受显式传入的受信任本地绝对路径（`str` 或 `os.PathLike[str]`），拒绝相对路径、裸库名、空串、含 NUL 路径、网络路径（`//...`、`\\...`）与 `bytes`，不从环境变量或回放数据加载路径。
- 进入作用域前完成 `ctypes.CDLL` 装载、`aoes_version() == 1` 校验与全部符号签名绑定；任意失败直接抛出异常且不污染当前上下文。支持嵌套与异常安全复原。

```python
from sim.native import current, use_native

assert current() is None
with use_native("/abs/path/to/libaoes.so") as api:
    assert current() is api
    ok = api.straight(grid, (0.5, 0.5), (3.5, 1.5), "land")
    print(api.calls)
assert current() is None
```

## Python 接口与观测计数

- `api.calls -> dict[str, int]`：返回 `{"visible", "straight", "route", "advance"}` 四个原生函数的实际调用次数浅拷贝；Python 侧参数校验失败不计入，已触发的 C ABI 调用计入（`route` 扩容重试的每次调用都计入）。
- `api.stats() -> dict`：返回全部计数的拷贝。`calls` 同上，`completed` 是正常返回的次数，`retries` 是寻路缓冲区扩容后的重试次数，`failed` 是其余出错的调用。`fallbacks` 记录启用原生库时仍由 Python 完成的检查：`straight_short`（曼哈顿格距不超过 3，按设计留在 Python）、`straight_outside` 与 `route_outside`（起点在地图外）。原生调用出错会直接抛出异常，不会改用 Python 重算。
- `api.build -> str | None`：库自报的构建信息，旧库没有 `aoes_build` 时为 `None`。
- `api.visible(watches, points, seats) -> bytearray`：`watches` 与 `points` 接受任意扁平有限数值可迭代对象（`array('d')` 走零拷贝路径），输出 `seats * (len(points) // 2)` 字节、席位优先。
- `api.straight(grid, a, b, medium) -> bool`：返回严格布尔值；合法有限的越界坐标直接交由内核返回 `0`（`False`）。
- `api.route(grid, start, end, medium, radius, facing=1) -> list[tuple[float, float]]`：返回与 `Grid.route` 一致的坐标点列表，无路径返回 `[]`；目标坐标允许位于地图外。起点位于地图外（`[0, width) × [0, height)` 之外）时直接返回 `[]`，不调用原生函数、不生成掩码、不计入 `calls`；半径、朝向等参数错误仍先抛出异常。输出缓冲区按需扩容：首次按 256 个点分配，内核返回 `-2` 时容量翻倍重试，上限为 `width*height+1` 个点；同一 `NativeAPI` 记住已返回的最长路径点数，后续调用从该容量起步，只有出现更长的路径才会重试。每次调用自行分配缓冲区，不跨调用或跨线程共用。
- `api.advance(grid, ids, bodies, hz, sidestep=True) -> array.array`：`ids` 与 `bodies` 接受扁平可迭代对象（`array('Q')` / `array('d')` 走零拷贝路径），返回长度为 `5 * n` 的扁平 `array('d')`；允许越界提案与移动由内核按直达判定处理。

## 视野刷新

- 可见性查询一次打包本拍需要的全部坐标：未驻扎单位、各席记住的单位与建筑、资源点、地图自带树木，以及各席记忆中尚有余量的牲畜旧位置。牲畜可以离开记忆中的位置，刷新时要用旧位置判断该处是否已空。
- 坐标由裁判侧合并去重后提交，各席只读取自己（或共享视野的直接伙伴）那一行结果。
- `World` 刷新视野时如有异常，会恢复全部席位刷新前的可见集合、记忆、编号、资源与已知地形，再抛出原异常。下次访问会重新刷新。两种后端都适用。

## C ABI v1 映射与内存布局

所有非输出指针为 `const`，所有长度参数均为**元素数**；无跨调用持久化原生对象，全部缓冲区由调用方分配与管理。空输入缓冲区传入静态非空对齐指针与长度 `0`，避免 C/Rust 侧空指针未定义行为。

| ABI 函数 | 签名（`Z=size_t, D=double, B=uint8_t, U=uint64_t, J=int32_t, I=uint32_t`） | 布局与返回值 |
|---|---|---|
| `aoes_version` | `() -> I` | 必须返回 `1` |
| `aoes_visible` | `(D* watches, Z nw, D* points, Z np, Z seats, B* out, Z no) -> J` | `watches` 每 4 列 `[seat, x, y, radius]`；`points` 每 2 列 `[x, y]`；`out` 长度 `seats*(np/2)` 席位优先；返回 `1` 成功，`-1` 报错 |
| `aoes_straight` | `(B* mask, Z nc, Z width, Z height, D x, D y, D tx, D ty) -> J` | `mask` 行优先 `y*width+x`（`1` 可通行、`0` 不可通行）；返回 `1` 直达、`0` 阻塞（含越界）、`-1` 报错 |
| `aoes_route` | `(B* mask, Z nc, Z width, Z height, D x, D y, D tx, D ty, D r, J facing, D* out, Z no) -> J` | `facing` 为 `±1`；`out` 交错 `[x0, y0, ...]`，`no` 为 `2*容量`，容量从 256 个点起按需翻倍，最多 `width*height+1` 个点；返回点数（`0` 无路径），`-2` 时扩容重试，满容量仍为 `-2` 或返回 `-1` 时显式抛出 `RuntimeError` |
| `aoes_advance` | `(U* ids, Z n, D* bodies, Z nb, I hz, B sidestep, B* land, Z nl, B* water, Z nw, Z width, Z height, D* out, Z no) -> J` | `bodies` 每行 9 列 `[原x, 原y, 提案x, 提案y, 半径, 速度, 朝向, 提案0/1, 介质0陆1水]`；`out` 每行 5 列 `[x, y, 侧移0/1, 原始侧移目标x, 原始侧移目标y]`；返回 `1` 成功，`-1` 报错 |

## 掩码缓存与参数校验

- **实例级弱引用缓存**：`NativeAPI` 内部以 `WeakKeyDictionary` 按具体 `Grid` 实例、`grid.revision`（及宽高）和介质（`"land"` / `"water"`）缓存按 `Grid.navigation_mask` 批量生成的行优先 `bytearray` 及其 `uint8_t*` 指针，绝不向 `World` 或 `Grid` 写入任何属性。
- **防误复用**：相同 `revision` 的不同 `Grid` 实例与 `deepcopy(grid)` / `World.fork()` 产生的新实例各自独立缓存；`grid.revision` 变化时立即淘汰旧修订掩码；`Grid` 回收时自动释放缓存项。
- **防截断与防溢出**：对 `size_t`、`uint64_t`、`uint32_t`、`int32_t`、`uint8_t` 及有限浮点数做严格类型与边界校验（拒绝 `bool` 混入数值、`float` 截断、负数回绕、整型溢出及 `NaN`/`Inf`），避免 `ctypes` 静默截断。
- **低开销指针传递**：仅在模块加载时定义固定 `POINTER(c_double)`、`POINTER(c_uint8)`、`POINTER(c_uint64)`，调用期通过 `ctypes.pointer(c_type.from_buffer(buf))` 取址，不按长度动态构造 `c_type * N` 数组类。

## 实际运行与对照

只显式使用自己构建的可信动态库。以下 Windows PowerShell 命令从项目根目录运行，要求 Rust 1.80 或更高版本及匹配的链接器。Linux 使用 `libaoes_native.so`，macOS 使用 `libaoes_native.dylib`。

```powershell
cargo test --offline --manifest-path sim/native/Cargo.toml
cargo build --release --offline --manifest-path sim/native/Cargo.toml
$lib = (Resolve-Path sim/native/target/release/aoes_native.dll).Path
py -3.11 -E -S -B -m sim.native_check $lib --case team --combined --mirror --seconds 90
py -3.11 -E -S -B -m sim.native_check $lib --combined --mirror --repeats 3 --output native-run.json
py -3.11 -E -S -B -m sim.batch --workers 2 --verify --native-library $lib
```

设置过 `CARGO_TARGET_DIR` 时从该目录选择产物。`--combined` 在常规局和会话中使用综合开局，竞技场继续用其参考设置。`--seconds` 只截短检查，完整局保留原时限。两种后端逐步核对世界摘要和当拍事件，在发令时还会比较各席观察、命令和回执。首个差异会中止并给出时间步和字段。另做 Python 保存、Rust 续跑与分支、Python 重新读取的往返校验。

性能测试另跑无轨迹的正常对局。预热一次后交替交换运行顺序，报告两组耗时原值和中位数比值，包含建局、打包、完整推进、对账和末态摘要，不含加载库及逐步比较成本。比值低于 1 表示在该样本上使用 Rust 更慢。

### 覆盖证据

结果一致不代表 Rust 执行过。`native_check` 按案例、方向和阶段分别计数，写入 `coverage`。阶段包括逐步对照 `trace`、计时 `timing`，以及恢复流程的 `load`（重放存档）、`fork`、`original`（原支继续）、`branch`（分支继续）、`save` 与 `reload`（Python 重新读取，须为零次原生调用）。合计数不参与判定。

| `status` | 含义 | 退出码 |
|---|---|---|
| `pass` | 库来源已核对，每个案例、方向与恢复阶段都完成了全部四个内核 | 0 |
| `partial` | 同上，但调用方用 `--require` 只要求了部分内核 | 0 |
| `incomplete` | 结果一致，但有内核或阶段未执行，或库来源无法确认。`problems` 逐条列出 | 3 |
| `fail` | 结果不一致或运行出错。报告保留已收集的证据，同时抛出原异常 | 1 |

- 默认要求全部四个内核，`--require KERNEL` 可重复指定。
- `fleet` 与 `mixed` 场地开阔，整局不会触发寻路。报告把这两例的 `route` 标为未覆盖，只有同一方向的其他案例完成过寻路时才算通过。显式使用 `--require route` 时没有这项豁免。
- 恢复后的两条分支会继续到所需内核都被调用为止，步数记录在 `steps`。默认开局约 42 步。
- `library` 记录 ABI 版本、文件 SHA256、crate 版本、构建配置、编译器版本和源码标识，不记录路径。源码标识须与当前 `sim/native` 一致。替身、旧库和用其他源码构建的库都不能得到 `pass`。`engine` 是 Python 源码摘要。
- 用 `--seconds` 截短后，常规局可能来不及触发某个内核，此时结果为 `incomplete`。例如 `--case team --seconds 1` 不会调用 `straight`。

## 离线校验

离线单测使用 `unittest.mock` 模拟全部 C ABI 函数并验证真实内存布局、参数校验、错误码、计数、缓存与上下文复原，不加载外部动态库：

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_native_binding*.py' -v
```

[证据与视野测试](../tests/test_native_evidence.py)中有一组只用真实动态库的测试，需要显式给出路径，否则跳过：

```bash
SIM_NATIVE_TEST_LIBRARY=/abs/path/libaoes_native.so python3 -B -m unittest sim.tests.test_native_evidence -v
```
