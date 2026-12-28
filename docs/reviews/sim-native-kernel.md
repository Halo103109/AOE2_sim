# Rust 原生内核独立评审（issue #56）

基线 `a4d23fc2`，2026-12-25，Linux x86-64，Python 3.12.3，glibc 2.39。只读评审，未改生产源码。

## 结论

1. **本次没有执行过任何 Rust 代码。** 本机没有 `cargo`、`rustc` 和链接器，也没有现成的 `libaoes_native`。工单要求复用现有工具链、不新建环境，所以没有安装。**Rust 实际调用次数为 0，Python vs Rust 计时为未测**，须在已有工具链的云端按[复验命令](#复验命令)补齐。
2. **已确认一个会中断对局的缺陷（P0）**：启用原生后端并配置 `livestock` 时，牲畜在雾中移动后，视野查询抛出 `KeyError`。缺陷在 Python 桥接层，与动态库的实现无关，纯 Python 正常。
3. **已确认一个跨后端舍入风险（P1）**：`routing.rs` 仍用系统 `hypot`，在三组抽样中约 0.4% 至 0.6% 的结果与 Python 不同。随机路线未见分歧，但能构造出路线不同的合法输入。
4. **按现有接线，整局提速空间很小**：即使内核耗时为零，三个短场景的上限也只有约 1.03、1.05 和 1.14 倍。热点主要在开局地形生成、目标与视野记账，都不在四个原生函数内。
5. 其余接线、调用次序、掩码失效、错误码和分支恢复，未发现其他结果分歧。

## 证据分级

| 标记 | 含义 |
|---|---|
| 实测 | 本次运行得到 |
| 替身实测 | 真实的 `NativeAPI`、ctypes 缓冲区、掩码缓存、`engine.py` 和调用点，只把四个 C 函数换成按 Rust 源码逐行移植的 Python 函数。能证明接线、打包和算法等价，**不能证明编译产物正确** |
| 读码 | 只读源码得出，未运行 |
| 未测 | 需要 Rust 产物 |

替身有两处与 Rust 不同：视野用朴素扫描，没有覆盖 `sight.rs` 的 BVH；也不经过 `lib.rs` 的指针、重叠和 panic 检查。

## 实际接线（读码，次数为替身实测）

| 函数 | 调用点 | 何时走原生 |
|---|---|---|
| `visible` | `World._visibility`（`sim/world.py:264`），由 `_refresh` 和弹道瞄准 `sim/projectiles.py:125` 使用 | 作用域内始终 |
| `straight` | `Grid.straight`（`sim/map.py:174`） | 起点在图内且格距大于 3。更短的留在 Python |
| `route` | `Grid.route`（`sim/map.py:199`） | 起点在图内 |
| `advance` | `combat.move`（`sim/combat.py:373`）经 `engine.steering` | 当拍有移动提案 |

- 只有 `sim.native_check` 和 `sim.batch --native-library` 会启用原生后端。Studio、`sim` 主入口和 PER 宿主都没有启用入口。
- 开关是 `ContextVar`。普通 `threading.Thread` 看不到它，会**静默退回 Python**，复制上下文后才可见（实测）。结果不受影响，但会误以为已加速，应以 `calls` 为准。
- `sim/objectives.py:156` 自带一份逐单位视野扫描，不经过原生后端。

## 发现

### P0 雾中牲畜使原生视野抛出 `KeyError`（替身实测，必现）

`engine.visibility` 只为单位、记忆中的敌方单位、资源点**当前位置**和静态树收集查询点。`World._refresh`（`sim/world.py:336`）还会查询牲畜的**旧位置** `old[2]`。牲畜离开视野后，旧位置不在 `indices` 中，`sim/native/engine.py:36` 抛出 `KeyError`。共享视野分支用同一张索引表，同样受影响（读码）。

| `sim.tests.test_livestock` | 用例 | 错误 |
|---|---|---|
| 纯 Python | 6 | 0 |
| 启用原生接线 | 6 | 2：`test_capture_contest_stale_orders_and_privacy`、`test_does_not_follow_an_unseen_herd` |

- **影响**：异常发生在 `_refresh` 中途，`visible` 已清空，部分席位已更新。该世界不应继续使用。
- **为何漏检**：`native_check` 的八个场景和 `combined.json` 都没有启用 `livestock`。
- **建议**：把各席 `resources` 中牲畜的记忆位置加入 `points`，并在 `native_check` 增加一局牲畜离开视野的场景。

### P1 寻路的 `hypot` 与 Python 不一致（实测 + 替身实测）

`motion.rs` 已改用自带的 `hypot2`，`routing.rs` 的启发值和到达判定仍用 `f64::hypot`，在 linux-gnu 上即系统 `hypot`。下表以 Python `math.hypot` 为准：

| 输入 | 样本 | 系统 `hypot` 不同 | `hypot2` 不同 |
|---|---|---|---|
| 格心到格心 | 57,600 | 254 | 0 |
| 格心到 2⁻²⁸ 网格点 | 1,000,000 | 5,651 | 0 |
| 接触尺度 | 1,000,000 | 6,102 | 0 |

| 路线对照 | 路线数 | 不同 |
|---|---|---|
| 40×40，18% 障碍，随机端点 | 4,060 | 0 |
| 48×48，4% 障碍，对齐端点（平局多） | 2,710 | 0 |
| 刻意把半径取为分歧距离 | 构造搜索 | 17 |

构造例：60×60 空地，`(0.5,0.5)` 到 `(33.7,32.3)`，半径 `1.7262688087322935`。Python 止于 `(31.999999,31.999999)`，系统 `hypot` 版止于 `(32.5,31.5)`。实战概率低，但一旦发生，路径立即进入世界摘要并持续分叉。Windows 的数学库不同，不能沿用这里的比例。

**建议**：`routing.rs` 复用 `hypot2`，并加入上述构造例。

### P1 核对工具的通过条件偏松（读码）

- 使用 `--seconds` 时只要求 `visible` 非零，`advance` 为 0 也能通过。
- 使用 `--case` 或 `--seconds` 时，不要求 `route` 和 `straight` 非零。
- 会话往返的 `calls` 不参与判定。本次种子下 `straight` 就是 0。

**建议**：按场景声明必须触发的函数，未触发即失败。

### P2 每次调用都有与路径长短无关的整图开销（读码）

`lib.rs::mask_ok` 每次都逐格检查掩码。`straight` 本来只需走几格，却要先扫完整图，`advance` 要扫陆、水两张。128×128 的图分别是 16,384 和 32,768 格。`route` 另外分配两个整图数组。实际耗时未测。**建议**：掩码按 revision 只验证一次。这需要改动 ABI，应先测量再决定。

### P2 有城门的席位会重复计算整批移动（替身实测）

`engine.steering` 按不同的通行图各调用一次 `advance`，每次都传入并结算全部单位，最后只取本席结果。四席各有一座城门时，一拍调用 4 次。结果正确，成本随有门席位数线性增长。

此外，后一张图的调用若失败，前面席位的路径清空和 `sidestep` 事件已经发生（读码）。**建议**：先完成全部调用，再写入世界。

### P3 其他

- **掩码依赖 revision 纪律**：直接改 `solid` 而不增加 `revision` 会得到旧结果（实测）。已检查生产代码中的修改点，未发现启用掩码后漏增的情况。
- **恢复不绑定后端**：快照的引擎摘要只含 `.py`，不记录动态库。文档已说明，跨后端恢复仍应视为需单独验证。
- **负半径**：Python 接受，桥接层抛 `ValueError`。未发现生产调用会传入负值。

## 逐项核查

| 项目 | 结果 | 依据 |
|---|---|---|
| 视野隔离、一跳共享 | 每席独立输出，共享只合并直接伙伴。除 P0 外一致 | 替身实测 |
| 陆水 A*、平局次序 | 邻格次序、对角代价和 `(f, g, x*facing, y)` 一致。例外见 P1 | 读码、替身实测 |
| 直线边界 | 1e-12 角点容差、两侧格检查和越界结果一致 | 读码、替身实测 |
| 软碰撞、同拍移动 | 全部邻居先按提案位置入表，再逐个结算，次序与 Python 相同 | 读码、替身实测 |
| 舍入 | 2²⁸ 量化与偶数舍入一致。0 至 179 的接触角在本机 `sin`/`cos` 无差异 | 实测 |
| 内存生命周期 | 缓冲区由调用方持有，掩码随 `Grid` 弱引用释放，Rust 不留指针 | 读码 |
| 错误码、异常 | `-1`、`-2` 和未知返回值都显式抛错，不静默退回。panic 转 `-1` | 读码、模拟单测 |
| 快照、跨进程恢复 | 会话往返、分支和 `test_host_snapshot` 29 例通过 | 替身实测 |
| 编译产物、BVH、FFI 边界 | 源码含 50 项 Rust 测试，本次未运行 | 未测 |

`test_host_process_restart` 等用例会另起子进程，子进程不继承替身，走纯 Python。

## 运行结果

**公开短控制**：`team`，综合开局，种子 77，90 秒，正反双向各 180 拍。世界摘要、事件、各席观察、命令和回执逐拍一致（替身实测）。

| | `visible` | `straight` | `route` | `advance` |
|---|---|---|---|---|
| Rust 实际调用 | 0 | 0 | 0 | 0 |
| 替身，正向 | 183 | 3 | 12 | 58 |
| 替身，反向 | 183 | 3 | 12 | 58 |
| 替身，会话往返 114 拍 | 159 | 0 | 6 | 10 |

正向轨迹摘要 `84f3ea02…e2608`，反向 `f0686e48…93887`。

**现有测试**：27 个模块共 253 例在替身下运行，251 例通过，2 例即 P0。另有原生相关的模拟单测 55 例全部通过。

## 性能

单位为进程 CPU 秒，三次中位数。本机与其他任务共用，负载约 11，因此不采用墙钟时间。“仅桥接”是替身整局减去替身内核的耗时，包含打包、取回和掩码生成，相当于**内核免费时的整局耗时**。

| 场景 | 纯 Python | 仅桥接 | 提速上限 |
|---|---|---|---|
| `team` 90 秒，74×74 | 0.532 | 0.518 | 1.03 |
| `crowd` 30 秒，128×128 | 1.345 | 1.284 | 1.05 |
| `choke` 30 秒，30×18 | 0.127 | 0.112 | 1.14 |

上限未计 Rust 自身和真实 ctypes 调用的耗时，实际只会更低。各组样本间波动约 5% 至 15%，`team` 与 `crowd` 的上限和 1 没有可靠差别。

| 桥接开销，微秒/次 | `visible` | `advance` | `route` | `straight` |
|---|---|---|---|---|
| `team` | 237 | 128 | 55 | 86 |
| `crowd` | 502 | 225 | 63 | 未触发 |
| `choke` | 107 | 131 | 33 | 13 |

**瓶颈**（cProfile 累计占比，互相包含，不可相加）：

| | `team` 90 秒 | `crowd` 30 秒 |
|---|---|---|
| 建局 | 34% | 68% |
| 其中 `_flood_land` | 19% | 46% |
| `objectives.finish` | 28% | 19% |
| `_refresh` | 27% | 20% |
| `_visibility` 本身 | 5.6% | 未进前 26 |

短局会放大建局占比，长局需另测。

## 优先级建议

| 顺序 | 事项 |
|---|---|
| 1 | 修复 P0，补牲畜场景 |
| 2 | 在云端构建产物，跑完下方命令，补齐真实次数和计时 |
| 3 | `routing.rs` 改用 `hypot2` |
| 4 | 收紧 `native_check` 的触发条件 |
| 5 | 先优化 Python 侧的地形连通检查和 `_refresh`，再考虑扩大原生范围 |
| 6 | 合并有门席位的重复 `advance`，按测量结果决定掩码验证方式 |

第 1、3 项完成前，不建议默认启用原生后端，含牲畜的对局不应启用。

## 复验命令

有 Rust 1.80 以上和链接器的机器，从项目根目录运行：

```sh
cargo test --offline --manifest-path sim/native/Cargo.toml
cargo build --release --offline --manifest-path sim/native/Cargo.toml
LIB="${CARGO_TARGET_DIR:-$PWD/sim/native/target}/release/libaoes_native.so"
python3 -E -S -B -m sim.native_check "$LIB" --case team --combined --mirror --seconds 90 --repeats 3
python3 -E -S -B -m sim.native_check "$LIB" --combined --mirror --repeats 3 --output data/native-full.json
```

同种子下轨迹摘要应与上文相同，`calls` 也应与替身一致。最后一条是完整长局，由云端执行。

以下不需要 Rust。先从本文附录取出脚本：

```sh
mkdir -p data/issue56
awk '/^<!-- file: /{f="data/issue56/"$3; getline; next} /^```$/{f=""} f{print > f}' docs/reviews/sim-native-kernel.md
export PYTHONPATH=.:data/issue56
python3 -S -B data/issue56/suite.py standin test_livestock     # P0：2 个 KeyError
python3 -S -B data/issue56/suite.py python test_livestock      # 对照：0 个
python3 -S -B data/issue56/standin.py SELF --case team --combined --mirror --seconds 90
python3 -S -B data/issue56/edge.py                             # 构造路线、线程、revision
python3 -S -B data/issue56/probe.py hypot                      # 另有 routes、ties
python3 -S -B data/issue56/timing.py
python3 -S -B data/issue56/prof.py team 90
```

替身需要 glibc 的 `libm.so.6`。`SELF` 只用来通过文件存在检查，所以替身报告里的 `library_sha256` 是脚本摘要，不是动态库。`routes` 和 `ties` 按时间截止，路线总数随机器而变。

## 未测范围

- Rust 编译、50 项 Rust 测试、BVH、FFI 边界检查和 panic 转换。
- Python vs Rust 的真实计时，含动态库调用成本。
- 其余七个 `native_check` 场景的逐拍对照，以及任何完整长局。
- Python 3.11、Windows、macOS 和其他处理器架构。
- `sim.batch` 多进程装载真实动态库。

## 附录：评审脚本

<!-- file: standin.py -->
```python
"""Audit stand-in: Python port of the Rust kernels behind the real bridge. NOT Rust execution."""
import ctypes, heapq, json, sys, time
from collections import Counter, defaultdict
from contextlib import contextmanager
from math import cos, floor, ceil, hypot, inf, isclose, sin, trunc
from sim import native, native_check
from sim.native import NativeAPI

LIBM = ctypes.CDLL("libm.so.6").hypot          # what Rust f64::hypot links to on linux-gnu
LIBM.argtypes, LIBM.restype = (ctypes.c_double,) * 2, ctypes.c_double
SPENT = defaultdict(float)                     # time inside the stand-in kernels
D = (1, 0, 1.), (0, 1, 1.), (-1, 0, 1.), (0, -1, 1.), (1, 1, 1.41421356237), \
    (-1, 1, 1.41421356237), (-1, -1, 1.41421356237), (1, -1, 1.41421356237)

def two_square(x):
    p = x*x; c = 134217729.*x; hi = c-(c-x); lo = x-hi
    return p, ((hi*hi-p) + 2.*hi*lo) + lo*lo

def hypot2(x, y):                              # motion.rs::hypot2, normal range only
    a, b = abs(x), abs(y)
    if a < b: a, b = b, a
    if b <= a*2.**-27: return a
    assert 2.**-400 <= a <= 2.**450
    (ah, al), (bh, bl) = two_square(a), two_square(b)
    s = ah+bh; lo = ((bh-(s-ah))+al)+bl
    h = s+lo; l = lo-(h-s)
    r = h**.5; rh, rl = two_square(r)
    return r + ((h-rh)+(l-rl))/(2.*r)

def line(m, w, h, a, b):
    if not (0 <= a[0] < w and 0 <= a[1] < h and 0 <= b[0] < w and 0 <= b[1] < h): return False
    op = lambda x, y: 0 <= x < w and 0 <= y < h and m[y*w+x] == 1
    x, y, ex, ey = floor(a[0]), floor(a[1]), floor(b[0]), floor(b[1])
    dx, dy = b[0]-a[0], b[1]-a[1]
    sx, sy = (1 if dx >= 0 else -1), (1 if dy >= 0 else -1)
    for _ in range(abs(ex-x)+abs(ey-y)):
        if (x, y) == (ex, ey): break
        vx = abs((float(x+(sx > 0))-a[0])*dy) if x != ex else inf
        vy = abs((float(y+(sy > 0))-a[1])*dx) if y != ey else inf
        k = isclose(vx, vy, rel_tol=1e-12, abs_tol=1e-12)
        if k and not (op(x+sx, y) and op(x, y+sy)): return False
        if k or vx < vy: x += sx
        if k or vy < vx: y += sy
        if not op(x, y): return False
    return (x, y) == (ex, ey)

def astar(m, w, h, a, b, r, facing, hyp=LIBM):
    op = lambda x, y: 0 <= x < w and 0 <= y < h and m[y*w+x] == 1
    sx, sy, goal = floor(a[0]), floor(a[1]), (floor(b[0]), floor(b[1]))
    if not op(*goal):
        R = r+.708
        if r == 0 or not any(op(x, y) and hyp(x+.5-b[0], y+.5-b[1]) <= R
                for y in range(max(0, floor(b[1]-R)), min(h, ceil(b[1]+R)))
                for x in range(max(0, floor(b[0]-R)), min(w, ceil(b[0]+R)))): return []
    costs, via, q = {(sx, sy): 0.}, {}, [(0., 0., sx*facing, sy)]
    while q:
        _, g, o, y = heapq.heappop(q); x = o*facing
        if costs[x, y] < g: continue
        f = min(max(b[0], x+.000001), x+.999999), min(max(b[1], y+.000001), y+.999999)
        if (x, y) == goal or hyp(b[0]-f[0], b[1]-f[1]) <= r:
            path, c = [], (x, y)
            while c in via: path.append((c[0]+.5, c[1]+.5)); c = via[c]
            path.reverse()
            if (x, y) == goal: path.append(b)
            elif hyp(b[0]-x-.5, b[1]-y-.5) > r: path.append(f)
            elif not path: path.append((x+.5, y+.5))
            return path
        for dx, dy, s in D:
            n = x+dx, y+dy
            if not op(*n) or dx and dy and not (op(x+dx, y) and op(x, y+dy)): continue
            c = g+s
            if c >= costs.get(n, inf): continue
            costs[n] = c; via[n] = x, y
            heapq.heappush(q, (c+max(0., hyp(b[0]-n[0]-.5, b[1]-n[1]-.5)-r), c, n[0]*facing, n[1]))
    return []

def timed(name):
    def wrap(fn):
        def call(*args):
            t = time.perf_counter()
            try: return fn(*args)
            finally: SPENT[name] += time.perf_counter()-t
        return call
    return wrap

@timed("visible")
def visible(ws, nw, ps, np, seats, out, no):
    ws, ps, n = ws[:nw], ps[:np], np//2
    rows = defaultdict(list)
    for i in range(0, nw, 4): rows[int(ws[i])].append((ws[i+1], ws[i+2], ws[i+3]*ws[i+3]))
    for s, obs in rows.items():
        for i in range(n):
            x, y = ps[2*i], ps[2*i+1]
            for ox, oy, r2 in obs:
                dx, dy = x-ox, y-oy
                if dx*dx+dy*dy <= r2: out[s*n+i] = 1; break
    return 1

@timed("straight")
def straight(m, nc, w, h, x, y, tx, ty):
    return int(line(ctypes.string_at(m, nc), w, h, (x, y), (tx, ty)))

@timed("route")
def route(m, nc, w, h, x, y, tx, ty, r, facing, out, no):
    path = astar(ctypes.string_at(m, nc), w, h, (x, y), (tx, ty), r, facing)
    if 2*len(path) > no: return -2
    for i, p in enumerate(path): out[2*i], out[2*i+1] = p
    return len(path)

@timed("advance")
def advance(ids, n, bs, nb, hz, side, land, nl, water, nw, w, h, out, no):
    ids, raw = ids[:n], bs[:nb]
    B = [raw[i:i+9] for i in range(0, nb, 9)]
    masks = ctypes.string_at(land, nl), ctypes.string_at(water, nw)
    occ = [(b[2], b[3]) if b[7] else (b[0], b[1]) for b in B]
    cells = defaultdict(list)
    for i, p in enumerate(occ): cells[trunc(p[0]), trunc(p[1])].append(i)
    for i, (ux, uy, px, py, rad, spd, fac, prop, med) in enumerate(B):
        ox = 0.; sxy = 0., 0.
        if not prop: x, y = ux, uy
        else:
            clear = lambda e: line(masks[int(med)], w, h, (ux, uy), e)
            x, y, dx, dy, near = px, py, 0., 0., None
            for ci in range(trunc(px)-1, trunc(px)+2):
                for cj in range(trunc(py)-1, trunc(py)+2):
                    for j in cells.get((ci, cj), ()):
                        if j == i: continue
                        qx, qy = occ[j]; d = hypot2(x-qx, y-qy); R = B[j][4]+rad
                        if d >= R: continue
                        if near is None or (d, ids[j]) < near[:2]: near = d, ids[j], j
                        if d < 1e-6:
                            ax = fac if ids[i] < ids[j] else B[j][6]
                            pair = ids[i]+ids[j]
                            t = float((pair & 0xffffffff if ax else pair) % 180)
                            fl = 1. if ids[i] < ids[j] else -1.
                            nx, ny = fl*cos(t)*(ax or 1.), fl*sin(t)
                        else: nx, ny = (x-qx)/d, (y-qy)/d
                        dx += nx*(R-d)*.45; dy += ny*(R-d)*.45
            step = spd/hz
            if dx or dy:
                k = min(step/max(hypot2(x+dx-ux, y+dy-uy), 1e-8), 1.)
                e = ux+k*(x+dx-ux), uy+k*(y+dy-uy)
                if clear(e): x, y = e
            if side and near and hypot2(x-ux, y-uy) < 1e-6:
                fr = (fac if ids[i] < near[1] else B[near[2]][6]) or 1.
                vx, vy = px-ux, py-uy; d = hypot2(vx, vy)
                if d >= 1e-5:
                    sc = min(step, rad, d)/d
                    for sg in (fr, -fr):
                        e = ux-sg*vy*sc, uy+sg*vx*sc
                        if clear(e): x, y = e; ox, sxy = 1., e; break
            if fac:
                Q = 268435456.; zx, zy = float(round(x*Q))/Q, float(round(y*Q))/Q
                if zx == trunc(zx): zx += fac/Q
                if clear((zx, zy)): x, y = zx, zy
        for k, v in enumerate((x, y, ox, *sxy)): out[5*i+k] = v
    return 1

@contextmanager
def use(path=None):
    """Same context variable, counters, validation, mask cache and ctypes buffers as use_native."""
    api = NativeAPI("standin", None, dict(aoes_visible=visible, aoes_straight=straight,
                                          aoes_route=route, aoes_advance=advance))
    token = native._CURRENT.set(api)
    try: yield api
    finally: native._CURRENT.reset(token)

if __name__ == "__main__":
    native_check.use_native = use
    native_check.main([__file__ if a == "SELF" else a for a in sys.argv[1:]])
```

<!-- file: suite.py -->
```python
"""Run existing unittest modules with the accelerator active. suite.py python|standin module..."""
import sys, time, unittest
from collections import Counter
from contextlib import nullcontext
import standin
from sim.native import engine
from sim import native
backend, *mods = sys.argv[1:]
per = Counter(); orig = engine.steering
def steering(api, *a):
    n = api.calls["advance"]; r = orig(api, *a); per[api.calls["advance"]-n] += 1; return r
engine.steering = steering
t = time.time()
with (standin.use() if backend == "standin" else nullcontext()) as api:
    s = unittest.defaultTestLoader.loadTestsFromNames(["sim.tests."+m for m in mods])
    r = unittest.TextTestRunner(verbosity=0, stream=sys.stderr).run(s)
    print(backend, mods, "ran", r.testsRun, "failures", len(r.failures), "errors", len(r.errors),
          "skipped", len(r.skipped), "calls", api and api.calls, "advance calls per moving tick", dict(per),
          "seconds", round(time.time()-t, 1))
    for test, text in r.failures+r.errors: print("--", test.id(), "|", text.strip().splitlines()[-1][:200])
```

<!-- file: probe.py -->
```python
"""Audit probes. Usage: probe.py hypot|routes|ties"""
import json, random, sys, time
from math import hypot
import standin
from sim.map import Grid

def hyp():
    rng, out = random.Random(56), {}
    def tally(name, pairs):
        n = libm = port = 0
        for x, y in pairs:
            p = hypot(x, y); n += 1
            libm += standin.LIBM(x, y) != p; port += standin.hypot2(x, y) != p
        out[name] = dict(n=n, libm_differs=libm, hypot2_differs=port)
    tally("tile centre to tile centre", ((float(x), float(y)) for x in range(240) for y in range(240)))
    tally("tile centre to 2^-28 point", ((rng.randrange(120*2**28)/2**28-rng.randrange(120)-.5,
          rng.randrange(120*2**28)/2**28-rng.randrange(120)-.5) for _ in range(1000000)))
    tally("contact scale", ((rng.uniform(-1, 1), rng.uniform(-1, 1)) for _ in range(1000000)))
    print(json.dumps(out, indent=1))

def ties():
    """Aligned endpoints on sparse maps maximise equal-cost ties, where one ULP can reorder the heap."""
    rng, n, bad, ctl, sample = random.Random(57), 0, 0, 0, None
    end = time.time()+40
    while time.time() < end:
        w = h = 48
        g = Grid(["".join("#" if rng.random() < .04 else "." for _ in range(w)) for _ in range(h)])
        m = bytes(g.navigation_mask("land"))
        for _ in range(10):
            a, b = ((rng.randrange(2*w)/2, rng.randrange(2*h)/2) for _ in range(2))
            r, f = rng.choice((0, 1., 2., 5.)), rng.choice((1, -1))
            want = g.route(a, b, "land", r, f); n += 1
            got = standin.astar(m, w, h, a, b, r, f)
            ctl += standin.astar(m, w, h, a, b, r, f, hypot) != want
            if got != want:
                bad += 1; sample = sample or dict(rows=g.rows, a=a, b=b, r=r, facing=f, python=want, libm=got)
    print(json.dumps(dict(routes=n, libm_differs=bad, control_differs=ctl, sample=sample)))

def routes():
    """Python Grid.route against the ported A* with libm hypot (Rust routing.rs) and with math.hypot (control)."""
    rng, bad, ctl, n, sample = random.Random(56), 0, 0, 0, None
    end = time.time()+45
    while time.time() < end:
        w = h = 40
        g = Grid(["".join("#" if rng.random() < .18 else "." for _ in range(w)) for _ in range(h)])
        m = bytes(g.navigation_mask("land"))
        for _ in range(10):
            a, b = ((rng.randrange(w*2**28)/2**28, rng.randrange(h*2**28)/2**28) for _ in range(2))
            r, f = rng.choice((0, 0, .5, 4., 7.)), rng.choice((1, -1))
            want = g.route(a, b, "land", r, f)
            n += 1
            got = standin.astar(m, w, h, a, b, r, f)
            ctl += standin.astar(m, w, h, a, b, r, f, hypot) != want
            if got != want:
                bad += 1; sample = sample or dict(rows=g.rows, a=a, b=b, r=r, facing=f, python=want, libm=got)
    print(json.dumps(dict(routes=n, libm_differs=bad, control_differs=ctl, sample=sample)))

if __name__ == "__main__":
    dict(hypot=hyp, routes=routes, ties=ties)[sys.argv[1]]()
```

<!-- file: edge.py -->
```python
"""One-second edge probes."""
import ctypes, json, math, threading, contextvars
from math import hypot
import standin
from sim.map import Grid
from sim.native import current
out = {}
m = ctypes.CDLL("libm.so.6"); 
for f in (m.cos, m.sin): f.argtypes, f.restype = (ctypes.c_double,), ctypes.c_double
out["contact angles where libm sin/cos differ from Python"] = sum(m.cos(float(i)) != math.cos(i) or m.sin(float(i)) != math.sin(i) for i in range(180))
# Reach threshold exactly at a distance the two hypots round differently.
g = Grid(["."*60]*60); mask = bytes(g.navigation_mask("land")); found = 0
for i in range(1, 50):
    for j in range(1, 50):
        for fx in (.25, .375, .7, .9):
            a, b = (.5, .5), (i+fx, j+.3)
            for cx, cy in ((i-1, j-1), (i-2, j-1), (i-1, j-2)):
                if cx < 0 or cy < 0: continue
                dx, dy = b[0]-(cx+.999999), b[1]-(cy+.999999)
                r = hypot(dx, dy)
                if standin.LIBM(dx, dy) == r: continue
                p, n = g.route(a, b, "land", r), standin.astar(mask, 60, 60, a, b, r, 1)
                if p != n:
                    found += 1; out.setdefault("route example", dict(a=a, b=b, r=repr(r), python_tail=p[-2:], libm_tail=n[-2:]))
out["constructed threshold routes that differ"] = found
with standin.use() as api:
    seen = []
    t = threading.Thread(target=lambda: seen.append(current())); t.start(); t.join()
    c = contextvars.copy_context()
    t = threading.Thread(target=lambda: seen.append(c.run(current))); t.start(); t.join()
    out["plain thread sees accelerator"], out["copied-context thread sees it"] = seen[0] is api, seen[1] is api
    g = Grid(["."*9]*9); g.straight((.5, .5), (8.5, 8.5), "land")
    g.solid[4, 4] = 1; stale = g.straight((.5, .5), (8.5, 8.5), "land"); g.revision += 1
    out["edit without revision bump: stale result, after bump"] = [stale, g.straight((.5, .5), (8.5, 8.5), "land")]
    before = api.calls["straight"]; g.straight((.5, .5), (2.5, 1.5), "land"); g.straight((.5, .5), (2.5, 2.5), "land")
    out["native calls for grid distance 3, then 4"] = api.calls["straight"]-before
print(json.dumps(out, indent=1))
```

<!-- file: timing.py -->
```python
"""Upper bound for any kernel: wall time of the bridged run minus time inside the stand-in kernels."""
import json, os, time
from collections import Counter, defaultdict
from statistics import median
import standin; standin.time.perf_counter = time.process_time  # CPU time: the host is shared
from sim import Slot, World, Grid, Order, combat, native_check
from sim.match import Match
from sim.native import NativeAPI, engine
from sim.world import World as W
clock = time.process_time
def outer(table, name, fn):
    def call(*a, **k):
        t = clock()
        try: return fn(*a, **k)
        finally: table[name][0] += clock()-t; table[name][1] += 1
    return call
games, out = native_check.cases(), {}
for case, secs in (("team", 90), ("crowd", 30), ("choke", 30)):
    game = games[case]; opt = native_check.inputs(True) if isinstance(game, Match) else {}
    go = lambda: native_check.run_once(game, 77, False, secs, opt)
    ref, py, free, inner = go(), [], [], []
    for i in range(3):
        for mode in ("ps" if i % 2 else "sp"):
            standin.SPENT.clear(); t = clock()
            if mode == "p": assert go() == ref; py.append(clock()-t)
            else:
                with standin.use() as api: assert go() == ref; calls = api.calls
                total = clock()-t; k = sum(standin.SPENT.values()); free.append(total-k); inner.append(k)
    a, b = defaultdict(lambda: [0., 0]), defaultdict(lambda: [0., 0])
    keep = combat._steering, Grid.route, W._visibility, engine.steering, engine.visibility, NativeAPI.route, NativeAPI.straight
    combat._steering, Grid.route, W._visibility = (outer(a, n, f) for n, f in zip(("advance", "route", "visible"), keep))
    go(); combat._steering, Grid.route, W._visibility = keep[:3]
    engine.steering, engine.visibility = outer(b, "advance", keep[3]), outer(b, "visible", keep[4])
    NativeAPI.route, NativeAPI.straight = outer(b, "route", keep[5]), outer(b, "straight", keep[6])
    standin.SPENT.clear()
    with standin.use(): go()
    engine.steering, engine.visibility, NativeAPI.route, NativeAPI.straight = keep[3:]
    out[case] = dict(sim_seconds=secs, ticks=ref[0], calls=calls, python_s=[round(x, 3) for x in py],
        bridge_only_s=[round(x, 3) for x in free], standin_kernel_s=[round(x, 3) for x in inner],
        speedup_ceiling=round(median(py)/median(free), 3),
        python_section_ms={k: [round(v[0]*1e3, 1), v[1]] for k, v in a.items()},
        bridge_overhead_us_per_call={k: round((v[0]-standin.SPENT[k])/v[1]*1e6, 1) for k, v in b.items()})
w = World(Grid.plain(40, 20), [Slot(i) for i in (1, 2, 3, 4)], systems={"relations": {"gates": ["wall"]}}, hz=2)
us = {}
for p in (1, 2, 3, 4):
    w.spawn(p, "wall", (2.5+p*4, 1.5)); us[p] = w.spawn(p, "scout", (4.5, 3.5+p*3))
with standin.use() as api:
    w.step({p: [Order(u, "move", point=(30.5, 3.5+p*3))] for p, u in us.items()})
    out["advance calls in one tick, 4 seats each owning a gate"] = api.calls["advance"]
out["load"] = os.getloadavg()
print(json.dumps(out, indent=1))
```

<!-- file: prof.py -->
```python
"""cProfile of the pure-Python normal run, cumulative share per function. prof.py team 90"""
import cProfile, pstats, sys, time
from sim import native_check as n
c, s = sys.argv[1], int(sys.argv[2]); g = n.cases()[c]
opt = {} if c in ("choke", "fleet", "mixed") else n.inputs(True)
p = cProfile.Profile(time.process_time); p.runcall(n.run_once, g, 77, False, s, opt)
st = pstats.Stats(p); tot = st.total_tt
for (f, l, name), v in sorted(st.stats.items(), key=lambda i: -i[1][3])[:26]:
    print(f"{v[3]/tot:6.1%} {v[0]:8} {f.rsplit('/',1)[-1]}:{l} {name}")
```
