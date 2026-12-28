# 第二头西猯的十支箭为什么全失

2026-12-27 · [总报告](README.md) · [进城、出驻和采肉](ExitSide.md)

**P0　已复现缺陷，原版时序无法验证。** 真实 Immortal 发出了攻击和进驻命令。城镇中心也正常发射。十支箭的准确度检查全部通过，每支预定伤害为 5。西猯在第一轮箭抵达前转身，三轮都没碰到目标。将飞行过程改用连续位置试算，会同时改变第一头和第二头的命中，甚至减少交粮。本次保留原来的默认弹道。

## 复验条件

本地 `6dfd574`，种子 17，极限不列颠第一席对中等内置法兰克，开阔地，间距 36，900 秒时限，每拍 0.5 游戏秒。F、M、T、D 开启，Z 关闭。使用本机 Immortal v0.10f、`live-v1` DAT 188329 和演示动物。仅供诊断，禁止训练。下文负编号为裁判记录中的资源节点，脚本只能看到本席可用的对象句柄。

- 从第 0 拍复算到第 416 拍，核对 39 个中间状态。再从第 320 拍恢复，逐箭核对发射编号、落点、命中或脱靶，核对 13 个后续状态。两次均通过账本审计，416 拍世界摘要为 `7e699af6c5b3a7043995f6bf2a69fb080b9bafddbf4ed9e40386f9b3c216154b`。
- 第一头在第 339 拍、第二头在第 383 拍放弃追击。两次引猪人都已经进城，距动物原位分别约 10.44、8.06 格，均未越过演示的 12.6 格距离限制。触发条件在 `sim/wildlife.py` 的 `_exposed`、`_fight` 和 `_give_up`。动物由攻击切换到返程。
- 第一头另有村民出驻补刀。第二头第 380 拍脚本已经下达城镇中心攻击命令，382 拍两次请求同一人进驻，第一条生效。此次无法用同拍拒绝第二条进驻解释十箭全失。

## 逐轮实测

本场使用 `sim/projectiles.py` 的 `Projectiles`，直线飞行。城镇中心在 (16, 34)，射程 6，弹速 8，间隔 2 秒。没有提前瞄准移动方向。箭的碰撞半径为 0，`sim/hunt_targets.py` 第 38 行起的动物几何使用默认半径 0.25。这里的距离是每个飞行线段到当时动物中心的最短距离，单位为格。命中数按弹道接触计算，目标死亡后同拍后续箭可能不再造成有效伤害。

|猎物|发射拍|支数|飞行拍数|首段最近距离|末段最近距离|接触数|结算拍|
|---|---|---|---|---|---|---|---|
|第一头 −85|330、334、338|每轮 3|0.894451|0|同一段|每轮 3|331、335、339|
|第一头 −85|342|3|1.222696|1.334803|0.181723|3|344|
|第二头 −87|382|2|1.077848|0.311393|0.450000|0|384|
|第二头 −87|386|4|1.415331|2.111309|0.854590|0|388|
|第二头 −87|390|4|1.795484|3.543882|0.900000|0|392|

- 第一头共 12 次接触，城镇中心实际造成 54 点伤害。末轮三支接触中只有两支分别造成 5、4 点有效伤害，不能用接触次数乘 5 当作实际伤害。
- 第二头首轮第一段只差约 0.0614 格才接触。最后不足一拍的部分按当前位置结算时，动物已移动 0.45 格，后两轮偏离更大。第 416 拍仍有 57 生命。没有把隐藏路线、下一位置或未公开的攻击计时给脚本。
- 核对入口为 `sim/projectiles.py` 第 120、136、190、229、264 行附近的瞄准、发射、碰撞、接触和逐拍推进，以及 `sim/hunt_targets.py` 的 `settle`。飞行时间包含不足一拍的尾段。

## 只改接触时间的对照

代码对普通部队按拍内移动轨迹求交。动物在弹道结算后移动，对指定动物按当拍静止位置求交。先在同一条记录上做旁观计算，让动物使用上一拍结算时的位置至本拍位置的线段，并按箭的剩余飞行比例截取。没有改变射速、射程、命中率、脱离条件、动物半径和伤害。22 支箭中，第一头的最后三支由接触变为不接触，第二头的前两支由不接触变为接触，另外十七支不变。

再在本地副本里只对这条接触计算做干预，让后续脚本继续自主处理。以下统计至第 680 拍，交付为各自起点以后的实际增量。另列一个第 365 拍起算的对照，扣去原记录在 320 → 365 拍已经交的食物 10 和木材 10。

|起拍|处理|第一头死亡拍|第二头接触 / 发射|第二头剩余生命|本席食物 / 木材入库|新增世界拒单|
|---|---|---|---|---|---|---|
|320|原处理|344|0 / 10|57|307 / 103|0|
|320|两头均按连续轨迹试算|346|6 / 11|27|222 / 130|0|
|365|原记录同一后段|起拍前已死亡|0 / 10|57|297 / 93|0|
|365|仅在第一头死亡后切换|起拍前已死亡|2 / 10|47|297 / 93|0|

第 320 拍开始的两次试验，第一头入库 87 → 61，装肉 113 → 147。交肉与装肉不能混算。第 365 拍开始的局部对照，第二头虽多中两箭，至窗口末仍未猎杀，也没有新增交粮。第 320 拍开始的两次推演在 344 拍已出现差异，不能把第二头多射的一箭归到同一批固定输入。上述均为诊断进程内的对照，未修改动物、投射物或保存格式。

## 动物数据仍缺什么

本地五份转换文件中，`lookup.json` 的 `inventory_resources` 有 9 项。按[动物清单](Prey-Flight-Species.csv)的 29 个候选编号核对，仅能在这张表直接匹配野猪 48 和鹿 65。表中有速度、射程、爆炸半径等字段，没有动物碰撞半径。不能把 `blast_radius100` 用作接触半径。此结果只说明这张表的覆盖范围。

- 第 46 拍见到西猯，宿主归入 48 和 910，第 88 拍鹿归入 65 和 909。索引的 `speed100` 分别为 80 和 74。演示西猯和野猪的速度为 0.9，鹿为 1.2，鹿靠近惊逃半径为 0。物种映射和不同运动状态都需要额外核对，不直接套用一个速度数值。
- 跟踪 `sim/per/host_objects.py` 第 222、242 行附近的字段读取。0 → 416 拍的狩猎对象查询中，速度字段 13 和射程字段 12 均没有读取，生命字段 10 读取 12 次，资源字段 16 读取 748 次。首个生命读取在第 328 拍 PC9217，返回 57。没有依据认定本次脱靶由脚本读错速度造成。实际运动速度仍会改变位置。
- [客户端取证](Client-Checklist.md)需重点记录引猪人刚进城时动物是否立即转身、第一步发生时刻、箭从何处发出、最后一段飞行时的位置和最后一击。没有同版证据时不提高命中率，也不强制动物在城下等待。

## PC9165 读取的两个攻击字段

[公开的 ObjectData 对照表](https://aoe2control.github.io/enums/#objectdata)把 55 列为下一次攻击，79 列为攻击计数。对照表只确认字段含义。未找到 188329 客户端在动物失去视野后对这两个字段的实机返回记录。

0 → 416 拍各有 90 次西猯读取。宿主给出 −1 和 0，分别为未知和占位值。追查 192 → 416 拍的原配对记录，58 次读取来自非当前可见记录。剩余 32 次分别是空闲 3、追击 21、攻击 6、返回 2。没有把追击或处于攻击状态的扫描次数当成实际攻击次数。

从第 192 拍开始做了两次独立敏感性试验。仅在当前可见、仍存活时改变读数，不借用裁判的冷却计时和隐蔽攻击记录。

|单一改变|影响到的读取|对照结果|
|---|---|---|
|假设下一击已经就绪，将 55 的 −1 换成 0|32 次|34 个后续状态点与原记录一致|
|在可见攻击动作时给 79 返回 1，检查脚本是否区分零和正数|6 次|第 338 拍首次采样到控制器和完整状态摘要不同。世界摘要仍相同|

两次均逐拍对比 PC9140 至 PC9238 范围内经过调度的调用及返回、双方下发命令、回执和事件，至第 416 拍未观察到差异。两组均未新增世界拒单。当前证据不足以将十箭全失归因于这两个字段，或认定这些返回值与原版一致。这些临时读数没有成为宿主的默认行为。

## 本地复现发射与落点

在本地 `6dfd574` 工作树中，用配置好 `AOE2_TEST_PROFILES` 和 `IMMORTAL_REGISTRY` 的 PowerShell 运行。注册项需要允许近似和采集辅助。下例只读取本机数据，不含脚本正文、转换档或本地日志。它重新开局，检查发射和落点，仅按上文启用 F、M、T 和 D，不注入弹道试验。已在相同修订复跑，输出与上表的七轮接触和脱靶一致。

```powershell
@'
import os
from collections import Counter
from pathlib import Path
from sim import converted
from sim.economy import audit
from sim.studio.battle import Battle
from sim.studio.packages import registry
from sim.studio.scenes import build
from sim.tests.test_immortal_hunt_side_live import TowardHunt

class Pair(TowardHunt):
    def bind(self, cfg, owner, difficulty, rules, **kw):
        kw["book"] = dict(kw["book"], script_gaia_focus=True, script_merged_search=True)
        return super().bind(cfg, owner, difficulty, rules, **kw)

p = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
bots = registry(Path(os.environ["IMMORTAL_REGISTRY"]), *converted.script_catalog(p))
assert bots["immortal"].approximate and bots["immortal"].gather
bots["immortal"] = Pair(**vars(bots["immortal"]))
cfg = dict(mode="match", seed=17, terrain="open", spacing=36, limit_s=900,
           wildlife="illustrative",
           seats=[dict(ai="immortal", civ="britons", difficulty="extreme"),
                  dict(ai="builtin", civ="franks", difficulty="moderate")])
b = Battle(build(cfg, p, scripts=bots))
w, ai = b.world, b.s.controllers[1]
assert w.rules.fingerprint == converted.LIVE and not w.livestock.verified
assert ai.script.digest == "f745fc813cc75b5456625103e289485137f087525ce3ed37814d9e67548e6af2"
b.advance(320)
tc = next(u.id for u in w.units.values() if u.owner == 1 and u.kind == "town_center")
w.trace = True
b.advance(96)
assert w.tick == 416 and not b.error
audit(w)
rows = [e for e in w.events if 320 <= e["tick"] < 416 and e["actor"] == tc]
shots = {e["missile"]: e for e in rows if e["event"] == "launch" and e["target"] < 0}
results = {e["missile"]: e for e in rows if e["event"] == "impact" and e["missile"] in shots}
assert shots.keys() == results.keys()
print(Counter((s["tick"], results[i]["tick"], results[i]["result"]) for i, s in shots.items()))
print(Counter((s["target"], s["accurate"]) for s in shots.values()))
'@ | python -B -E -X utf8 -
```

[另见两个真实脚本片段的 Python 与 Rust 逐拍对照](Native.md)。
