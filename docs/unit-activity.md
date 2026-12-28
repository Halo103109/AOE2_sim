# 从完整裁判事件核对行军和交战

[工具](../tools/unit_activity.py) · [回归](../tests/test_unit_activity.py) · [经济和实战记录](worker-evidence-188329.md)

全局有伤害时，可能是城镇中心开火，也可能是村民在点杀。即使某种兵射过箭，开火的人也未必是接到行军命令的人。这个离线检查按出场时的席位、类型和单人事件顺序核对。只输出分组统计，不返回单位编号、坐标、对象关系或脚本内容。

## 使用

在仓库根目录执行。事件文件为从开局起逐行保存的完整 `World.events`，每行一个 JSON 对象。另输入同一场对局的汇总文件。不要将普通画面回放或 `.points` 当作事件文件。

```sh
python -B -E -S -m tools.unit_activity events.jsonl done.json
python -B -E -S -m tools.unit_activity events.jsonl done.json --from-tick 1800 --until-tick 2400
python -B -E -S -m unittest discover -s tests -p test_unit_activity.py
```

第二条按 `1800 <= event.tick < 2400` 筛选。窗口内每个人的第一条移动从头计。若比较在两个世界时刻之间调用 `step` 产生的事件，还需考虑 [World.step](../sim/world.py) 会先处理命令，再把时钟加一、处理战斗。因此，按事件的时间戳筛选与按推进前后的事件数组切片在边界上可能不同。

## 输入校验

- 接受 [#132](https://github.com/Halo103109/AOE2_sim/pull/132) 的 `sim.research.worker_windows.v1` 完整裁判汇总。要求从第 0 拍开始、账本与状态核对成功、状态为胜负已定、和局、超时或达到观察时限。
- 也可用本机未标定的完整诊断汇总，包含 `tick`、整数 `events`、`order_hash`、`ledger.ok` 和 `ledger.state_ok`。它不带 `schema` 或 `from_tick`，`calibrated` 须为假。两个入口均要求 `training_eligible` 为假。不要为通过检查改写另一局的汇总。
- 两种格式都按顺序将每个事件的 `bytes.fromhex(sim.rules.digest(event))` 加入同一个 SHA-256，和汇总中的顺序摘要及总数核对。即使只查一段，也要读取完整事件流。摘要用于检查同一份记录的完整性，不能证明输入来源，也不重新计算账本。
- 重复 JSON 键、摘要或数量不符、时间倒退、参与统计的正编号没有出场记录、接单席位与出生席位不同等情况会拒绝。窗口内同人同拍的多次姿态设置或多次被接受的移动不做猜测。输入检查失败时退出码为 1，不输出部分统计。

## 阅读结果

按 `by_spawn[席位][出生类型]` 读取。只有在窗口中出现相应命令、发射或伤害的组才会列出。

|字段|含义|
|---|---|
|`orders.move`|被接受的普通移动命令条数。进攻移动、巡逻和点杀各自计数。拒绝、重复尝试和姿态设置不算移动|
|`move_same_tick_stance`|该人的移动与同拍实际姿态记录配对，记录在移动之前或之后均可。没有姿态事件记为 `unobserved`，不推断为主动、禁止或沿用上拍|
|`movers`|至少接到一次普通移动命令的不同单位数|
|`movers_also_firing`|窗口内既收到过移动命令、也曾出手的人数，不限先后|
|`movers_firing_later`|先接到移动命令，之后同一个人在窗口内至少出手一次的人数。允许中间换任务，不主张移动导致开火|
|`firing_units`、`fire_events`|按出手者去重的人数和 `fire` 事件数。一次多弹发射仍只计一次|
|`damaging_units`、`positive_damage_events`、`damage`|至少造成一次正值伤害的不同来源数、正值事件数和实际伤害之和。多次命中分别累计。零伤害不计入命中|

类型按出场时确定，不推测升级时刻。弹体在来源单位死亡后命中时，仍能归到原来源。伤害不筛选阵营，可能含范围友伤。发射可以早于观察窗口，伤害也可能晚于窗口。非正编号来源单列在 `nonpositive_actors`，不混入普通单位。出生类型与是否移动无法单独证明军队身份，分析时要区分村民、驻军建筑与楼外军人。

导出的统计仅供赛后裁判使用，不得给席位决策、战争迷雾面板或训练流水线提供输入。它不更改任何模拟行为。
