# Rust 六模块运行接线与同场测速验收报告（#122）

基于 `main` `32b8d0437435b2fc720e4bf3ef7954bd5ddc893d`，接续 PR #81/#89（`sim/native/unified.py`）。未重写六个 Rust 模块，未修改物理、寻路、战斗、经济或 AI 决策规则，未修改冻结的正式训练研究、生产默认值、现有数据、已接受的野生动物返修或游戏数据库。

## 改动范围与兼容性

- **共享运行层**：新增 [`sim/native/runtime.py`](../sim/native/runtime.py)（`parse_modules` / `parse_preset` / `inspect_library` / `NativeScope` / `NativeHost` / `diff_reports` / `merge_reports`）。严格校验受信任本地绝对路径、文件可读性、ABI 与所选模块版本、当前检出 Rust 源码标识（`aoes_build`）以及启动后文件漂移/缺失；显式同时设置全部六个 `ContextVar`（启用项绑定句柄、未启用项强制置 `None`），防止跨线程、跨局或跨后端混用；所有公开报告、日志、API 与回放均不含本机库路径。
- **无界面入口**：
  - [`sim/__main__.py`](../sim/__main__.py)（`match` / `arena` / `scenario`）、[`sim/armies.py`](../sim/armies.py)、[`sim/session/__main__.py`](../sim/session/__main__.py)（`new` / `step` / `show` / `replay` / `verify`）及 [`sim/studio/diagnose.py`](../sim/studio/diagnose.py) 增加 `--native-library` 与 `--native-modules`；默认仍纯 Python，不传入时输出格式不变。会话文件保持后端无关且不写入库路径。
  - [`sim/batch.py`](../sim/batch.py) 保留 PR #81 原有 `--native-library`（`core` 路径与 `summary.native` / `summary.native_calls` 兼容）；新增 `--native-modules`（及 `run_batch(..., native_modules=...)`），主进程先核验路径、模块与源码版本，再仅传递路径、模块元组与期望摘要到 `spawn` worker，单 worker 装载一次，逐局隔离六个上下文变量，输出按 worker、按局与全局汇总的 `summary.native_modules`，`--verify` 在干净 `Context` 中运行纯 Python 基线。
- **Studio 服务端与界面**：
  - [`sim/studio/__main__.py`](../sim/studio/__main__.py)、[`sim/studio/room.py`](../sim/studio/room.py)、[`sim/studio/battle.py`](../sim/studio/battle.py)、[`sim/studio/server.py`](../sim/studio/server.py)、[`.env.example`](../.env.example)：支持启动期 `--native-library` / `--native-modules` / `--native-preset`（可重复）/ `--no-native` 及本机 `.env` 对应项，默认仍纯 Python；启动前校验失败即退出（退出码 2），不静默假装开启成功。每场对局绑定不可变 `NativeScope`，在 `asyncio.to_thread` 每次执行、`tick`/`decision`/`edit`/`save`/`branch` 期间显式激活；切换视角、暂停、回放或重连不改动后端；实时分支默认继承原对局后端；网页/API/场景/回放禁止传入动态库路径、未批准模块组合或下载执行库文件；旧版无 `backend` 字段的回放继续兼容打开与分支。
  - [`studio/src/`](../studio/src/) 与重新构建的 [`sim/studio/static/studio.js`](../sim/studio/static/studio.js) / [`studio.css`](../sim/studio/static/studio.css) / [`notices.txt`](../sim/studio/static/notices.txt)：配置界面在具备已核验源码匹配库时展示管理员预设选择器，无库或校验异常时不展示 Rust 选择并明示原因；观战面板展示实际启用/调用过的模块、调用/完成/回退计数、Python 回退或未使用原因及库源码匹配状态，并纳入运行诊断导出。
- **同场测速与逐拍校验入口**：新增 [`sim/native/bench.py`](../sim/native/bench.py)（公开场景 `per_xs`、`skirmish`、`battle`、`economy_tech`，支持 `headless`、`studio`、`studio-fast`），分离逐拍校验（每拍世界/事件/订单与回执校验和及 Studio 中途恢复点）与干净计时（墙钟、CPU、进程 RSS 峰值、独立 `tracemalloc` Python 堆峰值、单拍耗时与整局吞吐），并将 Studio 画面帧数与模拟拍速分开报告，不作未经测量的速度承诺。

## 本机（VPS）验证结果

本 VPS 环境：Linux x86_64，Python 3.12.3，Node v20.20.2（离线复用已有 npm 缓存），**未安装 Rust 工具链（无 `cargo` / `rustc`），未安装 `aiohttp`，无本地 Build 188329 转换档与无头浏览器**。严格按要求不伪造真库，也不将软件测试当作性能提升证明。

| 检查项 | 命令 | 结果 |
|---|---|---|
| 新增六模块接线/安全/回放/分支/多 worker/测速测试 | `python3 -B -m unittest -v sim.tests.test_native_runtime` | **14 通过，3 跳过**（3 项 `SIM_NATIVE_LIBRARY` 真库用例因无 Rust 工具链跳过） |
| 既有原生/批处理/会话/可移植回归 | `python3 -B -m unittest sim.tests.test_native_* sim.tests.test_batch* sim.tests.test_session* tests.test_sim_portable tests.test_session_compatibility tests.test_rl_training_eligibility tests.test_host_long_window_diagnostics` | **全部通过**（含 PR #81/#89 全部非真库检查，真库用例按环境条件跳过） |
| 独立打包与解压运行校验 | `python3 -B -m unittest tests.test_sim_bundle` | **通过**（所有新增 `sim/native/*.py` 纳入跟踪后完整通过） |
| Studio 与野生动物回归 | `python3 -B -m unittest sim.tests.test_studio_parity.Portable sim.tests.test_studio_pace sim.tests.test_studio_branch sim.tests.test_studio_diagnose sim.tests.test_studio_activity sim.tests.test_studio_repertoire sim.tests.test_wildlife_studio` | **101 项运行（90 通过，11 因无 `aiohttp`/真档跳过），0 失败** |
| Studio 前端 TypeScript 检查、构建与单测 | `cd studio && npm run build && PYTHON=python3 npm test` | **80 / 80 通过**（含新增 `tests/backend.test.mjs`） |
| 同场测速纯 Python 短基线 | `python3 -B -m sim.native.bench --scenes per_xs,skirmish,battle,economy_tech --modes headless,studio,studio-fast --ticks 20 --warmup 0 --repeats 1` | **4 场景 × 3 模式全部通过，`headless == studio == studio-fast` 逐拍世界/事件/订单校验和完全一致** |

### 明确未在本 VPS 执行的项目（需在具备 Rust 工具链与完整依赖的另行安全环境完成）

1. **真实 Rust 动态库编译与真库运行验证**：本 VPS 无 `cargo`/`rustc`，因此未执行 `cargo test`、`cargo build --release`、真实 `.so`/`.dll` 下的单组/组合/全开逐拍对照、多 worker 真库批处理、Studio 真库短片以及真实同场长局测速。
2. **Studio HTTP/WebSocket 实服务与浏览器端到端检查**：本 VPS 未安装 `aiohttp` 与 Chromium，因此未执行 `test_studio_http`、`test_studio_standin`、`test_studio_film`（导入 `sim.studio.server`）及 Playwright 浏览器测试。
3. **Windows 包与真实 Build 188329 联合转换档部署验证**：由 Dot 在独立安全环境完成。

## 可复用真库验证与测速命令（供 Dot 环境执行）

在具备 Rust 工具链（及可选 `aiohttp`）的独立安全环境中，于仓库根目录执行：

```sh
# 1. 编译并自检当前源码对应的 Rust 动态库（Windows 生成 sim/native/target/release/aoes_native.dll）
cargo test --offline --manifest-path sim/native/Cargo.toml
cargo build --offline --release --manifest-path sim/native/Cargo.toml

# 设 LIB 为刚编译出的动态库绝对路径，例如：
# Linux:   export LIB="$(pwd)/sim/native/target/release/libaoes_native.so"
# Windows: $LIB = (Resolve-Path sim/native/target/release/aoes_native.dll).Path

# 2. PR #81/#89 原有真库核对 + 本单新增真库运行/多 worker/Studio 回归
SIM_NATIVE_LIBRARY="$LIB" python -B -m unittest -v \
  sim.tests.test_native_unified \
  sim.tests.test_native_runtime \
  sim.tests.test_studio_film

python -B -m sim.native.unified_check "$LIB" --output data/native-unified.json

# 3. 无界面常规局、会话、多 worker 批处理对照（逐局比对纯 Python）
python -B -m sim match --seed 72 --seconds 120 --native-library "$LIB" --native-modules all --stdout-only
python -B -m sim.batch --workers 2 --repeats 1 --verify --native-library "$LIB" --native-modules all --output data/batch-rust-all.json
python -B -m sim.batch --workers 2 --repeats 1 --verify --native-library "$LIB" --native-modules core,combat --output data/batch-rust-core-combat.json

# 4. 同场 Python vs Rust 单组与组合测速（无界面 / Studio 流畅 / Studio 尽快模拟）
python -B -m sim.native.bench \
  --native-library "$LIB" \
  --configs python,core,command,combat,research,economy,ai,core+combat,core+command+combat+research+ai,all \
  --scenes per_xs,skirmish,battle,economy_tech \
  --modes headless,studio,studio-fast \
  --warmup 1 --repeats 3 --require-executed \
  --output data/native-bench.json

# 5. Studio 显式管理员预设启动（默认仍为 Python，界面仅可选白名单预设）
python -B -m sim.studio --no-browser \
  --native-library "$LIB" \
  --native-preset core --native-preset core+combat --native-preset all
```
