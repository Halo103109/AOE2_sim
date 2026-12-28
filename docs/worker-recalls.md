# 村民接到回城命令后有没有真正进楼

`tools/worker_recalls.py` 是离线核对工具。它读取完整的裁判事件和同一次观察的汇总，不导入 AI，不启动对局，不输出单位、矿点编号、路径或坐标。输出固定保留 `role=referee`、`calibrated=false`、`training_eligible=false`。不能把裁判看到的矿点余量或分析结果交给席位策略。

## 输入和运行

使用从第零拍开始记录的 `sim.research.worker_windows.v1` 观察，以及同一局按产生顺序保存的全部 `World.events`。每条事件以一个 UTF-8 JSON 对象占一行。文件名可自定，下面从第 7200 拍开始统计。输入中的时间单位是模拟拍。每秒 2 拍时第 7200 拍为第 60 分钟。

```sh
python -m tools.worker_recalls events.jsonl done.json --from-tick 7200 --until-tick 10800
python -m tools.worker_recalls events.jsonl done.json --resource wood --from-tick 7200
python -m unittest tests.test_worker_recalls
```

观察格式来自 [#132](https://github.com/Halo103109/AOE2_sim/pull/132) 的研究工具。只有汇总或分窗统计时，不能还原逐人的下令顺序。若已在离线观察程序中，可以调用 `analyze(world.events, summary, from_tick=7200)`。不要将 Studio 的可见视角记录或只包含恢复后尾段的日志当作全局事件。

`--resource` 默认合计金矿和石矿，指定 `gold`、`stone` 或 `wood` 后只追踪该种资源。`gathers` 始终为全部村民采集命令数，方便检查分母。各次调用的 `gathers` 不要叠加。

工具先检查汇总来自第零拍、记录模式为裁判、没有脚本执行错误、两项账本检查均成功。它逐条计算 `sim.rules.digest`，将每个摘要对应的字节依次输入 SHA-256，与汇总中的 `events`、`event_count` 核对。哪怕只统计中间一段，也检查文件的全部事件。摘要能检出误配和遗漏，不能证明原始记录的来源。任一项不符合就退出，不打印部分统计。

## 读数

派工与召回只统计在区间内开始的命令链。实际进驻和满员另按事件发生时刻计数。起点包含在内，终点排除在外。未指定终点时包含最后一拍。起点前已经出现的村民和矿点枯竭事件作为背景，起点前的派工不带进窗口。同一拍内以记录顺序为准。

|字段|含义|
|---|---|
|`gathers`|村民获准采集的总次数|
|`after_depletion`、`workers`|派往此前出现过 `harvest_depleted` 的所选资源点的次数与去重人数。农田和牲畜控制命令不进入此项|
|`next_event`|上述派工后第一道有效任务、交货、死亡或移除、其他进出、截至观察结束仍无结果。各项之和为 `after_depletion`|
|`recalled`|上述采集命令之后，交货前的下一道有效任务是进驻。独立的设置变更和被拒命令不替换任务|
|`outcomes.entered`|有同一名村民进入指定载体的 `boarded` 事件。载体可能是建筑或运输船|
| `outcomes.full` | 同一名村民执行进驻时收到指定载体的 `full`。这次进驻已结束。后来被叫停、改派或交货都不再归入这次请求 |
|`outcomes.stopped`、`replaced`、`lost`、`pending`|进驻前依次指接到停止、任务被替换、死亡或移除、统计结束仍无结果。与进驻成功数、满员数相加等于 `recalled`|
|`arrivals.entered`、`arrivals.full`、`arrivals.workers_full`|区间内所有村民实际进驻次数、因满员进不去的次数、遇到满员的不同村民数。按事件发生时刻统计，含起点前下达的任务，与资源过滤无关。不能同 `outcomes` 相加|
|`sent_again`|未进驻就被叫停，下一道有效任务仍指向同一资源点，中间没有交货|
|`recalled_with_delivery`|进驻请求尚未结束时交货，或进入后同一拍紧接着交货。每次请求最多计一次，货物可能来自其他地方|

进驻命令被接受时可能还有空位。后来执行时才报满员，和发令时就被拒绝属于两个阶段。本工具不把拒单算作满员。`full` 也可能是运输船在移动前就已满，不能据此判断村民走到了岸边。

资源枯竭由裁判记录。不能由此推断该席位得知资源已耗尽、是哪条脚本下令、村民已经走到了目的地，或应当取消手动命令。无枯竭事件的地图不会据此推算空矿。可结合[工人观察记录](worker-shelter-188329.md)复查个案。
