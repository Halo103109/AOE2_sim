# 独立模拟器发布检查

## 2026-12-26

[开发路线图](../ROADMAP.md)的首轮观测固定在 `451ca80`，使用本机 `live-v1` 对应的 Build 188329 规则和常规开局。以下为本机模拟器诊断，尚无原版游戏实机对照。

| 场景 | 复测方法和观测 | 证据边界 |
|---|---|---|
| 绕行 | [寻路场景](../sim/tests/test_path_invalidation.py)取 40×40 地图，12 名骑士，4 Hz、160 拍。远处加三座房屋后寻路从 12 次升至 48 次，第 9 拍起轨迹有差异，最大 2.356 格。单独加 `systems.navigation = {}` 后两组均为 12 次，位置逐拍相同 | 真实规则配定向地图 |
| 交付 | [采集场景](../sim/tests/test_gather_access.py)用黑暗时代、三名村民、内置 balanced 策略，2 Hz、300 秒。单独加 `economy.gather_access = {}` 后封闭树林从 0 次入库升至 10 次。留缺口和开放对照分别维持 9 次、14 次 | 尚需在外部脚本下核对工人归属 |
| 外部脚本 | 两席 Immortal v0.10f，法兰克，极限（`extreme`），种子 771，2 Hz。至 2,100 秒均为封建。第 1 席在 1,800 到 2,100 秒的累计食物入库维持 3,717，木材和黄金仍增加。严格模式首个未支持项为第 0 拍规则 3729 的 `up-find-resource` 搜索中心 | 只有分钟级记录和账本检查。末尾汇总因未开启完整事件跟踪而失败，不能作终局或完整重放证据 |
| 性能 | 同局 Python 无界面推进前 180 秒耗时约 23.9 秒，控制器约占 98.9%。独立复测前 60 秒，脚本扫描约占 98.3%。三个分钟末状态摘要与原记录一致 | 耗时为嵌套测量，不能相加。中后期和 Rust 倍率需另测 |

复测应另存输入和输出，开启完整事件跟踪并核对记录条数。时限到达、自然结束、人工截断、脚本错误及报告生成失败分别标记，保留首个差异拍。更换引擎、脚本、模块或开局后重新绑定证据。

后续已在建局时开启完整跟踪，补齐原档、局部寻路加采集可达性、独立集结以及三项全开四局的 5400 秒结果。原档终场与同进程分叉、独立进程恢复的 267823 条有序事件及资源账本一致。详见[工人经济和重演证据](worker-windows.md)与[行为对照](behavior-profile.md)。前面的首轮截断记录保留，用于说明只在建局后开启跟踪的局限。

## 0.6.10 可选精细战斗

2026-12-22 在 Windows x86-64、Python 3.11.5、Rust 1.80.0 GNU 下复验。命令和数据解释见[精细战斗](../sim/combat.md)。[改进清单](improvements.md)保留尚待实机测量的项目。

| 范围 | 核验结果 |
|---|---|
| 内核、控制器、场景和查看器 | 1,268 项中常规 1,266 项通过，两项需 Chrome 的测试单独用临时配置无头运行通过。另有 11 项打包和隔离运行检查通过 |
| 旧输入 | 种子 17，时限 4,200 秒，严格换边。8 对共 61,780 拍。完整 JSON 85,096 字节，SHA-256 为 `3979d797f37d20ea489588d2a266d89dcc0e16cf66ea3d82805383f6311d7852`，与 0.6.9 相同 |
| Rust 加速 | 50 项 Rust 测试通过。旧输入 150 秒上限、8 种场景双向共 4,350 拍和 114 拍交互会话检查通过。Rust 加速现有视野、寻路与移动，新增弹道和光环在 Python 中结算 |
| 新系统联用 | 另比较开启与关闭加速的 4 组全程事件、终局校验和与汇总。混战示例 160 拍，八席 482 拍，本机自定义规则的指定战斗 330 拍、海岸二对一 6,000 拍，各项一致。海岸试跑城堡时代起步，1,500 秒时限，共发射 10,536 枚，检查账目无错 |
| 回放 | 10 Hz 逐拍导出混战和弓兵对掷矛手。用临时测试页面逐帧检查裁判图层，切换到单席后不残留在途弹、落点和光环图层。对外分享仍应使用单席导出 |
| 可移植性 | ZIP 校验 279 个源文件。离线 wheel 安装至空目录后，直射竞技场、海岸二对一 JSON 和 161 帧混战 HTML 与源码版逐字节一致 |

在已装 setuptools 和 wheel 的环境中，也可用项目声明的构建后端直接构建，避免依赖用户的 pip 缓存。以下命令在根目录运行。对任一发行物都应保留源版本、输入文件以及实际运行的依赖版本。

```sh
python -I -B -c "from setuptools.build_meta import build_wheel; print(build_wheel('dist'))"
python -I -B -m pip install --no-index --no-cache-dir --no-deps --target build/check-install --find-links dist aoe2-sim==0.6.10
```

这些测试核对模拟器内部行为及跨实现一致性。游戏内真实精准度、射线遮挡、光环倍率和多弹性能仍需另行标定。没有启动决定版做本轮校准。

## 旧版本

0.6.9 增加命令行保存选项与默认数据目录。以下拆分检查对应 [0.6.8](https://github.com/Halo103109/AOE2_sim/tree/afc48bef5a3fb1e8087c159e9d6ae9966ef60394)。

## 0.6.9 保存行为

在 Windows 与 Python 3.11.5 下复跑 1,046 项，1,044 项通过，两个可选无头浏览器测试用临时配置单独复跑通过。用 0.6.8 代码和新版本分别运行竞技场、海岸二对一、独立海岸场景和批处理，四组输出一致。4,200 秒的严格换边验收与下文 SHA-256 完全一致。在空路径安装 0.6.9 的离线 wheel 后，竞技场 JSON 和海岸 HTML 与源码版逐字节一致。未开展实机校准。

## 拆分依据

源自 [AOE2_BOT 的模拟器目录](https://github.com/Halo103109/AOE2_BOT/tree/c6f2dacec339513c8d9e3f70888b15eb4763113a/sim)。使用 Git 按路径提取历史，保留 218 个相关提交以及作者和提交信息。目录前缀仍为 `sim/`。重新创建历史后提交号会改变，原版和新仓库中 `git rev-parse HEAD:sim` 的目录对象均为 `4308a6a0e7ea05bf6ea90742b78eade85f90ca5d`，共 234 份受控文件。新增的许可证、说明、打包入口和外层测试不改变内核目录。

2026-12-21 在 Windows x86-64、Python 3.11.5、Rust 1.80.0 GNU 上从独立目录验证。无需游戏安装。使用默认参考输入与公开综合开局。合成规则的局限性见[适用范围](../README.md#适用范围)和[原有实测边界](https://github.com/Halo103109/AOE2_BOT/blob/c6f2dacec339513c8d9e3f70888b15eb4763113a/docs/sim-release-r8.md)。

| 检查项 | 结果 |
|---|---|
| 模拟器自带测试 | 1,030 项中 1,028 项直接通过，两项可选无头浏览器集成测试用临时目录补跑通过，均覆盖桌面和移动视口 |
| 打包和隔离 | 10 项打包测试和 1 项独立解压运行测试通过 |
| 严格换边 | 四组指定战斗与四组常规对局，双向共 61,780 拍，8 对一致，16 份账目无错，8 组串并行一致 |
| 完整对照 | 4,200 秒上限，海岸二对一及分岛到时未决。完整 JSON 85,096 字节，与拆分前逐字节一致，SHA-256 为 `3979d797f37d20ea489588d2a266d89dcc0e16cf66ea3d82805383f6311d7852` |
| Rust | 50 项测试通过。另用 150 秒上限检查 8 种场景双向共 4,350 拍，Python 与 Rust 结果一致，另验 114 拍交互会话 |
| Python 安装包 | 用本机已有的构建工具离线打包，在空目录安装后复跑竞技场和 61 帧海岸回放，分别与源码结果逐字节一致 |

这些结果仅用于检查项目拆分的完整性。不能由此推断真人对局胜率。

## 复现步骤

在独立仓库根目录用 Python 3.11 以上版本。每次指定新的结果文件。纯 Python 的独立 ZIP 仅包含 `sim/` 和清单，Git 校验工具需在完整克隆中运行。发布给他人时附上根目录的 [MIT 许可证](../LICENSE)。

```sh
python -E -S -B -m unittest discover -s tests
python -E -S -B -m sim.acceptance --seed 17 --seconds 4200 --strict-mirror --output data/acceptance.json
python -E -S -B -m tools.sim_bundle --output build/sim.zip
python -E -S -B -m tools.sim_bundle --check build/sim.zip
```

无头查看器测试需要把 `SIM_VIEWER_CHROME` 设为本机 Chrome 可执行文件的绝对路径。可选内核用下列命令检查。最后两行将库路径换为本机刚编译的动态库。

```sh
cargo test --offline --manifest-path sim/native/Cargo.toml
cargo build --offline --release --manifest-path sim/native/Cargo.toml
python -E -S -B -m sim.native_check /absolute/path/to/library --seed 17 --seconds 150 --repeats 0 --mirror --combined --output data/native.json
python -E -S -B -m sim.native.unified_check /absolute/path/to/library --output data/native-unified.json
```

退出码 0 表示结果一致，且每个案例、方向与恢复阶段都真实执行了所需内核。退出码 3 表示结果一致但证据有缺口，见[覆盖证据](../sim/native/binding.md#覆盖证据)。

## 作为 Python 依赖

直接在源码目录运行无需安装。需要在其他应用中导入时，可用已经具备 setuptools 和 wheel 的本地环境生成纯 Python 安装包。运行时没有第三方包依赖。可选动态库须另行编译且显式指定。

```sh
python -m pip wheel --no-index --no-deps --no-build-isolation --wheel-dir dist .
python -m pip install --no-index --no-deps --find-links dist aoe2-sim==0.6.10
aoe2-sim arena --left knight:2 --right pikeman:3 --seconds 30 --seed 1
```

对外调用时由应用选择输出目录，批量训练宜由调用方统一分组、归档。原始记录、训练输入、个人路径和动态库不进入本仓库。
