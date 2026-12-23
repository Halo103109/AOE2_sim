# 脚本回调耗时

`sim.per.host_cost.measure(factory, *, end_tick)` 对一局无人值守的 `ScriptMatch` 正常推进一次，返回可直接写成 JSON 的汇总。它只用标准库，供裁判诊断，结果恒为 `training_eligible=False`。

```python
from sim.match import Match
from sim.per.host_cost import measure
from sim.per.host_match import Package, ScriptMatch
from sim.per.sources import MappingSource

source = MappingSource({"demo.per": b"(defrule (true) => (train villager) (disable-self))"})
package = Package(source, "demo.per")
result = measure(lambda: ScriptMatch(Match(), {1: package, 2: package}), end_tick=120)
```

`factory` 不带参数，返回 tick 0 的新对局，不能有人工席。测量在其分叉上进行，工厂返回的对象保持原样。

| 字段 | 含义 |
| --- | --- |
| `status`、`error` | `completed` 或 `failed`。失败时 `error` 只有异常类名 |
| `wall_ns` | `run(end_tick)` 的端到端墙钟，含每步深拷贝、世界推进与摘要。不含构造、分叉和最终汇总 |
| `done`、`final` | 对局是否结束，以及终态的 tick、状态和胜者。超时也算结束，状态为 `timeout` |
| `input_digest`、`session_digest` | 输入与终态会话摘要，不含计时 |
| `seats[席位].scans`、`scan_ns`、`scan_max_ns` | 已提交的 PER 扫描次数，回调墙钟的总和与最大值 |
| `seats[席位].manager_passes`、`manager_ns`、`manager_max_ns` | 两次扫描之间的辅助派工，单独计算 |
| `seats[席位].discarded_scans`、`discarded_manager_passes` | 失败那一步中已计时但未提交的回调，正常为 0 |
| `seats[席位].steps`、`xs_calls`、`defeated`、`machine_digest` | 已提交的指令步数、XS 调用数、是否已退役和机器摘要 |

- 回调耗时包含扫描内部的寄存器副本和策略统计，不包含会话的整局深拷贝与世界推进。因其他席扫描而触发的空回调不计入。
- 参数无效或工厂出错时直接抛出异常。运行中出错时返回 `failed`，次数与摘要对应最后提交的一步，耗时还包含被丢弃的回调。
- 只测一次，受机器负载影响。不测内存。
