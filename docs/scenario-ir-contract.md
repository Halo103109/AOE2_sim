# 场景 IR 并行开发契约

V0-01 Rev.2 公共接口只从 `tools.scenario_ir` 引入。下列例子读取原创测试夹具，不依赖游戏或模拟器。示例对应 [四个消费者测试](../tests/test_scenario_ir_consumers.py)。

```python
from pathlib import Path
import tools.scenario_ir as ir

root = Path("tests/fixtures/scenario_ir/valid")
def fixture(n):
    path, = root.glob(f"{n:02}_*.json")
    return ir.loads(path.read_bytes())
```

## 四个消费者

**V0-02** 在 `tools/scenario_import/` 读取授权来源，按已验证的坐标变换一次性归一地图、单位、资源、目标、朝向与区域。无法确认时在报告保留限制。保留来源类型、编号、状态和剧情依赖。不能猜测未映射对象。

```python
d = ir.to_dict(fixture(9))
spec = ir.from_dict(d)
obj = ir.build_index(spec).by_source_object_id(901)
assert obj.category == "unclassified" and obj.type.value == 900001
```

**V0-03** 在 `tools/scenario_terrain/` 处理地图、高程、几何约束和动态障碍空间计划。只读取已归一化坐标。森林可被采完时要保留基础地形，避免叠加永久障碍。建筑中心由占地尺寸决定。

```python
s = fixture(2)
assert s.map.terrain[2][3] == "=" and s.map.heights[0][6] == 6
assert s.initial_orders[0].point == (3.25, 2.75)
```

**V0-04** 在 `tools/scenario_entities/` 处理文明、兵种、建筑、资源类型与生成归属。未分类对象转为资源时沿用 ref、来源编号和规范位置。单独产生转换计划，保持输入不可变。

```python
s = fixture(11)
plan = [r.ref for r in s.resources if r.creation == "standalone"]
assert plan == ["tree"]
assert ir.build_index(s).entity(s.resources[1].generated_by).category == "building"
```

**V1-01** 在 `sim/story/` 独立实现剧情定义与解释器。只通过稳定标签查询静态引用，运行状态由将来的事实接口提供。剧情程序与场景关联时同时核对场景及程序摘要。

```python
s = fixture(7)
idx = ir.build_index(s)
assert idx.player(3).lifecycle == "dormant"
assert idx.area("area.reinforcement_entry").bounds == (0, 0, 1, 4)
assert s.story.program_state == "metadata_only"
```

## 结果归属

各组件输出 result.header 和 result.report。独立业务数据分别附在 map_plan、entity_plan 或 story_program。头部用 `ArtifactHeader(ir.ARTIFACT_SCHEMA, component, scenario_digest, manifest_digest, producer_id, producer_version, ir.SCHEMA, context_id)`，组件为 parser、terrain、entities 或 story。交付外部来源结果时绑定来源清单。原创纯测试可用 null 清单和 fixture.context.v1。合并入口调用 `require_same_input(*headers)`，场景摘要、清单摘要、契约版本与处理上下文必须一致。只检查绑定，原始证据由可信调用方负责。

V0-05 统一创建实体与资源、合并计划、对照附带资源数量并接入 sim/scenario.py。V1-03 负责世界生命周期。V0-01 独占 tools/scenario_ir 和 tests/fixtures/scenario_ir 基准文件。下游各自增加专用案例，不得单方面更改共享契约。变更申请要包含字段、无法表达的用例、受影响消费者、兼容方案与测试。

## 授权与证据

`manifest_from_dict`、`manifest_to_dict` 和 `manifest_digest` 采用独立来源清单，见[示例](../tests/fixtures/scenario_ir/provenance/manifest.json)。source_kind 取 synthetic、user_authored、authorized_community、authorized_commercial 或 unknown。rights.basis 取 project_original、author_permission、open_license、separate_authorization 或 unknown。声明不产生宿主授权。

来源原始访问许可由调用方提前核对。转换后调用 `assess_source(spec, manifest, observed_source_digest=actual, authorization=host_grant)`。可信宿主独立提供 ImportAuthorization，验证实际来源、规范场景和证据 ID。缺失、未知来源或身份不符全部阻断。local_simulation、redistribution 和 content_training_permission 分别按宿主与声明的交集判定。内容许可与样本准入分开，training_eligible 恒为 False。

`assess_ir(spec, manifest_digest=None, context_id="fixture.context.v1")` 仅提供 IR 检查。报告 schema 为 sim.scenario_compatibility.v1。用 `merge_reports(first, *others)` 合并同一场景、清单、上下文的证据。static_import 需要 ir、parser、terrain、entities、runtime 五项，playable_initial 另需 opening，dynamic_story 再加 story。各组件按范围独立声明。授权与兼容性必须分别通过。

status_for(scope) 按 BLOCKED、UNSUPPORTED、NOT_CHECKED、APPROXIMATED、SUPPORTED 的顺序处理。缺少任何必需检查时至多为 NOT_CHECKED。blocked_for 对前三种值为真，is_fully_supported 只认 SUPPORTED。近似结果需另行批准并保留标注。显式 NOT_CHECKED 问题在合并时保留。补齐未填的组件可以消除缺项，但不能用通过记录覆盖历史问题。解决待分类、开局或依赖项后，须在新的核验上下文重验并替换旧报告，保留原始审计记录。
