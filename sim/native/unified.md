# 统一启用与核对六组原生模块

[入口](unified.py) · [对照工具](unified_check.py) · [测试](../tests/test_native_unified.py) · [基础 ABI](abi.md)

一个动态库包含六组模块，每组有自己的开关、版本号和回退规则。默认全部使用 Python，Python 也是唯一的对照标准。

| 名称 | 单独的开关 | 内容 |
|---|---|---|
| `core` | [`use_native`](binding.md) | 视野、寻路、直线检查、同拍移动 |
| `command` | [`use_commands`](command.md) | 命令校验、排序、资源预约和回执 |
| `combat` | [`use_combat`](combat.md) | 伤害、弹体和范围伤害结算 |
| `research` | [`use_research`](research.md) | 文明与科技数值、研究准入、单位升级 |
| `economy` | [`use_economy`](economy.md) | 账目、采集、施工、维修和贸易计算 |
| `ai` | [`use_native_ai`](ai.md) | PER+XS 寄存器规则、内置控制器的三个查询 |

```python
from sim.native.unified import provenance, use_modules

with use_modules("/abs/libaoes_native.so", ("command", "combat")) as kit:
    world.step(intents)
    print(kit.report())
print(provenance("/abs/libaoes_native.so"))
```

不写模块名时启用全部六组。这个入口只是嵌套各自的开关，不改变任何模块的行为。

`report()` 对每组给出：

- `backend`：实际执行者。只有真正进入过动态库才是 `rust`，仅仅启用仍为 `python`。
- `calls`：进入各原生函数的次数。
- `completed`：完成的原生工作，单位由各模块定义。
- `fallback`：留给 Python 的工作，按原因分类。

`provenance()` 给出库的 SHA-256、大小、`rustc` 版本、源码标识、各组版本号、平台，以及当前检出的 commit 和 tree。`library.problems` 为空，表示库报告的源码标识与当前检出的 Rust 源码一致，标识的算法见 [`aoes_build`](abi.md#aoes_build)。库内没有记录 commit，所以只有此项为空且 `dirty` 为 `false` 时，才能把库与 commit 对应起来。

## 模块之间的重叠

`command` 与 `research` 都实现了研究准入。两者同时启用时，由命令内核在本批账本中裁决研究命令，`research.admit` 只处理命令模块交回 Python 的那些。两份实现按相同顺序给出相同理由，核对工具逐拍比较。科技完成、数值叠加和单位升级始终由 `research` 处理。

## 核对

```sh
python -m sim.native.unified_check /abs/libaoes_native.so --output unified.json
SIM_NATIVE_LIBRARY=/abs/libaoes_native.so python -m unittest sim.tests.test_native_unified
```

每个场景先用 Python 运行，再分别启用单个模块和全部模块。每拍比较单位、弹体、事件、回执、各席观察、账目、随机状态、观察器数据和世界校验和。半程各复制一次，交换引擎后继续。

| 场景 | 内容 |
|---|---|
| `deadline` | 两座建筑在同一拍被摧毁，另一席的研究和训练恰好在这一拍到期。死亡建筑的已付任务计入损失，不产生科技和单位。存活建筑的已付弓兵改为升级后的兵种，保留原价和剩余时间。含高低地、偏弹和范围伤害 |
| `mixed` | PER+XS 脚本对内置控制器，双方开局带兵，由 Studio 的 `Battle` 驱动。另比较页面画面和完整恢复点 |
| `herd` | 牲畜离开共享视野。旧位置可见且已空，新位置不可见 |
| `harvest`、`building`、`trade` | 采集与耗尽、施工与维修、买卖与贡品 |

以下任何一项都会使检查失败，退出码为 1：

- 任何一拍有差异。
- 场景应触发的原生函数没有被调用，或模块没有完成任何工作。
- 运行全部场景后，仍有原生函数从未被调用。
- 场景没有出现它要检验的现象。
- 库不是由当前检出的 Rust 源码构建的。

场景都很短，只证明这些情形下结果一致，不证明整局一致，也不说明速度。`--scene`、`--engine` 可缩小范围，此时不检查“从未调用”。`--jobs` 是同时运行的进程数，默认 2。
