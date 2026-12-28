# 真实脚本在 Python 和本机 Rust 库中的两段对照

2026-12-27 · [总报告](README.md) · [城镇中心的 22 支箭](Flight.md) · [村民实际交付](Delivery.md)

**已实测通过，限下列两个窗口。** 在现有 `sim/native/unified.py` 用 `use_modules` 选择六组模块。引猪窗口的原生战斗在第 330 拍报告不支持野生动物，再从同一点建立新副本，允许战斗回到 Python 后结果一致。交付窗口无需开启战斗回退。两组的命令与脚本仍有运行在 Python 的部分。

两段均用本机真实 Immortal v0.10f，`live-v1` DAT 188329 和演示动物，不能用于训练。极限不列颠第一席对中等内置法兰克，开阔地，间距 36，每拍 0.5 游戏秒。D 和送存组合使用各自版本和回放。两段都从归档的精确点出发，不互换引擎或保存文件。

[另一段无动物的六模块复验](TargetDeposit.md)从 3456 拍推进至 3584 拍，核对 11 笔近身交存。下文的两个窗口保持原配置。

## 逐拍与抽样核对

|场景|起止拍|事件|双方命令|完整状态抽查|关键行为|
|---|---|---|---|---|---|
|D，种子 17|320 → 416|354|75|17|城镇中心 22 支箭，12 支命中，10 支脱靶。第一席交 43 食、20 木。|
|送存组合，种子 10|7168 → 7296|2113|690|8|第 7244 拍下单，第 7292 拍交付 17。第一席共交 19 食。|

- 逐拍对比 `World.event` 及 `World.issue`，包括两席命令内容、顺序、回执和序号。完整点另比世界、外部脚本状态、资源采集、库存与账本摘要，执行 `sim.economy.audit`。两段世界拒单均为 0。
- 终点世界摘要分别为 `7e699af6c5b3a7043995f6bf2a69fb080b9bafddbf4ed9e40386f9b3c216154b` 和 `c2336ce5747dce9836423d4a5c170c97758ddb7a18fc0f19b13a384fc513484a`。
- 原生战斗默认遇到不支持的目标时停止。第一段出现 `native combat does not cover wildlife`，失败副本不再推进。重新读原始配对状态后设置 `combat_fallback=True`。第二段保留默认设置。第 2 段记录到 187 次发射与 192 次落点，窗口首尾可能存在飞行中的箭。这里只检查逐拍一致性，不计算命中率。

## 实际进入模块的记录

使用已有 Windows x86-64 MSVC Release 库，版本 0.1.1，ABI 1，源码标识 `a00c85af01c394e8`。库的 SHA-256 为 `a17c5c22225365bbf118566cccbc8352be6c9bef77b79e7141eca769518b288c`。构建清单和库摘要相符，两处分支的 `Cargo.toml` 和 Rust 源文件共 17 份，统一换行后与构建输入逐份相同。没有重编译或变更原生模块。

以下为包含完整抽查的运行里 `kit.report()` 各模块 `calls` 的和。模块可能按批或按对象记录，抽查也会调用模块。不能用这些数字推算全原生覆盖率或速度。

|模块|引猪窗口|送存窗口|仍走 Python 的部分|
|---|---|---|---|
|核心|267|1625|两段都有 `straight_short`|
|命令|67|90|两段都有集结和出驻，前段还有动物相关的攻击、进驻和移动|
|战斗|8|141|前段 `wildlife` 回退计数 18，后段为 0|
|科技|51|64|两段均未记录回退|
|经济|2300|596|两段均未记录回退|
|AI|73967|731284|两段均包括服务循环、短指令段及需要宿主解释的操作|

18 是回退报告计数，不能直接换算成箭数。这次用的是 Python 内部接口，未改动 [#124](https://github.com/Halo103109/AOE2_sim/issues/124) 的 Studio 和命令行接入。画面帧率、长局加速和正式训练的完整兼容性均未验收。

## 可重做的短检查

按[弹道复验命令](Flight.md)从第 0 拍开局。另将进程环境变量 `SIM_NATIVE_LIBRARY` 指向已核对来源的本机库绝对路径。保持 `b.advance(320)` 与其后获取城镇中心编号的语句，将原示例的 `w.trace = True` 和 `b.advance(96)` 两行换为下段。保留后面的账本和落点检查。

```python
from sim.native.unified import MODULES, use_modules, provenance
library = Path(os.environ["SIM_NATIVE_LIBRARY"])
lib = provenance(library)["library"]
assert not lib["problems"] and lib["source"] == lib["expected_source"]
w.trace = True
with use_modules(library, MODULES, combat_fallback=True) as kit:
    b.advance(96)
    report = kit.report()
print({k:sum(row["calls"].values()) for k,row in report.items()})
print("combat", report["combat"]["fallback"])
print("world", w.checksum())
```

已冷启动复跑。战斗回退计数为 18，七轮结果和终点世界摘要与配对复验相同。短命令没有中间抽查，经济模块记录 2264 次调用。两种测法的调用数不应直接比较。
