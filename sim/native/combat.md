# 原生战斗伤害结算（可选）

[Rust](src/combat.rs) · [适配器](combat.py) · [对照工具](combat_check.py) · [测试](../tests/test_native_combat.py) · [现有绑定](binding.md) · [C ABI v1](abi.md)

默认仍由 Python 结算，Python 也是唯一的对照标准。只有显式传入自己构建的可信动态库，才会改用 Rust。`use_native` 的行为、`api.calls` 的四个键和 C ABI v1 都不变，单独使用它不会启用本模块。

```python
from sim.native.combat import use_combat

with use_combat("/abs/path/to/libaoes_native.so") as kernel:
    world.step()
print(kernel.calls, kernel.work, kernel.fallbacks)
```

两者相互独立，可以嵌套，也可以分别加载不同的库。旧库没有 `aoes_combat_*`，仍可用于 `use_native`，传给 `use_combat` 时会明确报错。一个 `kernel` 只在一个线程中使用。

## 分工

Rust 计算每次伤害、命中对象、先后顺序和扣血后的 HP。适配器先复制本拍冻结的状态，再把结果按原顺序写回：事件走 `World.event`，死亡走 `World.kill`。原生函数出错时，这一拍的结算还没有写入任何内容。

| 调用路径 | 原生函数 | 内容 |
|---|---|---|
| `combat.release` | `aoes_combat_damage` | 成批计算本拍已确认开火的攻防组合 |
| `combat._standard_shots`、`Projectiles.launch` | `aoes_combat_damage`、`aoes_combat_elevate` | 发射时冻结的伤害：成对攻防类别或分组加成、近战与远程护甲、最低 1 点、高低地修正 |
| `Projectiles.launch` 的偏弹 | `aoes_combat_scatter` | 散布落点。两个随机数仍由 Python 的原随机流抽取 |
| `combat.resolve` | `aoes_combat_settle` | 整拍结算，见下 |

`aoes_combat_settle` 一次处理本拍所有生效的攻击：

- 即时攻击和旧式弹体的命中与落空。
- 飞行弹体的 `line`、`ground`、`pierce`：拍内首次接触、拦截、偏弹倍率、穿透去重、落地未命中。
- 范围伤害：三种衰减、两种距离、目标分类、友伤、自伤、最低伤害，以及打空后的地面爆炸。
- 拦截伤害的高低地修正。
- 同拍多次命中同一目标、溢出伤害、同归于尽和死亡顺序。
- `bursts` 各段，包括固定伤害段。

光环和科技改变的是单位当拍的有效属性。每拍按 `World.spec` 的当前值传入，已发射的弹体保留发射时的属性。

## 仍由 Python 计算

- 光环来源和科技效果本身、治疗与回复、索敌、射程判断、精度抽签、提前量、`extension` 延伸、齐射数量、装填时钟、多段计划。
- 死亡之后的人口、经济、驻军、目标和胜负。
- 直接调用 `combat.damage`、`Battlefield.splash`、`Battlefield.adjust_at` 或 `deviation.miss_point` 的外部代码。它们是对照实现，不转发到 Rust。
- `sim match`、`sim.batch`、Studio 页面和现有 `sim.native_check` 没有新增开关。需要时在外层使用 `use_combat`。

## 弹着观察

`Battlefield.arrivals` 默认为 `None`。观察者在一拍之前把它设为列表，这一拍每个带范围伤害配置的攻击在落点处理完后就追加一行：来源、兵种、席位、落点、结果、半径、是否爆炸，弹体另有弹着事件。Python 和 Rust 结算写入相同的行，包括未爆炸、打空后爆炸、直接命中和即时范围攻击。Studio 的 `explosions` 只读这个列表，不替换结算方法，也不从伤害数量推断是否爆炸。

如果有代码替换了某个实例上的结算方法，Rust 无法调用它，因此按 `patched_*` 处理，见下。

## 不支持的输入

默认抛出 `UnsupportedCombat`，`reason` 是固定名称。异常可能发生在 `World.step` 中途，应从先前的快照继续，不要接着用抛错的世界。传 `fallback=True` 时，该次计算改由 Python 完成，并按原因计入 `kernel.fallbacks`。原生函数返回错误时始终抛 `RuntimeError`，不会回退。

| `reason` | 条件 |
|---|---|
| `custom_battlefield`、`custom_projectiles`、`custom_incoming`、`custom_shot`、`custom_spec` | 使用了这些类的子类或其他类型 |
| `patched_battlefield`、`patched_projectiles`、`patched_incoming` | 在这些对象的实例上替换了方法 |
| `custom_elevation` | 启用高低地修正，但地图不是原始 `Grid` |
| `number_range` | 属性整数绝对值超过 2^40，HP 或伤害整数超过 2^53，或数值不是有限的 `int`、`float` |
| `unit_id_range` | 单位编号超出 `uint64` |
| `unknown_owner`、`unconfigured_missile` | 攻击不属于现有席位，或弹体没有配置 |

## 数值一致性

- `6` 与 `6.0` 的事件摘要不同，所以伤害和 HP 都以“数值、是否整数”成对传递。
- `round(x, 9)` 按二进制精确值舍入，恰好一半时取偶。
- Python 3.12 起 `sum()` 对浮点数做补偿求和，3.11 没有。适配器检测当前行为并告知 Rust。
- `x ** 2` 调用数学库的 `pow`，与 `x * x` 偶有末位差别，Rust 照此处理。`hypot` 复用移动内核已有的实现。
- 加载时先用固定样本比较伤害、高低地修正和散布，任何一位不同就拒绝该库。这些调用不计入计数。

## 计数

`kernel.calls` 是四个原生函数实际进入的次数，输出缓冲不足而重试时也计入。`kernel.work` 说明做了多少事：

| 键 | 含义 |
|---|---|
| `pairs`、`reused` | 原生算出的攻防组合数，以及复用这些结果的次数 |
| `shots`、`hits`、`deaths` | 已结算的攻击、扣血和死亡 |
| `idle` | 有弹体在途但本拍无需结算，因此没有原生调用的拍数 |

## 构建与核对

需要 Rust 1.80 或更高版本。PowerShell 写法见 [binding.md](binding.md)，产物位置受 `CARGO_TARGET_DIR` 影响。

```sh
cargo test --offline --manifest-path sim/native/Cargo.toml
cargo build --release --offline --manifest-path sim/native/Cargo.toml
python -E -S -B -m sim.native.combat_check /abs/libaoes_native.so --output combat.json
SIM_NATIVE_LIBRARY=/abs/libaoes_native.so python -m unittest sim.tests.test_native_combat
```

未设置 `SIM_NATIVE_LIBRARY` 时，需要动态库的测试会跳过。

`combat_check` 运行 12 个公开短场景：冲车 2+125（分组加成和成对类别各一）、矛兵对骑兵（同上）、带高低地与友伤的范围伤害（即时和弹体各一）、战斗中完成科技并进出光环、同拍重复目标与同归于尽、穿透混战、多段攻击（即时和弹体各一）、四席混合负载。每个场景都要求对应现象确实发生。

两个世界同步推进。每拍比较单位、弹体、事件、命令回执、各席观察、玩家账目、随机状态和各系统状态，每 10 拍和结束时另比 `World.checksum`。中途分叉后交换引擎继续，再给分叉下达不同命令。会话存档在两种引擎之间互相重开，要求逐字节相同。测试另外比较 PER 对局的状态快照。

快照记录引擎源码摘要。本次新增和修改了 Python 源码，因此旧版本写出的 [PER 状态快照](../../docs/script-host.md)不能在新版本中打开，这是原有规则。同一版本内，快照内容与使用哪种引擎无关。

## 计时

```sh
python -E -S -B -m sim.native.combat_check /abs/libaoes_native.so --repeats 5 --output timing.json
```

计时与核对分开运行，关闭事件记录，两种引擎交替，各有一次预热。`settlement` 只含 `release` 和 `resolve`，包括打包与写回，`total` 是整段推进。`python_over_native` 小于 1 表示该场景中 Rust 更慢。小规模战斗的打包成本可能超过计算本身。软件测试通过不能当作加速证据，性能结论须在独立机器上测量。

## C 接口

约定与 [C ABI v1](abi.md) 相同：长度按元素计，空指针只配长度 0，检查对齐、溢出和输出重叠，出错不写输出，不保留状态，不让 panic 越界。接口另有版本号 `aoes_combat_version() == 1`。

```c
uint32_t aoes_combat_version(void);
int32_t aoes_combat_damage(uint32_t flags, const double *specs, size_t ns, const double *terms, size_t nt,
                           const uint64_t *pairs, size_t np, double *out, size_t no);
int32_t aoes_combat_elevate(double value, uint8_t is_int, const double *rule, size_t nr,
                            const double *heights, size_t nh, size_t width, size_t height,
                            double ox, double oy, double px, double py, double *out, size_t no);
int32_t aoes_combat_scatter(double ox, double oy, double ax, double ay, double spread,
                            double angle, double radial, int32_t facing, double *out, size_t no);
int32_t aoes_combat_settle(uint32_t flags, const double *specs, size_t ns, const double *terms, size_t nt,
                           const double *blasts, size_t nb, const double *groups, size_t ng,
                           const uint64_t *ids, size_t ni, const double *units, size_t nu,
                           const uint8_t *allies, size_t na, const double *shots, size_t nf,
                           const double *struck, size_t nk, const double *rule, size_t nr,
                           const double *heights, size_t nh, size_t width, size_t height,
                           double *out, size_t no);
```

前三个计算函数成功返回 1。`settle` 返回写入的行数，空间不足返回 -2。参数无效一律返回 -1。`flags` 的第 0 位表示 `sum()` 带补偿，其他位必须为 0。`-1` 表示“没有”，`数值*` 占两列，第二列为 1 表示整数。

| 表 | 每行的列 |
|---|---|
| `specs`（19） | 攻击\*、近战护甲\*、远程护甲\*、是否远程、是否水上、射程、占地、半径、分组键、名称键、攻击类别起点与个数、护甲类别起点与个数、加成起点与个数 |
| `terms`（3） | 键、数值\* |
| `blasts`（14） | 半径、内半径、衰减（0 平、1 线性、2 二次）、倍率、边缘倍率、友伤（0 无、1 自己、2 全部）、友伤倍率、自伤、打空爆炸、打空倍率、最低伤害、按中心算距离、分类起点与个数 |
| `groups`（1） | 正数为名称键，-1 至 -4 为 `structures`、`mobile`、`water`、`land` |
| `units`（9） | x、y、拍初 x、拍初 y、HP\*、是否在内部、席位序号、`specs` 行号。`ids` 按同一顺序给出编号 |
| `allies` | 席位数的平方个字节，行是攻击方 |
| `shots`（23） | 是否飞行弹体、目标行、来源行、席位、伤害\*、落点 x、y、半径、攻击者 `specs` 行、`blasts` 行、模式（0 直射、1 落地、2 穿透）、偏弹倍率\*、已飞拍数、是否到期、时长、起点 x、y、已命中起点与个数、已命中总数、是否已命中目标 |
| `rule`、`heights` | 高地倍率、低地倍率、阈值、最低伤害，以及行优先的高度。不修正时都为空 |

`settle` 的输出每行 11 列，第 0 列为类型，第 1 列为攻击序号，按提交顺序排列：

| 类型 | 其余列 |
|---|---|
| 0 继续飞行，1 落空 | |
| 2 弹着 | 单位行、伤害\*、落点来源（0 计算值、1 瞄准点、2 起点）、x、y、拍内时刻、后随的溅射行数、结果（0 命中、1 波及、2 落空） |
| 3 溅射提议 | 单位行、伤害\* |
| 4 穿透结束 | 接触总数 |
| 5 扣血 | 单位行、实际伤害\*、溢出\*、剩余 HP\*、是否溅射 |
| 6 死亡 | 单位行 |
