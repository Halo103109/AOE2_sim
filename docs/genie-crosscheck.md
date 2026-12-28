# Tapsa 只读字段对照

2026-12-26 UTC 复核[建议 6](genieutils-research.md#建议)。**只跑了自造样本**。Build 188329 对应的 `VER 8.9` 是本次格式边界，未读取真实 DAT，未验证游戏行为。格式变化时先停，人工复核两端源码、版本映射和样本后再调整试验。对照结果不改变任何准入记录。

## 来源和构建

- [Tapsa/genieutils](https://github.com/Tapsa/genieutils/tree/e7fcf4b6bd9cbdf0a6eb71442a43c9a0b4fd150c) 的 `HEAD → master` 与报告固定提交相同，提交日期为 2026-12-18。核查时无 Git 标签，[Releases](https://github.com/Tapsa/genieutils/releases) 为空，按提交复现。对端为 [genieutils-py 0.1.2](https://github.com/SiegeEngineers/genieutils-py/tree/e1ff9db0b11442587b96f1a65ffdb972cff2d9fc) 的 `release/0.1.2`。完整 SHA 见命令。
- [C++ COPYING](https://github.com/Tapsa/genieutils/blob/e7fcf4b6bd9cbdf0a6eb71442a43c9a0b4fd150c/COPYING) 和 [Python LICENSE](https://github.com/SiegeEngineers/genieutils-py/blob/e1ff9db0b11442587b96f1a65ffdb972cff2d9fc/LICENSE) 为 LGPL v3，C++ 的 DatFile 文件头允许 v3 或更高。本地编译、分进程运行。MIT 仓库只放自写调用代码，不带库、移植实现或链接产物。若要分发，另审 LGPL 的声明、源码和重新链接要求。
- [全库 CMake](https://github.com/Tapsa/genieutils/blob/e7fcf4b6bd9cbdf0a6eb71442a43c9a0b4fd150c/CMakeLists.txt) 要求 ≥3.11。实测 3.28.3 在临时目录执行 `cmake -S cpp -B normal -DGUTILS_TEST=OFF -DGUTILS_TOOLS=OFF -DCMAKE_CXX_STANDARD=17`，找到 Zlib、LZ4、Boost.Iostreams 1.83（最低 1.55）和 Iconv。生成阶段第 171 行缺 `../pcrio/pcrio.c`。该提交的 `.gitmodules` 指向 `extern/pcrio`，`git -C cpp ls-tree -r HEAD` 没有对应 gitlink。下列命令只编译未修改的 DAT 和文件读写模块，不需要语言库或图形模块。

从模拟器根目录执行，使用 Linux Bash、Git、C++17、Zlib 开发文件和 Python ≥3.11。实测 Ubuntu 24.04 x86-64、G++ 13.2.0、Zlib 1.3、Python 3.12.3。远端缺构建工具，仅将 Ubuntu 公开包按本机包索引 SHA-256 核验后用 `dpkg-deb -x` 解到临时前缀，没有系统安装。已具备工具链时直接运行以下命令。取源码后可断网。

```bash
set -eu
repo=$PWD
work=$(mktemp -d)
cd "$work"
export TMPDIR="$work"
cpp=e7fcf4b6bd9cbdf0a6eb71442a43c9a0b4fd150c
py=e1ff9db0b11442587b96f1a65ffdb972cff2d9fc
git ls-remote --symref https://github.com/Tapsa/genieutils.git HEAD 'refs/tags/*'
git ls-remote https://github.com/SiegeEngineers/genieutils-py.git refs/tags/release/0.1.2
checkout_source() {
    git init -q "$1"
    git -C "$1" fetch --no-tags --depth 1 "https://github.com/$2.git" "$3"
    git -C "$1" checkout -q --detach "$3"
    test "$(git -C "$1" rev-parse HEAD)" = "$3"
}
checkout_source cpp Tapsa/genieutils "$cpp"
checkout_source py SiegeEngineers/genieutils-py "$py"
mkdir objects
cd objects
"${CXX:-g++}" -std=c++17 -I../cpp/include -c ../cpp/src/{file,dat,dat/unit}/*.cpp
"${CXX:-g++}" -std=c++17 -Wall -Wextra -Werror -isystem ../cpp/include \
    "$repo/tools/genie_crosscheck.cpp" ./*.o -lz -o "$work/probe"
cd "$repo"
GENIE_PROBE="$work/probe" PYTHONPATH="$work/py/src" \
    python3 -S -B -m unittest -v tests.test_genie_crosscheck
```

## 可复核结果

[测试](../tests/test_genie_crosscheck.py)用空地形、稀疏单位槽和自定数值拼字节，未用任一解析器写回生成输入。`sample()` 正例为 96,306 字节，压缩前 SHA-256 为 `919787796d84187bee32ec3dbf49beca38f8bb282f61fa083d9b3e4b5d2fd14b`。上述 5 项通过。未指定 `GENIE_PROBE` 时只跑两个 Python 保护测试，跳过三项双端试验。

| 输入 | 观察 |
|---|---|
| raw DEFLATE 包裹的 `VER 9.0\0` | 直接试探时 Tapsa 打印 `Aborting` 后正常返回，文明、效果、科技数均为 0。[探针](../tools/genie_crosscheck.cpp)退出 2，标准输出为空 |
| 8.9 空表，或有表但指定的资源槽指针为 0 | 均退出 2，无部分结果。空指针在 C++ 侧仍占一个默认对象槽 |
| 两个文明槽、四条冲车记录、一个资源对象、两个效果槽和一项科技 | 54 行一致，包括同类攻击 `(4,-7), (4,19)`、装甲 `(12,-2)`、两个训练地点、科技 0 指向效果 1、研究费用及地点 |
| 仅把资源对象第一项存量的 Flag 换成 `0xff` | 对照按预期报差异。[Python 的 b](https://github.com/SiegeEngineers/genieutils-py/blob/e1ff9db0b11442587b96f1a65ffdb972cff2d9fc/src/genieutils/unit.py#L8-L26) 读成 −1，[Tapsa 的 uint8_t](https://github.com/Tapsa/genieutils/blob/e7fcf4b6bd9cbdf0a6eb71442a43c9a0b4fd150c/include/genie/dat/Unit.h#L239-L242) 读成 255。保留差异，真实文件是否使用高位未知 |

## 授权电脑上的抽查

1. 在仓库外的非同步目录保留 Build、文件摘要、两端提交和本地结果。仅使用已有流程核验过的同一份输入，在本地 Python 会话中取原始解压字节 `raw` 及其尚未转换的 `dat` 对象。不要用 `to_bytes()` 代替原始输入，不用 `-O`。路径、数据、输出和差异均不上传。
2. 用上面的 `$work/probe` 绝对路径设置 `probe`，按实际文明槽 `c` 以及已确认的 Gaia 资源对象槽 `r` 重复调用。两者均从零计。下式只向本地子进程的标准输入传送用 raw DEFLATE 重新封装的原始字节。

   ```python
   from tools.genie_crosscheck import compare
   rows = compare(probe, raw, dat, civ=c, resource=r)
   print(*rows, sep="\n")
   ```

3. [Python 端](../tools/genie_crosscheck.py)先限定八字节头和对象版本。[C++ 端](https://github.com/Tapsa/genieutils/blob/e7fcf4b6bd9cbdf0a6eb71442a43c9a0b4fd150c/src/dat/DatFile.cpp#L88-L109)从 `GV_C2` 进入识别，返回后必须同时得到 `VER 8.9` 和 [GV_C32](https://github.com/Tapsa/genieutils/blob/e7fcf4b6bd9cbdf0a6eb71442a43c9a0b4fd150c/include/genie/Types.h#L115)。空关键表、缺槽、ID 错位、异常、超时（120 秒）、非零退出或逐行差异均停止。不要直接喂截断流给上游解压器。此试验不检查 C++ 是否恰好读完，不替代原有完整性校验。
4. 按下表复核。行保留原序、重复项、负数和哨兵，浮点用 9 位有效数字。两个解析器同源，一致仅表示这些字段的读法相符。试验结束后删除本次临时目录。

| 证据 | 核对范围与边界 |
|---|---|
| `civ`、`ram` | 文明树与团队效果 ID，逐槽核对 1258、35、422、548 的类型、类、CopyID、BaseID、启禁位、生命和速度。列举顺序不代表升级顺序。DE [不读 DAT 的 UnitLines](https://github.com/Tapsa/genieutils/blob/e7fcf4b6bd9cbdf0a6eb71442a43c9a0b4fd150c/src/dat/DatFile.cpp#L224-L228)，另核同 Build 的 `unitlines.json` 顺序及各文明科技树的时代和可用性，不合并 1258 与 35 |
| `ram` 末列、`attack`、`armour`、`cost`、`train` | 基础装甲、Type50 攻防各条的类和量、三槽费用的类型/量/标志、所有训练地点的建筑 ID/时间/按钮/热键。地点声明不能证明可训练 |
| `command`、`tech`、`requires`、`research_cost`、`research` | 列出 A 或 B 命中四编号的效果槽、命令序号、Type/A/B/C/D，再按 EffectID 反查科技槽、文明、前置数量与列表、费用及各研究地点。单查 Type 3 的 A→B，包括是否有 1258→35。其余命中仅为候选，缺边、未知操作或触发条件均不得补猜 |
| `object`、`storage` | Gaia 槽、类型、类、生命、死亡对象、容量、衰减、采集组、阻挡类型与类、碰撞 X/Y，以及三项存量的类型/量/标志。死亡对象另按 ID 查。无法由声明推出地图实际存量、耗尽或尸体变化、采集速率及可达性 |
