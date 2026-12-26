# 联合转换档与 PER 对象绑定审计

[路线图 B03、B05、D04](../ROADMAP.md) · [审计工具](../tools/catalog_audit.py) · [回归用例](../tests/test_catalog_audit.py) · [原始数据核对要求](genieutils-research.md)

## 运行

从仓库根目录运行。若项目已设置 `AOE2_PROFILE_DIR`，可省略 `--profiles`。该选项指向包含 `live-v1` 的父目录。

```powershell
python -B -m tools.catalog_audit --profiles data/profiles
python -B -m tools.catalog_audit --profiles data/profiles --details
```

默认只向标准输出写汇总和固定的冲车查询。加 `--details` 会列出每个编号、文明限制和规则门槛，请将明细留在本机。工具不修改文件，不导入私人脚本，不向外发送记录，输出固定包含 `training_eligible=false`。

1. 先核对 `rules.json`、`openings.json`、`systems.json`、`lookup.json`、`civilizations.json` 的规范 JSON 摘要。拒绝重复键，原始规则缺掉可用默认值补齐的字段也会被发现。诊断要求五份文件齐全，包括正常加载脚本时可选的文明编号文件。
2. 再用同一批输入验证两种模式的规则与机制、索引和 PER 绑定。核对主编号双向关系、表中别名和单位线重复项。按原顺序列出索引和脚本的单位线，保留索引之外的引用。运行一次隔离的脚本查询，分别统计四个冲车编号与整条兵种线。
3. 退出码 0 且 `status=measured` 表示测量完成。缺档、内容损坏或摘要不符会返回 `input_error`，关联表不符会返回 `binding_error` 和步骤名，两者退出码均为 1。错误输出不带文件路径、输入值或解析器原文。

## 怎样读结果

- `forms` 包含索引中的全部形态。`tree` 只计各文明可见单位、建筑及船的编号并集。两者均按编号去重。多个编号可能共用一个规则类型。
- `mapped` 查 `unit_keys`，`row_keys` 查单个 `units[id].key`，`available_flags` 统计原行的 `available_in_rules`。`direct_per_ids` 只计直接指向已有规则类型的 PER 对象编号。特殊查询如城镇中心地基由宿主另外处理。
- `details.civilizations` 分列文明树显示编号、显式禁用项、初始替换和科技触发项。规则中的生产者和前置条件见 `details.types` 和 `details.techs`。实际下令还受时代、研究进度、资源、人口和生产队列限制。团队效果编号只能证明索引有记录，团队加成是否生效须另验。
- `combat` 统计基础攻击大于零的类型。转换器明确写入 `no_animation_delay_assumed_zero` 的条目单列。其余零值也需实机核对。缺失延迟、半径元数据单独计数。
- `research_slots` 包含未映射、隐藏和空槽。`visible_tech_ids` 仅来自各文明树的可见科技编号并集。规则还可能包含升级和其他非面板条目，不能把两个口径相除当作有效科技覆盖率。

## 本机观测 · Build 188329

2026-12-26，基于 [d0f79ed](https://github.com/Halo103109/AOE2_sim/tree/d0f79edb1260892ba3c6e02f9aebb8b6e8eefcdc) 的隔离分支，五份文件均匹配。索引声明 `calibrated=false`。未读取家用机的安装目录、DAT 或实机录像。

| 范围 | 编号数 | 有规则映射 | 单行有键 | 可用标记为真 | PER 直接绑定 |
|---|---:|---:|---:|---:|---:|
| 全部形态 | 327 | 183 | 182 | 142 | 143 |
| 可见树并集 | 287 | 144 | 143 | 141 | 142 |

本档含 114 个移动类型、29 种建筑、113 项科技（含 3 个时代升级）、56 个文明。55 个文明有脚本专属编号表，意大利缺少该表条目。27 个文明写有直接效果，2 个写有兵种替换，1 个写有研究触发项。三种计数可重叠。120 种正攻击类型都列有成对攻防类别，61 种前摇为零，其中 16 种明确标为推定零值。

**199 的索引差异**　映射表、规则和脚本直接绑定均有渔栅。单行仍标记未收录且保留旧排除原因。水面预置一座渔栅后，PER 的建筑计数确实返回 1，无近似调用。施工条件另需实测。

**冲车线**　52 个文明的可见树列出 1258，未列 35。表中 1258 和 35 都指向同一规则类型，主编号为 35。给三个已绑定类型各放一个单位，脚本直接查询 1258 得到 0 并触发一次 `unavailable:object:1258`，35、422、548 各得 1，整线 -291 得 3。未凭此推断原版升级关系，也未添加别名改变行为。

## 复验外部脚本与生产

```powershell
$env:AOE2_TEST_PROFILES = 'data/profiles'
python -B -m unittest discover -s tests -p test_catalog_audit.py
python -B -m unittest sim.tests.test_host_ram sim.tests.test_host_civs
python -B -m sim.studio.diagnose --profiles data/profiles --ai immortal --civ franks --difficulty extreme --seed 771 --seconds 180 --window 30
```

未设置测试目录时，真实档用例会跳过。生产对照用例在隔离场景预置资源、攻城武器厂和指定的研究状态，实际执行 `can-train` 和 `train`。检查回执、扣费、产出及资源对账。法兰克城堡时代直接查 1258 触发近似且没有订单，35 与整线各自能生产一辆。孟加拉城堡时代受限制。法兰克的 422 在研究后开放，亚美尼亚完成相应研究后能生产 548，整线选择同样的等级。

末条命令要求已配置本机脚本。双席 Immortal v0.10f 逐扫描统计前 180 游戏秒，1258 的近似查询分别为 10,834 和 11,056 次，35、422、548 的同类计数均为 0。窗口报告只列常见的前 16 项，未列出某项时须逐扫描核实。近似调用次数不能用来计数生产失败，也不足以证明 AI 因此停工。
