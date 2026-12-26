# 常规开局的四组行为对照

对应[路线图](../ROADMAP.md)的 C01、C02、D01。在源码目录运行[诊断工具](../tools/behavior_matrix.py)。本机需有已核验的 `live-v1` 父目录。只读取转换档，结果按默认设置输出到终端。

```powershell
python -E -B -m tools.behavior_matrix --profiles data/profiles
python -E -B -m tools.behavior_matrix --profiles data/profiles --output data/behavior-once.json
```

省略 `--profiles` 时沿用 Studio 的查找规则。`--output` 只创建新文件。退出码 0 表示复现了对照缺陷且预期的单项实验通过，1 表示对照未达到预期，2 表示参数、文件或输入核验失败。报告的 `checks` 列出逐项结果，`wood_changes` 列出相对旧版的工人轨迹和交付变化。即使所有检查通过，也可能有跨配置行为差异。

## 2026-12-26 本机复验

使用 [d0f79ed](https://github.com/Halo103109/AOE2_sim/tree/d0f79edb1260892ba3c6e02f9aebb8b6e8eefcdc) 引擎和 Build 188329 规则构造定向地图。每组从同一份已核验的常规开局独立派生。寻路组只加 `systems.navigation = {}`，采集组只加 `economy.gather_access = {}`，组合组同时增加这两项。

| 研究配置 | 骑士寻路次数，原图 → 加房 | 最大轨迹偏移（格） | 封闭树林入库 | 缺口入库 | 开放树林入库 | 开放树林交付 + 携带（木） |
|---|---|---|---|---|---|---|
| `baseline` | 12 → 48 | 2.356 | 0 | 9 | 14 | 140 + 3 |
| `navigation` | 12 → 12 | 0 | 0 | 9 | 13 | 130 + 13 |
| `gather_access` | 12 → 48 | 2.356 | 10 | 9 | 14 | 140 + 3 |
| `combined` | 12 → 12 | 0 | 10 | 9 | 13 | 130 + 13 |

- 骑士场景用 40×40 地图、种子 1、4 Hz。12 名骑士绕墙，分别观察 160 拍。加房组在第 9、13、17 拍开始前于远处放置房屋，原档第 9 拍起出现轨迹差异。
- 树林场景用 48×30 地图、黑暗时代、三名村民、内置 balanced 策略、2 Hz、第一席默认朝向。先走一拍建立视野，从第 1 拍开始观察 600 拍。近点不可达时，启用采集检查的两组都从远处采到 109 木，其中交付 100，携带 9。
- 开放树林场景中，侦察兵在第 20 拍看见敌方远处房屋，导航组和对照组的村民位置从第 21 拍起不同。第 14 次交付分别发生在第 603、601 拍，正好跨过观察边界。再看 1 秒，两组都已交付 140 木。让敌屋在第 1 拍已知的补充对照 `known` 中，两组 300 秒内的交付顺序和时刻一致，村民位置在第 442 拍仍出现差异。
- 控制导航配置不变后，采集检查在缺口、开放和预先侦察三种场景都保持原轨迹与交付。更改导航会影响行为，不能据此替换冻结研究的机制配置。

## 外部脚本和恢复

[研究接口](../tools/behavior_profile.py)只供离线诊断。下面的脚本使用本机已登记的 Immortal，路径按本机注册表位置调整。

```python
from pathlib import Path
from sim import converted
from sim.studio.packages import registry
from tools.behavior_profile import build_research, freeze_research, restore_research

pair = converted.load("match", Path("data/profiles"))
scripts = registry(Path("data/profiles/local-ai/registry.json"), *converted.script_catalog(pair))
config = dict(mode="match", seed=771, limit_s=5400,
              seats=[dict(ai="immortal", civ="franks", difficulty="extreme") for _ in (1, 2)])

def fresh():
    return build_research(config, pair, variant="combined", scripts=scripts, trace=True)

battle = fresh()
battle.advance(40)
fork = restore_research(freeze_research(battle), fresh())
battle.advance(80)
fork.advance(80)
assert not battle.error and not fork.error and battle.world.tick == fork.world.tick == 120
assert freeze_research(battle) == freeze_research(fork)
```

- 输入由常规场景和已核验的档案组成。正式配置字段不能覆盖机制。研究接口拒绝竞技场和野生动物开局。独立关键字 `independent_rally=True` 仅用于集结点命令实验，派生到 `systems.construction`，写入身份及恢复点绑定，不参与上述四组矩阵。
- `battle.identity` 包含规则、基线开局、实际开局、场景、脚本输入和程序版本摘要。对照组也带有研究标记和 `training_eligible=False`。只把可公开的统计写入报告，保留私有档案和脚本在本机。
- 开局创建世界时就打开完整跟踪。固定双 Immortal v0.10f、法兰克、极限、种子 771 时，第 0 拍已有 10 条生成和 2 条牲畜控制事件。四档运行到第 120 拍，均记录 246 条事件，逐组核对第 40 拍分支与原局的世界、脚本、事件、订单计数和资源审计。基线的世界与脚本状态也与相同参数的 Studio 一致。只覆盖前 60 游戏秒。
- 恢复点仅用于同版本、同输入、可信的本地诊断，不能交给 Studio 的回放或 `.points` 入口。关闭 `trace` 会改变诊断身份，无法进行完整事件审计。保留旧版本的转换档和运行程序，禁止将任何研究局用于正式采集。

## 回归入口

```powershell
python -E -B -m unittest discover -s tests -p test_behavior_profile.py -v
```

[测试](../tests/test_behavior_profile.py)用公开替身检查篡改、串档、回执与脚本调用。显式设置环境变量 `AOE2_PROFILE_DIR` 后另跑真档矩阵。再设置 `AOE2_STUDIO_AI` 指向包含 `immortal` 键的本地注册表可运行真实脚本复测。缺少这些输入时会列出跳过项。当前结果尚未与原版游戏实机比对。
