# 场景中间格式 v1

V0-01 Rev.2 / Python 3.11+ 标准库。公共入口为 `tools.scenario_ir`，字段定义见 [schema.py](../tools/scenario_ir/schema.py)，完整例子见 [F01](../tests/fixtures/scenario_ir/valid/01_minimal_duel.json)。[调用契约](scenario-ir-contract.md)和[验收记录](scenario-ir-acceptance.md)分别列出模块边界与复验方法。

## 编解码和身份

`loads(raw, *, limits=DEFAULT_LIMITS)` 只接受 UTF-8 字节或 JSON 字符串。字典用 `from_dict(data, *, limits=...)`。两者及 `require_valid(data, *, limits=...)` 返回规范的 `ScenarioSpec`，失败抛 `ScenarioValidationError`，可读 `error.report`。`validate(data, *, limits=...)` 与 `require_valid` 接受字典或记录。手工构造的记录进入 API 时同样校验。`to_dict(spec)` 和 `dumps(spec)` 提供独立字典与规范 UTF-8 字节。JSON 使用排序键、紧凑分隔符、保留 Unicode 和数组顺序，不加末尾换行。拒绝重复键、非法编码和非有限数。整数限定有符号 64 位，布尔值不能当数字。浮点字段归一到有限 float，负零变正零。

记录使用冻结 dataclass 和元组。输入中数组用 JSON list。字段均要求显式给出，即使值为 null。例外为玩家两项禁用列表与实体两项来源扩展，默认值在规范输出省略。目标使用带判别字段的结构。标识符匹配 `[A-Za-z][A-Za-z0-9_.-]{0,127}`，区分大小写。摘要为 64 个小写十六进制字符。

| 身份 | 覆盖内容 |
|---|---|
| scenario_digest | 完整规范场景 |
| content_digest | 只删除 identity 下的 family_id、scenario_id、variant_id、parent_digest |
| manifest_digest | 独立的来源清单，包括声明和转换版本 |

摘要均用 SHA-256。内容身份只代表实际记录的内容，元数据相同的隐藏脚本可能不同。这里的编码规则不代替引擎的会话摘要。

## 场景数据

顶层固定为 `schema="sim.scenario_ir.v1"`，非负 seed、正 hz 及下表各部分。空数组和 null 表示已知为空或未提供适用值。不能用缺失字段表示空集合。

| 部分 | 契约 |
|---|---|
| identity | family_id、scenario_id、variant_id、parent_digest 或 null、initial_state。变体保持家族，另取场景和变体名。synthetic 为研究构造，authored_initial 为文件静态状态，playable_initial 仍需宿主开局验证。 |
| settings | victory 为 sandbox、conquest、last_standing、story、source_other 或 unknown。source_limit_s 是来源自然时限或 null，不代表模拟器的技术截断。 |
| map | 正 width、height，coordinate_system 固定 xy_top_left_v1。terrain 和非负整数 heights 为等尺寸二维数组。terrain_namespace 为 sim.grid.v1 时逐格用 . ~ = #，分别表示陆、水、浅滩和永久障碍。aoe2de.terrain 使用非负整数 ID。 |
| players | 至少一名正 ID 玩家，允许编号不连续。team 非负，null 各自独立。civ 可空，age、pop_cap 为正。stock 的食物、木材、黄金、石料均非负，输出库存按 food、wood、gold、stone 排列。techs 保序。control 取 unspecified、human、ai、idle，lifecycle 取 active 或 dormant。玩家 facing 取 -1、0、1。可省略 disabled_units 和 disabled_techs，默认空。禁用与已研究科技冲突须处理。 |
| entities | ref、source_object_id、category、owner、type、pos、hp、facing、construction、garrisoned_in。unit、building 归属普通玩家。gaia 无 owner。unclassified 仅限 aoe2de.unit，允许空 owner。hp 为正或 null，实体 facing 是 [0,360) 度或 null。construction 为 complete、foundation 或 unknown。source_state 和 source_z 可省略，均默认 null。 |
| resources | ref、source_object_id、kind、pos、amount、medium、blocks、source_type、creation、generated_by。kind 是四项库存之一，amount 为正整数，medium 取 land 或 water，blocks 为布尔。standalone 的 generated_by 为空。generated_by_entity 引用建筑或待分类对象，每个生成者至多一条。 |
| relations | source、target 为不同玩家，有向唯一。stance 取 ally、neutral、enemy、truce。shared_vision 为真表示 source 可以使用 target 视野。不要补齐反向关系或推导队伍。 |
| areas | ref、shape=rect、bounds=[x_min,y_min,x_max,y_max]，整数边界，左闭右开，非空，允许重叠。 |
| initial_orders | owner、actor、verb、target、point、item。item 为空串。move 仅提供 point，attack 和 gather 仅提供 entity 和 resource 目标，idle 两者皆空。目标对象以 kind 和 ref 表达。预留的 player 和 id 结构不被当前动作接受。所有权须正确，尚未分类的目标须后续校验。 |
| story | null 或剧情描述。format 取 aoe2de.triggers 或 sim.story.v1，包含 format_version，非负 trigger_count、condition_count、effect_count，has_xs，affects_initial_state 为 yes、no、unknown。program_state 为 metadata_only、available、partial、unsupported。program_digest 和 dependency_digest 可空，available 必须有程序摘要。只记录描述，程序另行核验。 |

坐标以左上为原点，向右、向下增加，矩阵 [y][x]。位置满足 0 ≤ x < width 和 0 ≤ y < height。格子的中心为 (x+0.5,y+0.5)，连续坐标不得统一取整或加偏移。建筑占地、移动能力、动态树木和可见性须等规则与世界集成后检查。

类型引用由 namespace 和 value 组成。sim.unit、sim.building、sim.civ、sim.tech、sim.resource 用字符串标识，aoe2de.unit、aoe2de.civ、aoe2de.tech 用非负整数。结构合法只说明可以表达，兵种映射仍需查表。

## 引用与错误

`build_index(spec)` 提供 player、entity、resource、area、object、by_source_object_id。实体与资源共用 ref 空间。非空来源编号唯一且允许 0，空编号不占索引。区域独立。驻军允许前向引用，拒绝循环。引用种类不符和目标缺失分别产生 IR_REF_KIND_MISMATCH 和 IR_REF_NOT_FOUND。索引不含动态世界 ID、玩家可见句柄或存活状态。

校验报告使用稳定 code、JSON Pointer path 和 message。先做严格结构检查，通过后再查跨记录约束。预算中断时 truncated 为真且 ok 为假。输入预算见 [IRLimits](../tools/scenario_ir/limits.py)，可按字段替换。总对象为实体与资源之和。该预算只适用于中间格式，后续 Session 还要检查玩家、实体和实际生成节点的总量。
