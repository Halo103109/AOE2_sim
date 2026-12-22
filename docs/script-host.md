# 离线检查 PER 和 XS

这个入口直接读取使用者有权使用的本地脚本。仓库只包含解释器和自写的微型测试。旧的 `sim.per.Controller` 保持原有行为。通过加载或单次扫描还不能证明脚本在模拟器中达到实机水平。

## 复现

在仓库根目录使用 Python 3.11 或以上版本和标准库。把 `PACKAGE` 换成本地目录或 ZIP。第二个路径是包内入口。两个根目录分别用于定位 `load` 和 `include`，都相对于包根。重复传入 `--define` 显式指定场景条件。ZIP 可用 `--sha256` 固定整个输入。

```sh
python -B -E -S -m unittest discover -s sim/tests -p "test_host*.py"
python -B -E -S -m sim.per.host inspect PACKAGE ai/start.per --per-root ai --xs-root xs --define DE-AVAILABLE --define DIFFICULTY-EXTREME
python -B -E -S -m sim.per.host isolated PACKAGE ai/start.per --per-root ai --xs-root xs --define DE-AVAILABLE --define DIFFICULTY-EXTREME
```

- `inspect` 展开活动分支和依赖，报告摘要、操作频数、重定义次数、未绑定的操作和未解析的 XS 调用。规则编号从 0 开始，文件行号从 1 开始。它检查指令名、用途和部分参数数量，无法证明参数取值、执行顺序和引擎行为相同。
- `isolated` 在游戏时间 0 执行寄存器、时钟和 XS。遇到外部服务、无效地址、无限跳转或未知操作时返回非零并定位首个失败点。加载器拒绝依赖逃逸、大小写重名、路径循环、损坏的条件分支和超过预算的输入。ZIP 只读取内存，不解压。

## 执行边界

每席一台 `Machine`，只共享不可变的展开结果。一个扫描内的条件副作用对后续指令可见。出错时整次扫描丢弃，之前成功扫描的状态仍保留。固定种子供本地复核。时钟调度、取整、随机序列、相对跳转和常量重定义仍需用实机脚本逐项标定。当前同名常量以最后一次活动定义为准。未写目标寄存器读作 -1，战略数默认为 0。

XS 支持基础类型、函数、选择、循环、数值运算、整型数组和同步寄存器接口。没有系统调用、网络或任意文件读写入口。越界数组读取计入 `default_reads`，非法写入会中止。诊断记录保存在限长的席位私有内存。未知函数、跨席切换和执行预算耗尽都会报错。运行不可信的大型输入时仍应使用独立进程和操作系统资源限制。

## 固定本机样本

使用 DE、极限、阿拉伯、低资源、黑暗时代、随机地图、英国、微型地图八个条件，未额外传入胜利条件。这是显式探针输入，实机可能启用其他分支。

| 本机样本 | 展开规则 | 依赖含入口 | XS 函数 | 仅寄存器扫描首次需要外部服务 |
| --- | ---: | ---: | ---: | --- |
| AB-Core 0.6.0 | 8715 | 1 | 0 | 3628 up-add-point |
| AB-NetK 0.7.5 | 9254 | 2 | 15 | 3628 up-add-point |
| Immortal v0.10f 镜像 | 9736 | 1 | 0 | 3573 up-add-point |
| Rehoboam 1.80k 包 | 8872 | 1 | 0 | 0 current-age |
| 本机官方 PromiDE | 6544 | 26 | 6 | 10 up-set-target-point |

Immortal 仅核对镜像摘要。Rehoboam 包内头部标记 1.80f，与包名有差异。两者都不代表经过作者认证。未随模拟器分发脚本。

命令行为参考 [AI Scripting Reference](https://airef.github.io/)、[官方 87863 更新](https://www.ageofempires.com/news/age-of-empires-ii-definitive-edition-update-87863/) 和 [XS 入门](https://ugc.aoe2.rocks/general/xs/beginner/)。表中数字来自本机输入，不能作为对战结果或训练标签。
