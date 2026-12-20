# 陆战攻坚场景库：破墙通路、攻城器与驻军防御

本目录提供两个面向离线模拟核验的合成场景（`sim.scenario.v1` + 内置标准规则与 `construction` 子系统），用于检验具体命令的物理通行、寻路重算、施工状态、驻军射击与资源核账后果。

- [破墙与修复场景](examples/breach_wall.json)：`2v1`（席位 `3`、`8` 同属第 `1` 队，对抗席位 `14`），检验冲车破墙、骑兵受阻与寻路重算、守方多人修理守墙、单人修理延缓破口与重筑封口。
- [前置城镇中心场景](examples/breach_forward_tc.json)：`1v1`（席位 `5` 对抗席位 `12`），检验前置城镇中心带工施工与撤工停滞、取消退款与弃建被拆、完工后不进驻与不同人数进驻的火力对照。
- [离线验证测试](tests/test_breach_cases.py)：覆盖上述全部对照、相对路径独立启动、接管、回滚换令、存读一致与 `economy.audit` 核账。

## 场景概要

| 场景文件 | 地图与编组 | 初始订单与可干预点 | 核心可观后果 |
| --- | --- | --- | --- |
| [breach_wall.json](examples/breach_wall.json) | `22×9` 岩壁通道，5 格石墙封口；席位 `3`（冲车）+ 席位 `8`（骑士）对席位 `14`（5 段墙、3 村民、20 石料） | 冲车攻击中段墙，骑士向墙东移动；第 1 秒受损后可接管席位 `14` 下达 `repair` 或于破口后 `build` 重封 | 未修时约 `35.25s` 破墙并重算路径抵达东侧；3 名村民修理可维持墙体不破并扣减石料；被墙阻挡期间骑士不得越过 `x=10` |
| [breach_forward_tc.json](examples/breach_forward_tc.json) | `32×18` 平原；席位 `5`（4 村民、350 木 150 石）对席位 `12`（2 民兵位于射程与视野内） | `v1` 开局在 `(15, 9)` 下前置城镇中心地基（实扣 275 木 100 石）；后续可增派 `finish`、撤工 `idle`、`cancel_build` 或完工后 `board`/`unload` | 4 名村民约 `75s` 完工且人口上限 `+5`；撤工后敌方视野 `building_workers` 清空、施工停滞且 `board` 被拒；不进驻开火为 `0`，进驻 `1` 人与 `4` 人箭数与杀伤逐级上升 |

## 可复现启动与接管步骤

在仓库根目录或独立复制的 `sim/` 上一级目录运行以下命令（仅需 Python 3.11+ 标准库）：

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_breach*.py' -q
```

也可以进入 `sim/` 目录，用相对路径直接通过 `Session.scenario` 启动、手动接管、存读核验并回滚换令：

```python
from pathlib import Path
from sim import Order
from sim.economy import audit
from sim.session import Session

# 在 sim/ 内使用相对路径；若在 sim/ 上一级目录运行，改为 "sim/examples/breach_wall.json"
game = Session.scenario("examples/breach_wall.json")
game.step({3: [], 8: [], 14: []}, ticks=4)          # 推进 1 秒，中段墙受损至 775 HP
game.control(manual=[14])                            # 仅接管守方席位 14，3 与 8 保持现令

wall_c = next(u for u in game.observe(14).own if u.kind == "wall" and u.pos == (10.5, 4.5))
masons = [u for u in game.observe(14).own if u.kind == "villager"]
game.step({14: [Order(m.id, "repair", wall_c.id) for m in masons]}, ticks=40)
game.step({14: []}, ticks=140)                       # 推进至 46 秒：墙体保住、石料减少、骑士仍受阻

sig = game.save(Path("wall-check.json"))
again = Session.load("wall-check.json", expected=sig)
assert again.checksum == game.checksum and again.frame(14) == game.frame(14)

# 回滚到第 1 轮（下达修理前）并换令为不修：墙体被撞破，骑士重新寻路穿过缺口
alt = Session.load("wall-check.json", expected=sig, at=1)
alt.step({14: []}, ticks=180)
audit(alt._world)
```

前置城镇中心对照可用相同方式加载 `examples/breach_forward_tc.json`，对 `Session.fork()` 分支分别下达：
- 撤工：`{5: [Order(v1.id, "idle")], 12: []}`，可继续对地基执行 `cancel_build` 核验退款或令席位 `12` 拆除地基；
- 带工：`{5: [Order(v.id, "finish", tc.id) for v in vills[1:]], 12: []}`，推进 `80s` 完工后再分叉对比 `0` 人、`1` 人与 `4` 人 `board` 的开火与战损。

## 说明与局限

- 仅使用内置 `reference.json` 中的通用陆战单位与建筑，同时兼容 `standard.json` 扩展规则，无需修改内核或新增控制器。
- 修理、多人施工递减与取消退款依赖 `sim.scenario.v1` 顶层配置的 `systems: {"construction": {}}`；该模块采用确定性研究参数（如首工修理速率 `12.5 HP/s`、总修理费率 `0.5`），未针对实机文明特例或决定版数值做校准。
- 城门通行权限尚未接入内核寻路层，故破墙场景以 `wall` 阻断与摧毁/重筑验证通行重算；城镇中心驻军射箭沿用内核 `shots + capacity_used // 2` 近似模型。
- 全部断言只检验给定命令下的通行、施工、火力与资源守恒结果，不以策略胜负作验收，也不代表实机胜率。
