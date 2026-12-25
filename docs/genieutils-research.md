# Genieutils 与决定版数据转换：源码核对

2026-12-25，对应 [#76](https://github.com/Halo103109/AOE2_sim/issues/76)。只读研究：读开源源码文本，并用自造字节做了一次小检查。没有接触任何游戏文件，没有运行数据转换，没有改动两个仓库的程序。

## 结论

1. **不要用 `sandsmark/genieutils` 替换现有流程。** 指定提交停在 2021-08-03，DAT 最高只认 `VER 7.4`。我方锁定的 Build 188329 是 `VER 8.9`，晚了 15 个版本号。
2. **继续用 `genieutils-py` 0.1.2。** 它明确支持 8.9，我方已锁定摘要，并用它读过真实的 188329。
3. **把上游 `Tapsa/genieutils` 当第二份对照。** 它仍在维护，版本表连续覆盖 7.1 至 8.9，2026-12 起还能读取 SLD 图形。它与 `genieutils-py` 同源，两者一致只能说明结构读法一致，不是游戏真值。
4. **现有流程有一个真实缺口：没有检查文件是否恰好读完。** 188329 有整文件摘要兜底，风险低；新 Build 没有这层保护，应先补（见[建议 1](#建议)）。
5. **解析成功不等于机制正确。** DAT 给出数值和编号，不给出命中、叠加、延迟等引擎行为。

## 核对的版本与许可

| 项目 | 提交 | 日期 | 许可 | 用途 |
|---|---|---|---|---|
| [sandsmark/genieutils](https://github.com/sandsmark/genieutils/tree/02baa4cc16e5e9e00425a0a1821f3b242cd9655d) | `02baa4cc16e5` | 2021-08-03，仍是 `master` 最新 | LGPL-3.0 | 本 Issue 指定对象 |
| [Tapsa/genieutils](https://github.com/Tapsa/genieutils/tree/e7fcf4b6bd9cbdf0a6eb71442a43c9a0b4fd150c) | `e7fcf4b6bd9c` | 2026-12-18 | LGPL-3.0 | 前者的上游 |
| [SiegeEngineers/genieutils-py](https://github.com/SiegeEngineers/genieutils-py/tree/e1ff9db0b11442587b96f1a65ffdb972cff2d9fc) | `e1ff9db0b114`（标签 0.1.2，PyPI 最新） | 2026-04-28 | LGPL-3.0 | 我方在用 |
| [AOE2_BOT](https://github.com/Halo103109/AOE2_BOT/tree/a1dfdef4088f897db69fed78c0c20e2dd7ef7908) | `a1dfdef4088f` | 当前 main | MIT | 转换工具 |
| AOE2_sim | `a757f3e636c2` | 当前 main | MIT | 转换档使用方 |

sandsmark 仓库显示 2024 年有推送，但 `master` 和各分支的最新提交都不晚于 2021-08-03。

许可边界：现在的做法是在本机调用未修改的轮包，不随仓库分发，应保持。把 LGPL 源码、枚举表或移植代码放进我方 MIT 仓库，会带来 LGPL 义务，需先确认。字段含义可以引用链接，不必抄代码。以上不是法律意见。

## 支持决定版，不等于支持最新版

| DAT 版本 | sandsmark | Tapsa | genieutils-py 0.1.2 |
|---|---|---|---|
| 5.7 至 7.0 | 有 | 版本表未列 | 无 |
| 7.1 至 7.4 | 有 | 有 | 枚举接受，但没有专门的读法，README 只承诺 7.7 起 |
| 7.5、7.6 | **无** | 有 | 同上 |
| 7.7、7.8 | **无** | 有 | 有 |
| 7.9 至 8.3 | **无** | 有 | 无，报错 |
| 8.4 | **无** | 有 | 有 |
| 8.5 至 8.7 | **无** | 有 | 无，报错 |
| 8.8、**8.9（188329）** | **无** | 有 | 有 |
| 9.0 或更新 | 无 | 无 | 无，报错 |

遇到不认识的版本，三者反应不同，这一点比支持列表更重要：

| 库 | 行为 | 风险 |
|---|---|---|
| sandsmark | [`DatFile::serializeObject`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/src/dat/DatFile.cpp#L413-L433) 只在调用者预设 `GV_C2` 或 `GV_Tapsa` 时识别版本。识别失败只打印一行，然后**按预设的旧格式继续读** | 可能中途报错，也可能读出错位数据 |
| Tapsa | [同名方法](https://github.com/Tapsa/genieutils/blob/e7fcf4b6bd9cbdf0a6eb71442a43c9a0b4fd150c/src/dat/DatFile.cpp#L94-L123) 打印 `Aborting` 后直接返回，**不抛异常** | 调用者可能把空对象当成读取成功 |
| genieutils-py | [`DatFile.from_bytes`](https://github.com/SiegeEngineers/genieutils-py/blob/e1ff9db0b11442587b96f1a65ffdb972cff2d9fc/src/genieutils/datfile.py#L57-L60) 查枚举失败，抛 `ValueError` | 正确停止 |

另有一处隐患：`genieutils-py` 按[字符串大小](https://github.com/SiegeEngineers/genieutils-py/blob/e1ff9db0b11442587b96f1a65ffdb972cff2d9fc/src/genieutils/versions.py#L18-L28)比较版本，`VER 10.0` 会小于 `VER 8.9`。sandsmark 只取一位主版本和一位次版本，也读不了两位数。

## 源码逐项核对

以下路径都在 sandsmark 指定提交中，右列对照 8.9。

| 内容 | 路径与类 | 能读到什么 | 与 8.9 的差距或注意事项 |
|---|---|---|---|
| 版本识别 | [`src/dat/DatFile.cpp`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/src/dat/DatFile.cpp#L128-L232) `DatFile::gameVersionFromString` | 3.9 至 7.4 | 见上节。`versionName` 还把 C7 以后误写成 Age of Empires 3 |
| 文明 | [`src/dat/Civ.cpp`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/src/dat/Civ.cpp#L55-L91) `Civ` | 文明资源、`TechTreeID`、`TeamBonusID`、每个文明自己的一份单位表 | 单位数值按文明分槽，不能只读 Gaia 模板 |
| 科技 | [`src/dat/Research.cpp`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/src/dat/Research.cpp#L74-L124) `Tech` | 前置、所需数量、费用、时间、效果编号 | 只有一个研究地点。8.8 起为地点列表 |
| 科技树 | [`src/dat/TechTree.cpp`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/src/dat/TechTree.cpp#L60-L86) `TechTree`、`UnitConnection` | 界面连线、所属时代 | 单位连接数按 8 位读，8.9 已改 16 位。这是界面布局，不是各文明的可用名单 |
| 升级线 | [`include/genie/dat/TechageEffect.h`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/include/genie/dat/TechageEffect.h#L32-L65) `EffectCommand` | `UpgradeUnit`（3）、`EnableUnit`（2）、`DisableTech`（102） | 枚举缺少我方已遇到的 7（生成对象）和 8（改写科技） |
| 单位线 | [`include/genie/dat/UnitLine.h`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/include/genie/dat/UnitLine.h) `UnitLine` | 仅《星球大战》版本写入 DAT | 决定版要读 `unitlines.json`，库里没有对应实现 |
| 攻防与射程 | [`src/dat/unit/Combat.cpp`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/src/dat/unit/Combat.cpp#L59-L110) `Combat` | 按类攻防、射程、装填、命中率、散布、溅射半径与级别 | 缺溅射伤害、反伤、友伤、打断帧、驻军火力、第二攻击动画 |
| 费用与弹丸 | [`src/dat/unit/Creatable.cpp`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/src/dat/unit/Creatable.cpp#L61-L110) `Creatable` | 三项费用、弹数、副弹丸、蓄力 | 只有一个训练地点，缺蓄力目标、蓄力弹丸、招降修正等 |
| 弹道 | [`include/genie/dat/unit/Missile.h`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/include/genie/dat/unit/Missile.h#L30-L67) `Missile` | 类型、提前量模式、命中模式、弧度 | 布局未变，但注释自带问号，含义不能直接当规则 |
| 工作状态 | [`src/dat/UnitCommand.cpp`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/src/dat/UnitCommand.cpp#L128-L166) `Task` | 动作类型，移动、前往、工作、搬运四种动画编号 | 缺 `Enabled` 开关，忽略它会把停用任务当成有效 |
| 图形元数据 | [`src/dat/Graphic.cpp`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/src/dat/Graphic.cpp#L91-L174) `Graphic`、`GraphicDelta` | 每方向帧数、方向数、单帧时长、重播间隔、镜像、叠加层 | 字段宽度与 8.9 一致。镜像规则只写在注释里，需看图确认 |
| 图形文件 | `src/resource/` 下 `SlpFile`、`SmpFile`、`SmxFile` | 帧、锚点、图层 | **没有 SLD**。[openage 文档](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/doc/media/sld-files.md)称其自 Build 66692 引入 |
| 场景 | [`src/script/ScnFile.cpp`](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/src/script/ScnFile.cpp#L190-L212) `ScnFile` | 1.07、1.09、1.14 至 1.22 | 其他版本抛异常。`CpxFile` 注明决定版战役仍是待办 |

方向数在 DAT 的 `Graphic.AngleCount` 中，SMX 与 SLD 文件头只有总帧数。要按方向切帧，两边必须一起读。

### 一处同长度的错位

7.4 新增英雄光效字段时，两边放的位置不同：

- sandsmark 的 [`Creatable.cpp` 第 85 至 92 行](https://github.com/sandsmark/genieutils/blob/02baa4cc16e5e9e00425a0a1821f3b242cd9655d/src/dat/unit/Creatable.cpp#L85-L92)：蓄力四项在前，`HeroGlowGraphic` 在后。
- Tapsa 从[加入该字段的提交](https://github.com/Tapsa/genieutils/blob/d97c142eaa9c/src/dat/unit/Creatable.cpp#L76-L86)起，以及 `genieutils-py`：`HeroGlowGraphic` 在前。

总字节数相同，所以不会报错，读出再写回也完全一致，但蓄力数值是错的。我按两处一致判断 sandsmark 有误，没有用真实 7.4 文件验证。它说明**往返一致只能证明没丢字节，不能证明字段名对**，关键值仍要用已知数值抽查。

### 8.9 的两份读法是否一致

用脚本提取 C++ 源码在 8.9 下的字段宽度序列，与 `genieutils-py` 的格式串比较：`Unit` 主体、`Task`、`Creatable` 完全相同。`Building`、攻防段、`Tech`、`TechTree` 计数、`Graphic`、`Civ` 由人工对照，未见差异。地形、声音和随机地图没有核对。

## 与我方转换的对照

现有链路是：本机安装 → [`sim_data.py`](https://github.com/Halo103109/AOE2_BOT/blob/a1dfdef4088f897db69fed78c0c20e2dd7ef7908/tools/sim_data.py) 提取 → 目录与战斗适配 → 联合档 → [`sim/converted.py`](../sim/converted.py) 按指纹加载。版本登记、对象普查、覆盖报告和逐条命令对账[均已存在](https://github.com/Halo103109/AOE2_BOT/blob/a1dfdef4088f897db69fed78c0c20e2dd7ef7908/docs/conversion-coverage.md)，不需要用别的库重做。

该文档公布的覆盖情况：287 个科技树对象中 144 个有映射，1,510 个科技槽中 113 项有映射，56 个文明的加成都不完整，团队加成为 0，经实机验证的为 0。

| 规则字段 | 可从合法安装读取 | 仍需真实行为对照 | 应显式拒绝 |
|---|---|---|---|
| 费用、时间、人口、生命、速度、视野 | 是，按文明分槽 | 取整与折扣叠加顺序 | 特殊资源费用 |
| 攻击与护甲类型 | 是，含负值和重复类 | 缺失类如何计算、多加成叠加 | 对规则格式无法表示的类做修改 |
| 射程、装填、命中率 | 是 | 边缘距离、移动目标的命中、未命中落点 | 基础射程小于最小射程 |
| 出手时间 | 动画时长乘延迟帧，只是估算 | 实际首次释放时刻 | 无动画时不应悄悄当 0 |
| 弹丸 | 编号、速度、弧度、模式、数量 | 跟踪、穿透、逐发间隔 | 未审阅的提前量模式 |
| 范围伤害 | 半径、级别、溅射伤害、友伤 | 衰减、过滤、同拍结算 | 未审阅的级别组合 |
| 驻军火力 | 容量和火力字段 | 各兵种实际加几支箭 | 未测建筑 |
| 科技与文明加成 | 效果命令原值 | 触发顺序、是否可叠加 | 未知操作码、未知属性、互斥选择 |
| 团队加成 | 效果编号 | 提供者是否受益、战败后是否保留 | 规则格式补齐前全部拒绝 |
| 状态与动画 | 站立、行走、攻击、死亡、任务动画编号，帧数与方向数 | 切换时机、镜像方向 | 缺编号时不猜 |

说明：

- 三个库都**不拒绝未知效果**。`genieutils-py` 会原样返回任意操作码，拒绝必须由我方完成。[`conversion_ledger.py`](https://github.com/Halo103109/AOE2_BOT/blob/a1dfdef4088f897db69fed78c0c20e2dd7ef7908/tools/conversion_ledger.py) 已用 `unsupported_operation_*` 记录，模拟器的 [`Effect.parse`](../sim/civilizations.py) 也会拒绝未列出的属性。
- 部分现有近似会带备注继续转换，例如无攻击动画时出手延迟按 0。它们不能算作已校准。
- 动画：[#66](https://github.com/Halo103109/AOE2_sim/pull/66) 使用原创画面和模拟器自身状态，不依赖 DAT。没有必要为它读取游戏图形。

### 冲车 1258 与 35

| 位置 | 当前处理 |
|---|---|
| `genieutils` 各库 | 两个普通编号，没有特殊处理。关系要从 `UpgradeUnit` 命令和 `unitlines.json` 得出 |
| AOE2_BOT 提取 | 35 列为 1258 的“其他形态”，**时代取自 1258 的科技树节点**，其余数值取 35 自己的记录 |
| AOE2_BOT 目录 | 只导出 35，名为 `ram`。1258 合并到它，可用性按 1258 判断 |
| AOE2_sim 脚本接口 | [`RAM_RANKS`](../sim/per/host_catalog.py) 把 1258、35、422、548 当作四个等级 |

所以联合档里的 `ram` 可能是“35 的数值加 1258 的时代”。这是读代码得出的疑点，不是已证实的错误。请在有合法安装的电脑上核对四项：两条记录的数值与生产地、是否有 1258 到 35 的升级命令、单位线中的顺序、各文明的可用时代。现有报告的 `merged_ranks` 与 `alias_with_other_values` 会列出差异。确认是两个等级后，应拆成两个类型并生成新档，不改旧档。

## 利弊

| 方案 | 好处 | 代价 | 判断 |
|---|---|---|---|
| 保持 `genieutils-py` | 支持 8.9，纯 Python，已锁定摘要，已有整套下游 | 只支持部分版本，新格式要等发布，缺完整性检查 | **采用** |
| 换成 sandsmark | C++，兼容旧版游戏，有图形和场景工具 | 读不了 8.9，未知版本会继续读，需新增编译链 | 不采用 |
| 换成 Tapsa | 版本连续，能读 SLD | 需编译和绑定，未知版本不抛异常 | 仅作对照 |
| 自己写解析器 | 完全可控 | 重复劳动，更难验证 | 不采用 |

场景文件如有需要，可另行评估 [AoE2ScenarioParser](https://github.com/KSneijders/AoE2ScenarioParser)。它是 GPL-3.0，本次没有核对其代码。

## 建议

按顺序做，前两项最有价值。都属于后续工作，本 PR 没有实现。

1. **补上完整性检查（AOE2_BOT 的 `read_dat`）。** 解压后自行创建 `ByteHandler`，解析完要求 `offset == len(data)`，再要求 `to_bytes()` 与解压数据逐字节相同。不要用 `python -O` 运行，它会去掉库内的 `assert`。
2. **先读版本再解析。** 只解压开头 8 字节，与允许列表比较。不在列表内就停止，提示需要新解析器。允许列表按数字比较。
3. **登记效果组合。** 每个 Build 记录出现过的“操作码加属性”组合。新组合必须人工审阅，否则不出档。
4. **核对冲车。** 按上节四项确认。
5. **模拟器支持多个转换档。** `converted.py` 现在只有一组写死的指纹。改成按 Build 登记的表，每行含规则、开局、机制、索引、文明五个摘要。旧行只增不改，回放继续绑定原指纹。
6. **格式升级时用 Tapsa 对照。** 只在 DAT 版本号变化时，于本机编译，导出少量关键字段与 `genieutils-py` 比较。差异留在本机，不提交数据。

### 监测新版本

| 信号 | 来源 | 触发动作 |
|---|---|---|
| 正式更新 | [Steam 新闻接口](https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid=813780)与[官方新闻页](https://www.ageofempires.com/news/)。只认官方公告源，预告不算 | 登记日期、链接和改动 |
| 本机文件变化 | 现有 `inventory` 的 Build 与摘要 | 停用旧锁定，进入新目录 |
| DAT 格式变化 | 文件头的 `VER x.y` | 核对解析器是否支持 |
| 解析器更新 | [PyPI](https://pypi.org/project/genieutils-py/)、Tapsa 提交记录 | 审阅差异后更新摘要 |

本日核对：最新正式更新仍是 2026-10-27 的 188329。**DAT 版本号不变不代表数据没变**，新文明和数值调整可以沿用同一格式，因此必须比较内容摘要。

### 导入新 Build 的步骤

1. 核对 Build、文件摘要、DAT 版本和解析器摘要。任一未知就停止。
2. 解析并通过完整性检查，再抽查一组独立核过的数值（现有七兵种核表）。
3. 普查全部文明槽、对象、科技、效果和单位线，与上一版比较新增、删除、改动。
4. 对照官方公告逐条核对。没有公告支持的差异单列，不自动接受。
5. 生成覆盖清单，写入新目录和新指纹，不覆盖旧档。
6. 用小场景实测关键机制，通过后只升级对应条目的状态。

覆盖清单每行至少包含：Build、DAT 版本、解析器摘要、类型与编号、所属文明、源字段、转换目标、状态、原因、证据链接。状态分四级，不能跳级：**已解析 → 字段一致 → 已转换 → 实机验证**。

## 本次检查

本机是 Python 3.12，没有 C++ 编译器，所以 C++ 部分只读代码，没有编译运行。`genieutils-py` 用自造字节检查，不含游戏数据：

| 检查 | 结果 |
|---|---|
| `VER 9.0`、`VER 8.5` | `ValueError`，正确停止 |
| 科技树段截断到 0、2、5 字节 | **不报错**，缺失整数读成 0 |
| 末尾多出 16 字节 | **不报错** |
| 效果操作码 200 | 原样接受 |
| 两个研究地点的科技 | 往返一致 |

截断问题可在 `genieutils-py` 源码的 `src` 目录复现：

```python
from genieutils.common import ByteHandler
from genieutils.techtree import TechTree
from genieutils.versions import Version

h = ByteHandler(memoryview(b""))
h.version = Version.VER_89
print(TechTree.from_bytes(h), h.offset)  # 得到空科技树，offset 为 9，没有异常
```

截断只在后续全是整数读取时不报错。遇到浮点数、定长结构或字符串标记通常会失败，但不应依赖这一点。

**没有做的事**：没有读取真实 DAT，没有验证 1258/35 的实际数值，没有验证 sandsmark 的 7.4 错位，没有运行 Tapsa 的代码，没有实机测量。
