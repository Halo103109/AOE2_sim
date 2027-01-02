# 按 Build 登记的转换档

对应 [Genieutils 源码核对](genieutils-research.md#建议)的建议 5。实现在 [`sim/converted.py`](../sim/converted.py)。

## 状态

- `PROFILE_PINS` 是只读登记表，键为数字 Build。每行有规则、开局、机制、对象索引、文明编号五个摘要，以及 `profiles` 下的子目录名。
- **唯一的实际条目是 188329**，子目录仍为 `live-v1`，五个摘要未变。第二档只在单测进程内合成，不对应任何游戏版本。
- `load_build(188329, 目录)` 读取并核对全部五个文件，返回 `VerifiedProfile`。`verify_build(...)` 对内存中的五份内容做同样核对。未知 Build、缺文件或混用任一文件都会报错，不会改用其他版本。
- `load("match")` 和 `load("arena")` 都要求 188329 的五件档齐全。Studio 即使只用内置策略，已配置转换目录的命令行、批处理及长局诊断的 `--profiles` 模式也执行同一检查。脚本目录再次读取时缺少文明编号会报错。显式的公开参考场景不具备真实档身份。

## 尚未支持

- Studio、命令行、批处理和恢复**不能选择其他 Build**。没有 `--build` 选项。其他 Build 即使已登记，进入这些入口时也会因指纹不符被拒绝。
- 没有自动识别版本，也没有运行时登记接口。
- 登记表不含野生动物。动物发布档仍由 `WILDLIFE_DIGESTS` 单独核验。
- 恢复点绑定模拟器源码。本次修改了 `sim/converted.py`，因此更新前保存的 `.points` 会提示「由另一版本的模拟器保存」，不能再分支。这是原有保护，每次更新源码都会如此。回放文件不受影响，仍可观看。需要从旧恢复点继续时，使用保存它的那个版本。

## 登记新 Build

先独立审核五个文件，再在 `PROFILE_PINS` 中**新增**一行，使用新的子目录。不改旧行，不覆盖 `live-v1`。回放靠规则指纹区分版本，因此两行不能共用规则。让 Studio 或恢复支持新行是另一项工作。

## 复测

```sh
python -B -m unittest -v sim.tests.test_converted_builds
python -B -m unittest sim.tests.test_studio_standin sim.tests.test_studio_branch sim.tests.test_wildlife_w1_w7 sim.tests.test_wildlife_studio
```

有本机真实档时，将 `AOE2_TEST_PROFILES` 设为 `live-v1` 的父目录再运行。第一条会增加 `Local` 用例，核对显式选取与默认入口结果一致。`skipped` 表示未验。

```sh
python -B -m unittest -v sim.tests.test_converted_builds.Local sim.tests.test_studio_live sim.tests.test_studio_http
```
