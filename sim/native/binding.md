# 原生内核 Python 绑定（C ABI v1）

[实现](__init__.py) · [测试](../tests/test_native_binding.py) · [模拟器](../README.md) · [原生 AI 决策](ai.md)

命令校验、排序、资源预约和回执由单独启用的 [Rust 命令执行](command.md) 处理，本页的 `use_native` 不会打开它。

Python 3.11 标准库通过 `ctypes` 访问可选的 [C ABI v1](abi.md)。默认走 Python。在 `use_native` 作用域中，`World` 打包可见性查询，`Grid` 处理寻路和长距离直线检查，`combat` 处理同拍移动与软碰撞。短距离直线检查留在 Python。控制器、订单、资源、伤害和结算在两种运行方式中相同。伤害结算另有独立的可选入口，见[原生战斗伤害结算](combat.md)。

科技与文明修正另有独立开关，见 [Rust 科技内核](research.md)。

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
- `api.visible(watches, points, seats) -> bytearray`：`watches` 与 `points` 接受任意扁平有限数值可迭代对象（`array('d')` 走零拷贝路径），输出 `seats * (len(points) // 2)` 字节、席位优先。
- `api.straight(grid, a, b, medium) -> bool`：返回严格布尔值；合法有限的越界坐标直接交由内核返回 `0`（`False`）。
- `api.route(grid, start, end, medium, radius, facing=1) -> list[tuple[float, float]]`：返回与 `Grid.route` 一致的坐标点列表，无路径返回 `[]`；目标坐标允许位于地图外。起点位于地图外（`[0, width) × [0, height)` 之外）时直接返回 `[]`，不调用原生函数、不生成掩码、不计入 `calls`；半径、朝向等参数错误仍先抛出异常。输出缓冲区按需扩容：首次按 256 个点分配，内核返回 `-2` 时容量翻倍重试，上限为 `width*height+1` 个点；同一 `NativeAPI` 记住已返回的最长路径点数，后续调用从该容量起步，只有出现更长的路径才会重试。每次调用自行分配缓冲区，不跨调用或跨线程共用。
- `api.advance(grid, ids, bodies, hz, sidestep=True) -> array.array`：`ids` 与 `bodies` 接受扁平可迭代对象（`array('Q')` / `array('d')` 走零拷贝路径），返回长度为 `5 * n` 的扁平 `array('d')`；允许越界提案与移动由内核按直达判定处理。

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

性能测试另跑无轨迹的正常对局。预热一次后交替交换运行顺序，报告两组耗时原值和中位数比值，包含建局、打包、完整推进、对账和末态摘要，不含加载库及逐步比较成本。比值低于 1 表示在该样本上使用 Rust 更慢。核对结果时同时检查 `calls`，只成功加载库不能证明内核执行过。

## 离线校验

离线单测使用 `unittest.mock` 模拟全部 C ABI 函数并验证真实内存布局、参数校验、错误码、计数、缓存与上下文复原，不加载外部动态库：

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_native_binding*.py' -v
```
