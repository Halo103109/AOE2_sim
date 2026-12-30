# 授权单关只读导入（V0-02）

`tools.scenario_import.import_scenario` 读取普通文件中的 DE 1.46 单关，返回 Rev.2 的文件静态状态。运行与离线测试都只需 Python 3.11+ 标准库（含 zlib）。无安装步骤、游戏目录扫描、写回、战役解包或脚本调用。模块不连接 World、Session 或训练入口。

## 格式依据与支持边界

采用独立的顺序读取器。依据 [AoE2ScenarioParser 的 1.46 字段表](https://github.com/KSneijders/AoE2ScenarioParser/blob/130823ddb471e42a4d868e1278a8d4be13e557ba/AoE2ScenarioParser/versions/DE/v1.46/structure.json)，提交 `130823ddb471e42a4d868e1278a8d4be13e557ba`，许可按该提交的 [LICENSE（GNU GPL v3）](https://github.com/KSneijders/AoE2ScenarioParser/blob/130823ddb471e42a4d868e1278a8d4be13e557ba/LICENSE) 记录。另用 [AoE2TriggerCraft 的 1.46 结构说明](https://github.com/MegaDusknoir/AoE2TriggerCraft/blob/edda45dec2d551bc52a8b7aaefb09470d10b4ff6/model/aoe2scenario_1_46.h) 交叉检查记录顺序与选择数量，提交 `edda45dec2d551bc52a8b7aaefb09470d10b4ff6`，[GNU GPL v3](https://github.com/MegaDusknoir/AoE2TriggerCraft/blob/edda45dec2d551bc52a8b7aaefb09470d10b4ff6/LICENSE)。仓库不分发这两个项目的代码、字段表、默认场景或数据集。

* 接受明文小端文件头、单条 raw DEFLATE 流、数据版本 f32 1.46、触发版本 f64 2.6。头长接受公开字段表的 0、完整头长或扣除开头 8 字节的长度。按字段实际消费定位压缩流。拒绝负长度、截断、尾随数据、多流、数量不一致和显示序号表异常。
* 限定 savable 6、头部标记 1000 和 1、图片版本 3 且无位图、16 个槽位记录、1 至 8 个活动席位、9 组对象。仅接受玩家胜利结构版本 0 或 2 且不含可变扩展。效果为 52 个参数，条件为 27 个参数。其他同名格式变体、旧版布局、未来版本均无兼容承诺。
* `ImportLimits` 默认上限为文件 8 MiB、展开 32 MiB、单串 1 MiB、边长 512、总格数 262144、对象 16384、触发器 2048、效果与条件合计 16384、变量 16384、选中编号合计 65536、每槽每类禁用项 2048、附加 AI 文件 64。仅可调低。展开用剩余预算加一个探测字节，禁止无界刷新。另受公共 IR 限制。
* `ScenarioImportError.code` 给出稳定原因，IR 校验失败还保留 `error.report` 中的全部问题。读取失败不返回半成品。错误消息不包含文件内容或路径。

## 宿主调用

宿主先在文件之外核准路径、来源 SHA-256 及证据编号。路径、读取许可、权利声明与转换核验授权分别传入。禁止从输入文件、同目录声明、脚本或对白生成许可。宿主须自行保护这些参数的可信边界。以下固定值仅适用于配套原创夹具。

```python
from pathlib import Path
from tempfile import TemporaryDirectory

import tools.scenario_ir as ir
from tools.scenario_import import ReadGrant, import_scenario
from tests.fixtures.scenario_import.de146 import sample

source = "5553d077023843bcf6b7d195d026f1047d1073f853bd0a7df49c0b3230696719"
scene = "af7b7c17c846eb57767cda5551e8b087a57603f7378348693adb9748d73058c2"
with TemporaryDirectory() as folder:
    path = Path(folder) / "original.aoe2scenario"
    path.write_bytes(sample())
    result = import_scenario(
        path, access=ReadGrant(True, source, "e.public"), source_kind="synthetic",
        rights=ir.RightsClaim("project_original", "e.public", True, True, False),
        authorization=ir.ImportAuthorization("e.public", source, scene, True, False, False),
        context_id="fixture.de",
    )
assert result.header.component == "parser"
assert result.header.manifest_digest == ir.manifest_digest(result.manifest)
assert result.spec.identity.initial_state == "authored_initial"
assert result.report.blocked_for("playable_initial")
```

1. 在解析路径、打开文件或读取元数据前检查 `ReadGrant.allow_read is True`、来源种类、声明依据、证据及宿主授权形式。源文件只打开一次。按实读字节与预授权摘要比对，通过后才解析。
2. 对首次导入，宿主也可在 `authorization` 处提供可信决策函数。仍须预先提供独立的 `ReadGrant`。函数只收到候选 `SourceManifest`，由宿主核验后返回 `ir.ImportAuthorization`。禁止照抄候选摘要自动批准未知来源。
3. 转换后用 `ir.require_valid` 和 `ir.assess_source` 核验实际来源、规范场景和证据 ID。拒绝身份冲突。权限差异记录在 `result.decision.reasons`，权限取交集。宿主需分别检查用途权限和兼容报告。训练准入恒为假。
4. `result.spec`、独立的 `manifest`、`header`、`report`、`decision` 和附加的只读 `details` 属于同次转换。场景与家族名由原始摘要派生。重新压缩也会改变来源和场景身份。跨组件用 `ir.require_same_input` 和 `ir.merge_reports` 绑定两个摘要、契约和上下文。仅记录 parser 的 static_import 检查。即使本组件通过，其他检查仍缺失。

## 坐标与字段

`de146.west_xy_rad_to_deg.v1` 按[上游格索引](https://github.com/KSneijders/AoE2ScenarioParser/blob/130823ddb471e42a4d868e1278a8d4be13e557ba/AoE2ScenarioParser/helper/helper.py)、[区域角点](https://github.com/KSneijders/AoE2ScenarioParser/blob/130823ddb471e42a4d868e1278a8d4be13e557ba/AoE2ScenarioParser/objects/support/area.py)和[方向单位](https://github.com/KSneijders/AoE2ScenarioParser/blob/130823ddb471e42a4d868e1278a8d4be13e557ba/docs/cheatsheets/units.md)归一一次。把等距视图西角作为逻辑左上角，向北角的 +x 为右，向南角的 +y 为下。文件索引 i 落入矩阵 `[i // width][i % width]`。对象连续坐标和建筑中心按原 (x,y) 保存。区域包含末格，换成右下边界各加一的半开矩形。任务目标为格编号。方向保留 DE 零向与正向，弧度转度后对 360 取模。下游无需再翻轴、平移或加半格。

| 范围 | 保留与限制 |
|---|---|
| 玩家 | 保留编号、文明、控制、人口、库存、时代、禁用项和有向外交。起始时代 2 至 6 对应 1 至 5。未激活且持有对象的席位保留为 dormant 并阻断。禁用建筑并入 disabled_units，另在 details.players 保留原分组。库存与人口副本冲突、特殊资源或外交冲突阻断。共享视野未核实，不从外交推队伍。 |
| 地图与对象 | 地形编号、高程逐格保存。多层地形阻断。所有对象含 Gaia 与潜在资源均保留 aoe2de.unit、unclassified、来源编号、状态、z 和驻军引用。仅 -1 表示无驻军。无类型表，不猜资源、建筑、生命值或建造阶段。需要后续实体核验。 |
| 科技与时间 | 记录起始时代、禁用科技和研究效果索引。无法展开全科技或后帝王科技集时阻断。研究效果不写入 techs。胜利模式 1 映射 conquest。模式 3 保留原始十分之一游戏年数，见 [OptionManager](https://github.com/KSneijders/AoE2ScenarioParser/blob/130823ddb471e42a4d868e1278a8d4be13e557ba/AoE2ScenarioParser/objects/managers/option_manager.py)。未验证换秒规则，source_limit_s 留空并报告 TIME_UNIT。触发器秒数独立保存，不能推导全局截止时间。 |
| 剧情与程序 | StoryDescriptor 仅含计数、标志及身份。program_digest 覆盖展开的触发器段。dependencies 按出现顺序保存位置键和原始字段 SHA-256。dependency_digest 对 XS 项的 ASCII `键=摘要` 用换行连接后计算 SHA-256，无尾换行。声明的路径只取摘要，未读取外部程序，不能证明依赖已满足。触发器、XS 或 AI 依赖阻断涉及的开局和动态剧情。 |
| 额外设置 | details 保留胜利和模式参数、玩家选项、初始视野、变量数量。timers_s、research_effects、task_tiles、selected_object_ids 均以从 0 开始的触发器和条件或效果序号开头，后接秒数、玩家与科技、格坐标或来源编号元组。仅保留静态线索。seed 0、hz 4 是工具占位，报告 HOST_DEFAULTS。 |

**Rev.2 表达缺口。** 复现本夹具可见 `details.victory.tenths_of_year == 125`、`details.timers_s == ((0, 0, 43),)`，两者都无法可靠填入单个秒数。另有 shared_vision 缺少未知态，facing 未定义引擎零向。当前用空时限、视野占位 false、来源角度基准并附带受影响范围的诊断。建议后续契约为开局和剧情消费者提供带单位的时限、可空视野与明确的朝向约定。当前不改变公共接口。

### 外交与同盟胜利副本

按[公开写入器的编码](https://github.com/KSneijders/AoE2ScenarioParser/blob/130823ddb471e42a4d868e1278a8d4be13e557ba/AoE2ScenarioParser/objects/managers/player_manager.py#L288-L319)核对保留的活动与休眠席位。主外交矩阵按原席位号减一索引。互动副本按声明长度读取，AI 副本固定为 9 个 u32。两者下标 0 表示 Gaia，其他下标直接用原席位号。即使只保留 1 和 8，也分别检查 1→8、8→1。

| 目标 | 主记录 | 互动副本 | AI 副本 |
|---|---|---|---|
| Gaia | 不生成关系 | 3 | 0 |
| 自身 | 不生成关系 | 0 | 1 |
| 其他席位的盟友、中立、敌对 | 0、1、3 | 0、1、3 | 2、3、4 |

每席的同盟胜利主记录 `per_player_allied_victory` 为 u32，副本 `aok_allied_victory` 为 u8。按[布尔语义](https://github.com/KSneijders/AoE2ScenarioParser/blob/130823ddb471e42a4d868e1278a8d4be13e557ba/AoE2ScenarioParser/objects/data_objects/player/player.py#L113)仅接受 0、1，比较原值。两处同为 1 只证明记录一致，实际胜利规则仍需通过 `GAME_OPTIONS` 核验。

互动、AI、同盟胜利的冲突分别报告 `DIPLOMACY_COPIES`、`DIPLOMACY_AI_COPIES`、`ALLIED_VICTORY_COPIES`。无效编码分别报告 `DIPLOMACY_INTERACTION_INVALID`、`DIPLOMACY_AI_INVALID`、`ALLIED_VICTORY_INVALID`。主外交未知时保留 `DIPLOMACY` 并跳过该方向。冲突、无效编码或所需副本缺项均阻断解析器的 `static_import`、可玩开局和动态剧情。保留可识别的主记录供审计，不推断游戏会优先采用哪份记录。

## 二进制复验

[生成器](../tests/fixtures/scenario_import/de146.py)与其生成的字节为从零构造、可公开的 CC0-1.0 测试数据。无需模板。使用固定的 DEFLATE 存储块保证来源摘要可复算，另测压缩块和超限展开。[离线测试](../tests/test_scenario_import.py)固定来源与转换摘要、字段偏移、非对称矩阵、锚点、方向和引用等预期。

```sh
python3 -B -E -X utf8 -m unittest discover -s tests -p 'test_scenario_import*.py' -v
python3 -B -E -X utf8 -m unittest discover -s tests -p 'test_scenario_ir*.py' -v
```

另可将上述固定提交的原始 `structure.json` 作为标准输入交给独立核对器。只解析已锁定 SHA-256 的公开字段表，不执行表内表达式。核对器仅检查原创样本，无场景文件参数。

```sh
python3 -B -E -X utf8 tests/fixtures/scenario_import/check_layout.py < structure.json
```

本次核对文件头 93 字节，展开 21979 字节，12 个段的起点、前向驻军、触发秒数、选择编号和流末尾均一致。验证范围限于公开布局与合成二进制。未运行游戏、第三方编辑器或原版场景。
