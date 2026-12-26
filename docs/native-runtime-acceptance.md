# Rust 六模块完整整合返修验收报告（#124，接续 #122 / PR #123）

基于 `main` `a2e45e717ccbda57a089f9a446df5828d2d937c5`（含已验 PR #121 野生动物选择与开局一致性），接续 PR #81/#89（`sim/native/unified.py`）与 #122 / PR #123（候选 `d82a5f784ae83310f2b760544ef78a6a712c3fec`）。未重写六个 Rust 模块，未修改物理、寻路、战斗、经济或 AI 决策规则，未修改冻结的正式训练研究、生产默认值、现有数据、已验野生动物逻辑或游戏数据库。

## 改动范围与返修项（#124）

1. **真实三方合并冲突与前端统一重构**：
   - 独立三方合并 [`sim/__main__.py`](../sim/__main__.py)、[`sim/session/__main__.py`](../sim/session/__main__.py)、[`sim/studio/diagnose.py`](../sim/studio/diagnose.py)、[`sim/studio/server.py`](../sim/studio/server.py)、[`studio/src/forms.tsx`](../studio/src/forms.tsx)、[`studio/src/model.ts`](../studio/src/model.ts) 与重构后的 [`sim/studio/static/studio.js`](../sim/studio/static/studio.js)（及 `studio.css`），并复核 [`sim/batch.py`](../sim/batch.py)、[`sim/studio/__main__.py`](../sim/studio/__main__.py)、[`studio/src/Rail.tsx`](../studio/src/Rail.tsx) 与 [`docs/studio.md`](studio.md)。完整保留 PR #121 的版本化野生动物模式（`converted` / `release_only` / `illustrative`）、核验状态及旧存档绑定，以及 PR #123 的六模块 Rust 启动、预设白名单与后端切换逻辑。
2. **同场测速独立 Python 参考与最终状态一致性校验（[`sim/native/bench.py`](../sim/native/bench.py)）**：
   - 每个 `(scene, mode)` 先在 `NativeScope.python(...)` 中建立独立纯 Python 参考，不再受 `--configs core,python` 等配置顺序影响，也不依赖 `"python"` 是否排在候选之前；所有配置完成后统一计算 `vs_python` 加速比。
   - 关闭逐拍验证（`--no-verify-ticks`）时仍跨后端比较最终 `world`、`events`、`orders`、`receipts` 校验和、终止拍数（`ticks`）、结果（`outcome`）以及所有计时重复样本，而不仅仅比较同配置内部重复运行。
   - 新增 `compare_parity(...)` 与 `_overall_parity_status(...)`：缺少 Python 参考、逐拍轨迹截断/非连续/终局不一致、伪造非法终局结构（如 `win` 无赢家、`draw`/`timeout` 带赢家）、已知 `requested_ticks` 下发生超时短跑/越界/无终局截断，或未实际执行比较时绝不标 `exact_match=True` / `parity_ok=True`（保留合法团队胜利、自然早胜/早平如 202 拍早胜、恰到时限与 `--no-verify-ticks` 仅终态校验）；明确披露独立验证轮与各计时轮各自核验的字段（计时轮核验 `ticks`/`outcome`/`world`/`events`，不挂接 `World.issue` 因而如实标示 `orders`/`receipts` 未在计时轮挂接）；报告与摘要明确区分 `per_tick_match`（`[PER-TICK OK]`）、`final_state_match`（`[FINAL-STATE OK]`）、`unverified`（`[UNVERIFIED]`）与 `mismatch`（`[MISMATCH]`）。
   - 对短测进程 CPU/墙钟时间低于有效阈值（`< 1e-6s`，含 Windows `0.0s` 粒度及四舍五入至 `1e-6` 的亚微秒样本）或零分子/零分母情形，派生吞吐指标与 `compute_vs_python` 严格遵守两端原始 `wall_valid`/`cpu_valid` 字段并返回 `null` 及原因（保留无有效性字段旧结构兼容），顶层汇总 `cpu_timing_valid` 与 `cpu_insufficient_runs`，摘要打印 `n/a` 与说明，不再用 `1e-9` 下限外推。
   - 新增确定性负例测试：可控后端差异（`world` / `receipts` / `events` / `outcome`+`ticks`）、`repeats=1`、逆序 `--configs core,python`、关闭 `--no-verify-ticks`、共同截断/断档轨迹、计时轮缺失或回执差异、零分母/零分子 CPU 时间及场景模块适用边界均稳定检出。
3. **CLI 参数缩写禁用与本地库路径完整脱敏（[`sim/armies.py`](../sim/armies.py) 及相关 CLI/Runtime）**：
   - 对全部接受 `--native-library` 的 CLI 解析器及其子命令解析器启用 `allow_abbrev=False`（`sim.armies`、`sim`、`sim.session`、`sim.batch`、`sim.studio`、`sim.studio.diagnose`、`sim.native.bench`），直接拒绝 `--native-lib` / `--native-lib=...` / `--native-l=...` 等缩写形式（退出码 2）。
   - `sim/armies.py` 通过 `_public_argv(...)` 从已解析的非敏感参数重建公开 `argv`，确保 `--native-library <path>`、`--native-library=<path>`、重复传参、单局与 `--pairs` 扫描模式下的 stdout、`--output` 文件与 `--data-dir` 落盘文件均不暴露本机库路径，同时完整保留 `--native-modules` 与 `native` 模块调用统计。
   - `NativeHost.open_scope(...)` 脱敏包含本机路径的底层加载异常，防止向 Studio API 泄露路径。
4. **Studio 战争迷雾坐席视角隔离（[`sim/studio/room.py`](../sim/studio/room.py)、[`sim/studio/battle.py`](../sim/studio/battle.py)、[`sim/native/runtime.py`](../sim/native/runtime.py)、[`studio/src/`](../studio/src/)）**：
   - `NativeScope.seat_report()` 与 `Battle.backend_report(seat=...)` 在坐席视角（`seat is not None`）仅返回与隐蔽对手行为无关的静态后端配置（`preset`、`label`、`requested`、`enabled`）与已核验库身份（`library`，无路径）及脱敏提示（`scope="seat"`, `statsRedacted=True`），不发送双方全局 `called`、`activeBackend` 或 `command`/`economy`/`ai`/`research`/`combat`/`core` 调用、完成、回退原因与命令类别统计。
   - 全图裁判视角（`seat is None`）与显式保存的离线回放（`summary.backend`）继续展示完整合计。前端 `studio/src/backend.ts`、`BackendPanel.tsx` 与 `playback.ts` 同步实现坐席视角隔离与明确提示。
   - 构造仅改变不可见对手命令的双分支测试，覆盖视角切换、单步/决策、暂停/恢复（`play`/`pulse`/`pause`）、保存、离线回放与实时分叉，证明同席 payload 无新增差异且裁判视角与离线回放可见预期计数。
5. **保留 PR #123 全部有效架构与安全边界**：
   - 保持默认纯 Python、管理员 allowlist、ABI/模块版本/当前检出源码身份核验、启动后漂移/缺失拒绝、六个 `ContextVar` 显式全量隔离、`spawn` 多 worker 隔离、网页/场景/回放禁止传入任意库路径或未批准模块，以及旧版无 `backend` 回放的完整兼容。

## 本机（VPS）验证结果

本 VPS 环境：Linux x86_64，Python 3.12.3，Node v20.20.2（复用已有共享依赖/缓存），**未安装 Rust 工具链（无 `cargo` / `rustc`），未安装 `aiohttp`，无本地 Build 188329 转换档与无头浏览器**。严格按要求不伪造真库，也不将模拟/软件测试宣称为真实 Rust 执行或性能证明。

| 检查项 | 命令 | 结果 |
|---|---|---|
| 六模块接线/合并/bench 负例/零 CPU 处理/轨迹与终局核验/环境隔离/路径脱敏/迷雾坐席隔离 | `AOE2_PROFILE_DIR=/tmp/simulated-host-profile-124 AOE2_WILDLIFE_DIR=/tmp/simulated-host-wildlife-124 python3 -B -m unittest -v sim.tests.test_native_runtime` | **23 项运行：19 通过，4 跳过**（4 项 `SIM_NATIVE_LIBRARY` 真库用例因无 Rust 工具链跳过），0 失败 |
| 打包/主线新合入单测/批处理/既有原生统一核对（本轮复测） | `python3 -B -m unittest tests.test_sim_bundle sim.tests.test_gather_moves sim.tests.test_batch_native sim.tests.test_native_unified` | **62 项运行：54 通过，8 跳过**（真库条件跳过），0 失败 |
| 既有原生模块与独立打包校验 | `python3 -B -m unittest tests.test_sim_bundle sim.tests.test_native_binding sim.tests.test_native_evidence sim.tests.test_native_join sim.tests.test_native_profiles sim.tests.test_native_ai sim.tests.test_native_combat sim.tests.test_native_command sim.tests.test_native_economy sim.tests.test_native_research sim.tests.test_native_unified` | **167 项运行：113 通过，54 跳过**（真库条件跳过），0 失败 |
| 军队/批处理/会话/Studio/野生动物核心回归 | `python3 -B -m unittest sim.tests.test_armies sim.tests.test_batch sim.tests.test_batch_modes sim.tests.test_batch_native sim.tests.test_session sim.tests.test_session_replay sim.tests.test_studio_branch sim.tests.test_studio_diagnose sim.tests.test_studio_live sim.tests.test_wildlife sim.tests.test_wildlife_studio tests.test_session_compatibility tests.test_sim_portable` | **162 项运行：147 通过，15 跳过**（因无 `aiohttp`/真库/Build 188329 跳过），0 失败 |
| Studio 前端 TypeScript 检查、重构与单测 | `cd studio && npm run build && npm test` | **81 / 81 通过**（含更新后的 `tests/backend.test.mjs` 与 `tests/animals.test.mjs`） |
| 同场测速纯 Python 短基线（逐拍 + `--no-verify-ticks`） | `python3 -B -m sim.native.bench --scenes per_xs,skirmish,battle,economy_tech --modes headless,studio,studio-fast --ticks 12 --warmup 0 --repeats 1 --no-heap` 及 `--scenes battle --modes headless,studio --ticks 12 --warmup 0 --repeats 1 --no-verify-ticks --no-heap` | **全部通过**，明确分别报告 `parity_status=per_tick_match`（`[PER-TICK OK]`）与 `parity_status=final_state_match`（`[FINAL-STATE OK]`） |

### 明确未在本 VPS 执行的项目（由 Dot 云 / 独立真库环境完成）

1. **真实 Rust 动态库编译与真库运行验证**：本 VPS 无 `cargo`/`rustc`，因此未执行 `cargo test`、`cargo build --release`、真实 `.so`/`.dll` 下的单组/组合/全开逐拍与最终状态对照、多 worker 真库批处理、Studio 真库短片/迷雾隔离以及同场真实性能测量（4 项 `RealLibraryRuntimeTests` 与 54 项既有 `test_native_*` 真库用例均如实跳过）。
2. **Studio HTTP/WebSocket 实服务与浏览器端到端检查**：本 VPS 未安装 `aiohttp` 与无头浏览器，因此未执行依赖 `aiohttp` 的 `test_studio_http` / `test_studio_standin` / `test_studio_film` HTTP 路径及 Playwright 浏览器端到端测试。
3. **真实 Build 188329 联合转换档与版本化野生动物真档验证**：本 VPS 无真实转换档，相关真档检查如实跳过。

## 可复用真库验证与测速命令（供 Dot 环境执行）

在具备 Rust 工具链（及可选 `aiohttp`）的独立安全环境中，于仓库根目录执行：

```sh
# 1. 编译并自检当前源码对应的 Rust 动态库（Windows 生成 sim/native/target/release/aoes_native.dll）
cargo test --offline --manifest-path sim/native/Cargo.toml
cargo build --offline --release --manifest-path sim/native/Cargo.toml

# 设 LIB 为刚编译出的动态库绝对路径，例如：
# Linux:   export LIB="$(pwd)/sim/native/target/release/libaoes_native.so"
# Windows: $LIB = (Resolve-Path sim/native/target/release/aoes_native.dll).Path

# 2. 原有真库核对 + 本单新增真库运行/逆序 --no-verify-ticks/多 worker/Studio 迷雾隔离回归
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
#
# 场景模块适用边界：
# - 全六模块覆盖场景：per_xs、skirmish（均触发 core / command / combat / research / economy / ai）
# - 专项场景（部分模块不适用）：
#   - battle：适用 core / command / combat / research / economy（audit(w) 会在每场结束调用 economy.balanced；armies 控制器不进入原生 ai）
#   - economy_tech：适用 core / command / research / economy / ai（和平开局无交火，不适用 combat）

# 4a. 全六模块覆盖场景 + --require-executed（正常可过，预期退出码 0）
python -B -m sim.native.bench \
  --native-library "$LIB" \
  --configs python,core,command,combat,research,economy,ai,core+combat,core+command+combat+research+ai,all \
  --scenes per_xs,skirmish \
  --modes headless,studio,studio-fast \
  --warmup 1 --repeats 3 --require-executed \
  --output data/native-bench-full6.json

# 4b. 专项场景按各自适用模块 + --require-executed（正常可过，预期退出码 0）
python -B -m sim.native.bench \
  --native-library "$LIB" \
  --configs python,core,command,combat,research,economy,core+combat \
  --scenes battle \
  --modes headless,studio,studio-fast \
  --warmup 1 --repeats 3 --require-executed \
  --output data/native-bench-battle.json

python -B -m sim.native.bench \
  --native-library "$LIB" \
  --configs python,core,command,research,economy,ai \
  --scenes economy_tech \
  --modes headless,studio,studio-fast \
  --warmup 1 --repeats 3 --require-executed \
  --output data/native-bench-economy.json

# 4c. 四场景全组合汇总对照（不加 --require-executed；正常可过，预期退出码 0；
#     报告在 inapplicable_enabled_modules / unused_enabled_modules 如实标示不适用模块）
python -B -m sim.native.bench \
  --native-library "$LIB" \
  --configs python,core,command,combat,research,economy,ai,core+combat,core+command+combat+research+ai,all \
  --scenes per_xs,skirmish,battle,economy_tech \
  --modes headless,studio,studio-fast \
  --warmup 1 --repeats 3 \
  --output data/native-bench-all.json

# 4d. 预期负例：在不适用场景上强制 --require-executed（预期退出码 3：parity_ok=True, executed_ok=False）
#   - battle 上启用 ai/all 且带 --require-executed -> 退出码 3
#   - economy_tech 上启用 combat/all 且带 --require-executed -> 退出码 3
python -B -m sim.native.bench \
  --native-library "$LIB" \
  --configs python,ai,all \
  --scenes battle \
  --modes headless \
  --warmup 0 --repeats 1 --require-executed
# 预期退出码：3（仅验证严格门禁不会把未触发模块静默判通过）

# 5. Studio 显式管理员预设启动（默认仍为 Python，界面仅可选白名单预设）
python -B -m sim.studio --no-browser \
  --native-library "$LIB" \
  --native-preset core --native-preset core+combat --native-preset all
```
