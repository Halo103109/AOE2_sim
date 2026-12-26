# 独立审查：PER+XS 严格验收入口

- 对应工单：#12
- 基线：`1a6055459985c6581eb00af166b3e605643bf37d`（审查时与 `origin/main` 一致）
- 范围：`sim/acceptance.py`、`sim/tests/test_acceptance.py`、`sim/tests/test_host_accept.py`、`docs/script-host.md`，以及入口实际调用的 `sim/per/` 加载器、解释器、探针和控制器
- 性质：只审查。未改功能代码，未改测试，本文件是唯一新增内容。等待人工审核

## 结论

**主路径 PASS，但有 3 项中等缺陷，建议修复后再把 `passed` 当作可靠的准入信号。**

自写脚本从 PER 调用 XS、发令、扣费到完工的路径可用。缺失 XS、未知指令、近似操作和静态缺项都没有被误判为通过。已有回归全部通过。缺陷集中在三处边界：注释解析、XS 全局初始化的异常、两遍一致性的比较范围。

| 编号 | 严重度 | 位置 | 问题 |
| --- | --- | --- | --- |
| D1 | 中 | `sim/per/host_loader.py:171` | 注释内含特殊换行符时，其后的文字被当成代码执行，`strict` 可返回 `passed` |
| D2 | 中 | `sim/per/xs_host.py:133-143`、`sim/per/host_accept.py:101`、`sim/per/host.py:181` | XS 全局初始化的运算或类型错误逃出 `accept()`。类型错误使 CLI 没有 JSON 报告 |
| D3 | 中 | `sim/per/host_accept.py:63-68`、`:105-124`、`:169` | 两遍寄存器不同仍可报告 `identical=true` 和 `passed` |
| D4 | 低 | `sim/per/host_vm.py:346-351`、`sim/per/host_accept.py:105-124` | 被跳过的除零写入不出现在验收报告中 |
| D5 | 低 | `sim/acceptance.py:249`、`:258-266` | 输出路径不可写时，跑完全部对局才报错，结果丢失 |
| D6 | 低，待标定 | `sim/per/xs_host.py:21-22` | XS 的 `%` 使用 Python 的负数取余规则，未作声明 |

没有发现严重级别的问题。

## 缺陷详情

### D1 注释内的特殊换行符会让后文变成代码

加载器用 `str.splitlines()` 分行。它除了 `\n`、`\r`，还会在 `\x0b`、`\x0c`、`\x1c` 至 `\x1e`、`\x85`、`U+2028`、`U+2029` 处断行。`;` 注释因此提前结束。

- 复现：`; note<U+2028>(defrule (true) => (train villager) (disable-self))`。用上述 8 种分隔符各试一次，均展开成 2 条规则并返回 `passed`，训练指令被接受。换成普通空格时为 1 条规则、`inconclusive`。CLI 同样以退出码 0 通过。
- 影响：被注释掉的规则会执行，文件行号也会偏移。真实脚本中出现概率不高，但结果是误通过。实机如何处理这些字符未验证。
- 建议：只按 `\r\n`、`\n`、`\r` 分行，补一条注释回归。

### D2 XS 全局初始化错误没有变成失败用例

`XS.call` 会把 `ArithmeticError`、`TypeError` 等转成 `ScriptError`，`XS.__post_init__` 执行全局初始化时没有这层转换。`_run` 只捕获 `ScriptError`。

| 输入 | `accept()` | `strict` CLI |
| --- | --- | --- |
| `int a = 1/0;` | 抛出 `ZeroDivisionError` | 退出码 1，`stage` 为 `load`，没有输入摘要 |
| `bool a = "x" < 1;` | 抛出 `TypeError` | 退出码 1，标准输出为空，标准错误为 traceback |
| `int a = `（语法错误，对照） | `failed`，`stage` 为 `setup` | 同左 |

相同的除零和类型错误写在函数体内时，会正确报告为 `failed`、`stage=scan`。

- 影响：没有误通过，退出码仍非零。但自动化读不到 JSON，除零还被误标为加载失败。
- 建议：在 `XS.__post_init__` 中做与 `XS.call` 相同的转换，补两条 `setup` 用例。

### D3 两遍一致性没有比较脚本内部状态

比较的摘要包含规则步数、触发序列、XS 次数、指令、轨迹、完工和库存，不含目标寄存器、战略数、定时器、XS 全局变量与数组。

- 复现：沿用现有测试的方法，用 `patch` 让两遍使用不同种子，脚本把随机数写入目标 1。两遍终值分别为 2202 和 927，报告仍为 `passed`、`identical=true`。加上 `up-log-data` 后变为 `diverged`。
- `test_unstable_repeat_is_reported` 恰好带有 `up-log-data`，所以没有暴露这个盲区。
- 影响：尚未影响指令的状态漂移会漏报。没有发现正常运行中实际存在漂移，这是检测能力不足。
- 建议：`sim/per/host_restart.py:37` 已有覆盖这些状态的 `machine_digest`，可把它并入每遍的摘要。

### D4 除零跳过在验收报告中不可见

`(up-modify-goal 1 c:/ 0)` 在 `strict` 下跳过写入并继续，报告为 `passed`，`open_points` 为空。这一语义在 `docs/script-host.md:367` 有说明和依据，不算误判。问题是文档要求通过 `operation_counts` 复核次数，而验收报告没有这个字段。建议输出 `skipped-goal-division` 的次数。同一位置的 `z/` 会按预期失败。

### D5 输出路径的问题发现得太晚

`main` 开跑前只检查目标文件是否存在。父路径是普通文件时，`--seconds 1` 也要跑完全部项目，然后以退出码 2 结束，结果没有保存或打印。对 4,200 秒的完整验收代价较大。建议开跑前验证父目录，写入失败时把结果送到标准输出。

### D6 XS 负数取余未标定

`(0-7) % 3` 得到 2。同一仓库的 PER `mod` 向零截断，对应结果为 -1。没有实机证据判断 XS 应取哪一种，因此不断言结果错误。建议实机标定，确认前在文档中声明，或在严格模式下把负操作数列为未决项。

## 按重点核对

| 重点 | 结果 | 依据 |
| --- | --- | --- |
| 脚本加载 | 有缺陷 D1 | 目录包和内存包可加载，依赖逃逸、重名、循环等由已有测试覆盖。只用了自写脚本 |
| 严格、近似、拒绝的边界 | PASS | `strict` 拒绝三种辅助选项；近似在 `strict` 失败，在 `diagnose` 只得到 `diagnostic`；拒单和提前结束均为 `inconclusive` |
| 错误是否被吞掉 | 部分通过，见 D2、D4 | 函数体除零、类型错误、死循环、无限递归、日志未关闭、跨席切换均为 `failed`；较晚的失败会保留之前的证据 |
| 命令支付 | PASS | 村民扣 50 食物，房屋扣 25 木材，各完工一次。两次训练中一次因住房不足被拦截，只扣一份费用 |
| 状态可重放 | PASS，检测能力见 D3 | 含可变 XS 全局变量和随机数的双席对局，经重放恢复和直接快照恢复后续跑，三份报告一致；`strict` 在不同哈希种子的两个进程中输出一致 |
| `sim/acceptance.py` | PASS，见 D5 | 人为制造账目不平时退出码为 1，8 行全部列入 `accounting_errors` |

## 使用 `passed` 时应知道的限制

以下行为多数已有文档说明，不计为缺陷。

- `sim/acceptance.py` 使用旧的 PER 子集控制器，**不执行 XS**。PER+XS 的严格入口是 `python -m sim.per.host strict`。两者的通过不能互相替代。
- 发令前拦截不影响状态。脚本每次扫描都因时代不足而被拦截时，只要有另一条指令被接受，仍为 `passed`。
- 未执行到的规则只检查操作名和参数数目。未触发的非法参数、越界跳转、除零近似和未声明的 XS 变量都不会阻止通过。
- `--seconds` 默认为 0，只扫描一次。启用终局模块后，只有一条 `resign` 的脚本在 0 秒时窗内也会 `passed`。建议准入时要求最短时窗并检查 `completion`。
- 同名常量以最后一次定义为准，也作用于之前的规则。验收报告不提示重定义，需查看 `inspect`。
- `test_host_accept.py` 没有覆盖 `ended-early` 和 `rejected-orders`。本次手工核对二者有效，其中拒单为注入的回执。建议补充测试。

## 测试结果

环境：Linux，Python 3.12.3，只用标准库。

| 命令或项目 | 通过 | 跳过 | 失败 |
| --- | ---: | ---: | ---: |
| `python3 -B -E -S -m unittest -v sim.tests.test_acceptance sim.tests.test_host_accept` | 26 | 0 | 0 |
| `python3 -B -E -S -m unittest discover -s sim/tests -t . -p "test_host*.py"` | 402 | 0 | 0 |
| `python3 -B -E -S -m unittest discover -s sim/tests -t . -p "test_per*.py"` | 40 | 0 | 0 |

第二行包含第一行中的 `test_host_accept`，数字不可直接相加。

`python3 -E -S -B -m sim.acceptance --seconds 90 --strict-mirror --summary` 退出码为 0：16 行对局，8 组换边结果全部一致，8 组批处理对照一致，无账目错误。`full` 为假，90 秒内未见科研、常规局伤害和跨岛运输，这符合冒烟检查的定位。

## 未验证范围

- **缺真实规则、缺授权教师脚本**：没有读取私有游戏资源、转换档或第三方脚本，也没有启动游戏。`docs/script-host.md` 中本机样本的数字未复核。
- 与实机的语义一致性，包括 D1 的换行处理和 D6 的取余。
- 4,200 秒的完整验收、Windows、其他 Python 版本、Rust 后端和 Studio。
- 未运行 `sim/tests` 的其余测试和根目录 `tests/`。

## 复现脚本

保存到仓库外的文件，在仓库根目录用 `python3 -B -E -S 文件路径` 运行。

```python
import sys
sys.path.insert(0, ".")
import itertools
from unittest.mock import patch
from sim.per import host_accept
from sim.per.host_accept import accept
from sim.per.host_probe import probe
from sim.tests.test_host_vm import script

T = "(defrule (true) => (train villager) (disable-self))"
# D1
for sep in ("\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029", " "):
    r = accept(script("(defrule (true) => (do-nothing))\n; note" + sep + T + "\n"))
    print("D1", ascii(sep), r["status"], r["inputs"]["rules"])
# D2
for xs in ("int a = 1/0;", 'bool a = "x" < 1;', "int a = "):
    try:
        r = accept(script(T, xs + " void G(){}"))
        print("D2", xs, r["status"], r["first_failure"]["stage"])
    except Exception as e:
        print("D2", xs, "escaped", type(e).__name__)
# D3
for tail in ("", "(up-log-data 0 0 g: 1)"):
    seeds = itertools.count(1)
    p = script("(defrule (true) => (generate-random-number 9999)"
               "(up-get-fact random-number 0 1)" + tail + ")" + T)
    with patch.object(host_accept, "probe", lambda p, **o: probe(p, **dict(o, seed=next(seeds)))):
        r = accept(p, seconds=1)
    print("D3", bool(tail), r["status"], r["repeat"]["identical"])
# D4
r = accept(script("(defrule (true) => (set-goal 1 5) (up-modify-goal 1 c:/ 0))" + T))
print("D4", r["status"], r["open_points"], "skipped" in str(r))
# D6
for want in (2, -1):
    r = accept(script('(defrule (true) => (xs-script-call "G") (disable-self))'
                      f"(defrule (goal 1 {want}) => (train villager) (disable-self))",
                      "void G(){xsSetGoal(1, (0-7) % 3);}"))
    print("D6", want, r["status"])
```

基线上的输出要点：D1 的 8 种特殊分隔符均为 `passed 2`，空格为 `inconclusive 1`；D2 前两项为 `escaped`，第三项为 `failed setup`；D3 依次为 `passed True`、`diverged False`；D4 为 `passed [] False`；D6 依次为 `passed`、`inconclusive`。
