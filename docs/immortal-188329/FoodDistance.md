# 食物到存放点的距离是否漏算农田

2026-12-27 · [总报告](README.md) · [长局恢复点](RepairRuns.md) · [有粮与空田](DryFarms.md)

**P1　已复现读数缺口，定向测试通过。第一席种子 10 的读数差异没有进入实际决策。** 本机独立分支 `codex/immortal-food-distance-188329`，修订 `9b18263`，父修订 `df83e84`。新选项 `script_food_farm_distance` 默认关闭。未合入其他试验。

## 观察到的数值

[社区脚本参考](https://github.com/airef/airef.github.io/blob/master/js/commands.js#L11907-L11911)把农田计入食物与存放点之间的距离，找不到合适的资源时使用 −1。该说明不足以核验同构建客户端的舍入、中心或边缘、方位和记忆规则。本机采用宿主原有的中心坐标与 `rounded`，没有依据去调整这些参数。

- 使用只开维修的原局。第 8192 拍，第一席确认 28 块完工田中仍有七块有粮。242 号田的坐标为 (2.5, 8.5)，存放点为 (2, 12)，按现有距离规则应返回 4。原宿主对食、木、金、石给出的距离依次为 −1、−1、4、3。
- 原因在 `sim/per/host_facts.py` 的 `fact_value`。事实编号 12、资源参数 0 的候选集合显式去掉了所有农田。实验在这里用 `_with_current_farms` 补查本席已完工的田，只接受本拍能见、资源类型与来源对应且存量大于零的节点。只有更近或原来缺值时才改变结果。
- 变更不增加可派遣的采集点，不更改选田、猎物和木材规则。第 9736 拍建田逻辑里比较的是木材距离，参数为 1，不能用这个补丁放过那条条件。
- `sim/per/host_controller.py` 要求选项是布尔值。`sim/per/host_snapshot.py` 只在开启时扩展绑定。实际改变读数才记 `resource:food-farm-distance`。严格模式拒绝近似，未知食物原有的狩猎告警仍保留。

## 脚本实际问过哪些问题

先从父版本 44 个精确点分别恢复，在复制的控制器上核对查询。只有 0、256、512、768 拍那四次抽查读到食物距离，共 10 次，PC6380、6754、8981 的比较结果相同。每一项都是不大于 6 的检查。抽查不能证明整局没有其他调用。

再从零运行同一修订，在控制器正常执行期间记录每次实际读取。另在独立副本上按指定时刻主动问食、木、金、石四项。副本不下发世界命令，结果与真实脚本调用分开统计。使用本机真实 `live-v1` DAT 188329 和 Immortal v0.10f，极限不列颠第一席对中等内置法兰克，种子 10、开阔地、间距 36、关闭动物，保留维修、近似和采集辅助，其他试验关闭。时限 5400 游戏秒，每秒两拍。

- 每组真实脚本在 427 个不同的拍里共询问 966 次食物距离。其中 275 次已有一块或更多本拍有粮农田。首次为第 0 拍 PC6380，最后为 852 拍 PC8981。此后至 10800 拍都没有发起食物距离查询。
- PC6380、6754、8981 分别调用 427、402、137 次。两组各有 160 次返回 2、155 次返回 3、651 次返回 4。每次都核对了原候选距离、农田候选距离和实际返回值，966 次中能改变结果的为 0。木材、金、石距离分别读取 31574、21608、27476 次，另有参数 5 的距离读取 5400 次。
- 两局均在 1330、2700、5048 拍完成封建、城堡、帝王升级，最后一次交粮在 9660 拍，累计交粮 12039。终局均为超时，第一席 61 名村民全部空闲，命令 21920 条、拒单为 0。与旧版只开维修的结果相同。

|独立副本主动查询的拍|关闭时的食物距离|开启时的食物距离|
|---|---|---|
|0 / 768 / 1024 / 2304|3|3|
|4096|−1|3|
|7168 / 7680 / 8192 / 9216|−1|4|
|9728|−1|−1|

十个时点里有五个读数改变，均晚于脚本最后一次实际询问。两种设置下，副本主动查询的木、金、石距离全部一致。

## 法兰克第二席确实读到不同的值

换种子 11，极限法兰克第二席对中等内置不列颠，关闭维修，时限 2700 游戏秒。两组均关闭动物。保留脚本近似和采集辅助。只改变食物距离读数开关。

- 426 个扫描拍共 957 次实际询问。271 次询问时有可见且有粮的己方田。从 730 拍到 850 拍，共 61 个扫描拍、117 次读数从 4 变为 3。另 840 次相同。读数不同的所有查询都在 512 至 1024 拍的独立恢复段内。
- 主动抽查的 14 个时点中，768、1024、1280、1536、2816 拍的 4 变为 3，3072、3840、4096、5120 拍的 43 变为 3。后期抽查的距离差异虽大，脚本最后一次实际询问在 850 拍。这些副本使用当前席位的观察信息，未改变主局。抽查的木、金、石读数全部一致。

|脚本位置|实际调用|4 变成 3 的次数|首次至末次改变拍|
|---|---|---|---|
|PC6380|426|61|730 至 850|
|PC6754|401|36|730 至 800|
|PC8981|130|20|732 至 846|

另从两局第 0 拍的配套档分别恢复到 1024 拍，同时记录 `Services.fact_value` 和 `sim/per/host_vm.py` 中 `Frame.test` 的调用。957 次都与整局原始记录逐项匹配。脚本三个位置的实际条件全部是距离不大于 6，两组各 957 次都成立。117 次有数值变化，改变真假结果的为 0。

### 为什么 AI 摘要不同

逐拍核对 54224 个世界事件和 7339 条双方命令及回执，分歧为零。两局 48 个共同抽查点的世界、资源账、采集和库存都相同，其中 44 个点的 AI 摘要不同。前四个点为 0、120、256、512 拍，从 768 拍起的抽查点摘要均不同。

从两局分别恢复 512 和 5376 拍，拆开 `sim/per/host_restart.py` 中 `machine_digest` 纳入的 20 项并重算完整摘要。512、730 拍仍相同。在 731、732、768、850、851、852、1024、5376、5400 拍的差异都只有累计近似集合新增的 `resource:food-farm-distance`。目标、战略数、计时器、记忆、随机状态、脚本轨迹和 XS 数据在这些点一致。第 730 拍的扫描首报 PC6380。控制器的 `first_approximation` 只保留当次扫描，完局时该键已经不存在。历史检查应同时看 `state.approximations` 和逐拍日志。

两局第 1294 和 3710 拍进入封建和城堡，都未进入帝王，结束为超时未决。法兰克发出 5235 条命令，世界拒单 0。交回食物、木材、黄金和石料各 8684、5210、1825、843，最后一笔交粮在第 5400 拍。两局的终局世界摘要同为 `fdb6ec139b5984328d7e7ba23ecd6a022b1859c46a73e583030240bd997b00df`。同旧版本关闭近身交存的对照也核对 27 个共同抽查点，含 AI 摘要均一致。完整冻结档仍区分版本和开关。

两组各有 109 个配对完整点，最后一个在 5376 拍。同进程从 4864 拍重算至 5400 拍，各自的 18361 个事件和 2532 条命令及回执匹配。另起进程在 4 倍速下重算 512 至 1024 拍，暂停继续后 362 次实际食物查询、886 个事件和 171 条命令及回执均与本组选项原局一致。交叉配置被拒绝。

## 不列颠第一席的回归和恢复

`sim/tests/test_host_food_distance.py` 包含读值和直接比较、存量耗尽、缺少记录、错误类型、陈旧记录、可见性、外方农田、最近资源、严格模式和保存绑定。修复前测到三处断言失败。修复后包括这些用例的 200 项回归通过。

- 旧版只维修对关闭修正、同一代码关闭对开启，两次对照都逐拍匹配 87887 个世界事件、24638 条双方命令及回执。分别抽查 67、77 个共同状态点，世界、AI、采集、库存和资源账都匹配。完整冻结摘要保留版本和选项绑定。终局世界摘要均为 `e9996ebc3c3b55934703080b5b5d72637121500acc62cb8d4d867dfd02d39a8a`。
- 两局同进程从第 10240 拍分支重算到第 10800 拍，各 2558 个事件、1119 条命令及回执与连续局一致。每局配对归档含 44 个可恢复完整点。末点为 10752 拍。
- 两局各从 512、7936 拍独立恢复，以 4 倍速分别推进到 1024、8448 拍。每次均核对暂停再继续、实际查询序列、主动抽查读数、状态和账本。早段各 368 次实际食物查询、916 个事件和 171 条双方命令。晚段各 0 次实际食物查询、3583 个事件和 1246 条双方命令。调反选项恢复均拒绝。

## 最小复现

在上述本地修订准备好[合法转换档和注册表](Default.md)。先运行 `python -B -m unittest -v sim.tests.test_host_food_distance`。下面将 `IMMORTAL_DISTANCE` 分别设为 `0`、`1`，统计实际查询。两个席位分别开关该选项，共四次运行到 32 拍检查入口，均记录到 38 次食物距离读取。完整结果另由带回放、恢复和收支检查的运行核对。复验第二席时把 `IMMORTAL_SEAT` 设为 `2`。会同时换种子、文明、时限、维修设置和匹配的脚本展开摘要。

```powershell
$env:IMMORTAL_DISTANCE='1'
$env:IMMORTAL_SEAT='1'
@'
import os
from pathlib import Path
from sim import converted
from sim.economy import audit
from sim.studio.battle import Battle
from sim.studio.packages import registry
from sim.studio.scenes import build

p = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
bots = registry(Path(os.environ["IMMORTAL_REGISTRY"]), *converted.script_catalog(p))
assert bots["immortal"].approximate and bots["immortal"].gather
cfg = dict(mode="match", seed=10, terrain="open", spacing=36, limit_s=5400,
           wildlife=False, reverse=False,
           seats=[dict(ai="immortal", civ="britons", difficulty="extreme"),
                  dict(ai="builtin", civ="franks", difficulty="moderate")])
from sim.studio.packages import LocalAI
enabled = os.environ.get("IMMORTAL_DISTANCE","0")
assert enabled in ("0", "1")
seat = int(os.environ.get("IMMORTAL_SEAT", "1"))
assert seat in (1, 2)
digest = "f745fc813cc75b5456625103e289485137f087525ce3ed37814d9e67548e6af2"
if seat == 2:
    cfg.update(seed=11,limit_s=2700,
               seats=[dict(ai="builtin", civ="britons", difficulty="moderate"),
                      dict(ai="immortal", civ="franks", difficulty="extreme")])
    digest = "683918f6d45dae5a4550bb269e6029a5b55509872ebf3db931150d2c5c276a11"

class Trial(LocalAI):
    def bind(self, cfg, owner, difficulty, rules, **kw):
        kw["book"] = dict(kw["book"], script_farm_handoff=False,
                          script_building_repair=(seat==1), script_food_farm_distance=enabled=="1")
        return super().bind(cfg, owner, difficulty, rules, **kw)

bots["immortal"] = Trial(**vars(bots["immortal"]))
b = Battle(build(cfg, p, scripts=bots))
w, ai = b.world, b.s.controllers[seat]
assert w.rules.fingerprint == converted.LIVE and w.hz == 2
assert ai.script.digest == digest
book = ai.support.book
assert not any(book.get(k) for k in ("script_idle_drop","script_farm_counts","script_gaia_focus"))
assert book["script_food_farm_distance"] is (enabled=="1")
assert book["script_building_repair"] is (seat==1)
from sim.per.host_services import Services
from collections import Counter

prior = Services.fact_value
observed = []
def watch(self,f,owner,key,param):
    value = prior(self,f,owner,key,param)
    if self.view.owner == owner == seat and key == 12 and param == 0:
        observed.append((self.view.tick,f.pc,value))
    return value

Services.fact_value = watch
try:
    b.advance(cfg["limit_s"] * w.hz)
    assert not b.error
    audit(w)
finally:
    Services.fact_value = prior
print(len(observed), Counter(q[1] for q in observed), observed[:1], observed[-1:])
print('resource:food-farm-distance' in ai.state.approximations)
print(w.tick,w.players[seat].totals.get("delivered"),b.orders[seat],b.failed[seat])
print(w.checksum(),w.outcome)
'@ | python -B -E -X utf8 -u -
```

**无法验证**　没有同版本游戏客户端的距离读数记录。以上结果只涉及模拟器，不能用来认定决定版等价或开放正式训练。
