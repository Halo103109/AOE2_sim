# 逐席命令频率、反应延迟与执行回执测量

[实现](cadence.py) · [测试](tests/test_cadence.py) · [会话](session/README.md)

`sim/cadence.py` 提供可选的逐席策略包装器 `CadencePolicy` 和真实轨迹统计函数 `measure_trace`，用于在不动共享时间轴、模拟内核或其他控制器的前提下，测算降低命令频率、加入反应延迟与突发窗口限制对操作和实际执行的影响。仅使用 Python 3.11+ 标准库与已有 `sim`，可随 `sim/` 单独复制。

默认配置 `UNLIMITED`（`CadenceConfig()`）处于禁用状态，完全透明透传原始策略输出，不改变训练期行为与轨迹摘要。

## 快速使用

### 1. 搭配 `run()` 与 `measure_trace()`

```python
from sim import match
from sim.cadence import CadenceConfig, UNLIMITED, measure_trace, wrap_controllers
from sim.run import run

cfg = match.Match(teams=(1, 2), strategies=("rush", "balanced"), limit_s=90, hz=2, interval=1.0)
limit = CadenceConfig(
    min_decision_interval_s=2.0,
    reaction_delay_s=0.5,
    burst_limit=4,
    burst_window_s=5.0,
    orders_per_minute=18,
    order_ttl_s=3.0,
)
w, bots = match.setup(cfg, seed=77, trace=True)
wrapped = wrap_controllers(bots, {1: limit, 2: UNLIMITED})
run(w, wrapped, interval=cfg.interval)

print(wrapped[1].report(duration_ticks=w.tick))
print(measure_trace(w.events, hz=w.hz, duration_ticks=w.tick, burst_window_s=5.0))
```

### 2. 搭配 `Session`

两种接入方式均可使用，均支持 `Session.fork()` 与失败步回滚（`CadencePolicy` 及其内部策略完整支持 `deepcopy`，无全局可变状态）：

```python
from sim import match
from sim.cadence import CadenceConfig, CadencePolicy, measure_trace
from sim.session import Session

cfg = match.Match(teams=(1, 1, 2), strategies=("rush", "balanced", "boom"), limit_s=45, hz=2, interval=1.5)
limit = CadenceConfig(reaction_delay_s=0.5, burst_limit=4, burst_window_s=5.0, orders_per_minute=18)

# 方式 A：作为 Session 外部策略传入（支持 fork，事后用 measure_trace 统计）
_, bots = match.setup(cfg, seed=77, trace=False)
game = Session.match(cfg, manual=(), policies={1: CadencePolicy(bots[1], limit)}, seed=77)
child = game.fork()  # 队列、窗口计数与内层策略状态完全隔离

# 方式 B：手动席循环中调用，并回传 Session.receipts(seat) 获取精确引擎回执
_, bots2 = match.setup(cfg, seed=77, trace=False)
cad = CadencePolicy(bots2[1], limit)
manual_game = Session.match(cfg, manual=[1], seed=77)
while not manual_game.done:
    orders = cad(manual_game.observe(1))
    manual_game.step({1: orders})
    cad.record_receipts(manual_game.receipts(1), view=manual_game.observe(1))

stats = cad.report(duration_ticks=manual_game.tick)
trace_stats = measure_trace(
    manual_game.referee_events(), hz=manual_game.hz, duration_ticks=manual_game.tick, burst_window_s=5.0
)
```

## 配置参数与计量单位

所有时间与频率均严格基于 `View.tick` 与 `View.hz` 计算，不读取系统墙钟时间。非零秒数按 `max(1, ceil(seconds * hz - 1e-10))` 换算为整数模拟拍，与 `World.ticks()` 一致。

| 参数 | 类型与单位 | 说明 |
|---|---|---|
| `enabled` | `bool \| None` | 默认 `None`：未设任何限制时为 `False`（透明禁用），设置任意限制后自动为 `True`；显式 `False` 可保留配置值并一键停用 |
| `min_decision_interval_s` | `float`（游戏秒） | 两次调用内层 `callback(View)` 的最小间隔；间隔内不调用内层策略，但已到期的延迟队列指令仍正常派发 |
| `reaction_delay_s` | `float`（游戏秒） | 新指令入队后需等待的反应延迟拍数，`due_tick = enqueued_tick + delay_ticks` |
| `burst_limit` / `burst_window_s` | `int`（有效命令数）/ `float`（游戏秒） | 必须成对设置；任意滚动半开窗口 `(t - W, t]` 内最多派发 `burst_limit` 条有效命令 |
| `orders_per_minute` | `int \| None`（有效命令 / 60 游戏秒） | 任意滚动 60 游戏秒窗口 `(t - 60*hz, t]` 内的最大有效命令数；采用精确滚动窗口而非令牌桶，不会出现 `OPM + burst` 瞬时超额 |
| `order_ttl_s` | `float \| None`（游戏秒） | 自入队拍起的最长存活时长，不得短于 `reaction_delay_s`；超过 `expires_tick` 的排队指令自动过期丢弃 |
| `overflow` | `"drop" \| "defer"` | 超出突发或每分钟窗口时的处理：`"drop"` 立即丢弃并计入 `rate_limited_orders`，`"defer"` 留在队列中等待窗口空出或过期 |

`report()` 与 `measure_trace()` 输出中均附带 `units` 字典：`time` 为 `game_seconds`，`rate` 为 `orders_per_game_minute`，`tick` 为 `simulation_ticks`。

## 口径区分与队列安全

- **可选 World 模块指令支持**：
  - 不限频禁用模式（`UNLIMITED` / `enabled=False`）对基础 `View` 与挂接系统后的 `SystemsView` 均保持完全透明透传。
  - 启用模式下，按公开 `View.modules` 动态开放已挂接模块的指令集合（直接复用 `sim.systems` 中各模块 `VERBS`）：`endgame`（`resign`）、`exchange`（`buy / sell / tribute / trade`）、`relations`（8 条外交指令与 4 条 `gate_*`）、`construction`（`repair / cancel_build / rally / cancel_job`）、`objectives`（`take_relic / store_relic / drop_relic`）、`battlefield`（`heal`）；`harvest` 不新增动词（沿用 `gather / renew`）。未挂接对应模块的新动词按 `unknown_verb` 丢弃。
  - 寻址与格式统一经 `sim.session.orders.prepare` 校验，并按当前公开 `View` 过滤已失效或失去目标的延迟指令（如单位死亡/进驻、地基已竣工、队列下标失效、商站或治疗目标离开视野、目标席位已淘汰、圣物已离地或不可知、投降已待生效、超过 `order_ttl_s`）；其余游戏规则（如价格与资源、市场/工兵/治疗者/圣物搬运资格、非伙伴、锁定队伍、无邀约等）交由模拟内核拒单并如实回执。
- **去重不冒充有效操作**：对持续类命令（基础 `idle / guard / move / assault / attack / gather / finish / board` 与系统 `repair / trade / heal / take_relic / store_relic / drop_relic`），若单位当前 `View.own[i].order` 或延迟队列中已有相同指令，记入 `duplicate_orders` / `accepted_duplicate_orders`，不计入 `effective_orders`、`accepted_orders`、`started_orders` 或有效 OPM，也不会重置排队中指令的到期拍。可排队命令（`train / research / cancel / cancel_job / buy / sell / tribute`）支持按拍顺序排队派发而不互相覆盖。
- **命令冲突隔离**：同一决策批内对同一单位给出多条指令记入 `conflict_orders`；启用模式下由包装器直接拦截，不污染同批其他单位、其他席位或延迟队列。跨拍同时到期的可排队指令（如连续 `train` 或连续 `buy`）按拍错开派发，不触发引擎 `conflict`。
- **接受 / 拒绝 / 已实际开工分报**：
  - `accepted_orders`：引擎受理的非重复有效命令数。
  - `rejected_orders` 与 `rejected_by_reason`：引擎拒单数及原因（如 `resources`、`conflict`、`not_partner`、`teams_locked`、`cannot_heal`）。
  - `started_orders`（已实际开工）：仅在有确凿依据时计入——基础即时命令（`train / research / cancel / build / renew / unload`）以入队/放基/重播/取消/卸载确认；系统原子命令（`buy / sell / tribute / rally / cancel_build / cancel_job`）在收到引擎接受回执（或 `measure_trace` 对应事件）时确认；拍末提交型命令（`resign`、外交与城门）在引擎受理且实际提交生效后确认（若发出单位当拍阵亡或被撤回打断，则计入 `accepted_not_started_orders`）；持续类命令（含 `repair / trade / heal / take_relic / store_relic / drop_relic`）以移动、状态推进、治疗/修理/装卸/搬运/交存确认。
- **延迟队列清理与信息边界**：每次仅依据当前席位 `View` 检查队列，支持主动取消（`cancel_pending(actor=...)`）、新指令覆盖取消（`superseded`）、超时过期（`expired`）以及单位死亡/进驻、敌方或伙伴目标离开视野、资源枯竭、建筑已完工、圣物不可取等非法指令丢弃。不读取 `World`、裁判真相或未公开敌情，目标走出视野与在迷雾中阵亡表现完全一致（均为 `target_not_visible`）。
- **单席绑定**：单个 `CadencePolicy` 实例在首次收到 `View` 时绑定 `seat` 与 `hz`，后续混入不同席位、不同 `hz` 或非递增拍号会抛出 `ValueError`。多席位（含非连续 ID）、不同 `hz` 世界各自独立实例化即可。

## 局限与说明

- 本模块只衡量离线模拟中的命令频率、延迟与回执，不涉及真实游戏进程或实机胜率。
- 在纯 `View` 观测模式下（未调用 `record_receipts`），若单位在指令派发后、下一次观察前即阵亡，或命令属于无法仅凭公开 `View` 无歧义反推受理结果的系统指令（如 `buy / sell / tribute / rally / cancel_build / cancel_job / resign`、外交与城门，以及当拍即中断的持续系统命令），包装器不做无依据推断，相关条目计入 `unresolved_orders`；需要逐拍精确回执与提交统计时请使用 `Session.receipts()` 或 `measure_trace(w.events, ...)`。
- 在 `Session.step` 单步跨越超过 `offer_s` / `truce_s` 时，纯靠步末 `View.relations` 可能无法区分“当拍未提交”与“已提交后在步内自然过期”，此类场景请以 `measure_trace(w.events, ...)` 统计逐拍提交事件。
- 在 `measure_trace()` 中，若农民派发 `gather` 时已紧贴资源点且在终局前既未移动也未完成一次 `delivery` / `depleted`，或工兵派发 `repair` 时已紧贴目标且在终局前既未移动也未完成最终 `repaired`，`World.events` 本身不记录单拍采集/修理增量，此时 `started_orders` 不会提前计入（而在 `CadencePolicy` 的 `View` 跟踪中可通过 `cargo` / 目标 `hp` 变化观察到）。
- `measure_trace()` 未传入 `rules` 时不假设初始产出的移动单位/建筑默认指令；传入 `rules` 后可额外识别第 0 拍重复下达初始 `idle` / `guard` 的冗余指令。

## 离线验证

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_cadence*.py'
```
