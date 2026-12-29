# AOE2 Sim

**[打开实时演练 Studio](docs/studio.md)**　Windows 已配置用户双击 [Studio.cmd](Studio.cmd)。支持常规局、自由布兵、倍速、暂停干预、统计和回放。两个演练模式都要求本机核验过的联合转换档。

可离线运行的即时战略模拟器。适合研究常规对局、指定兵种对战和多人协同。无界面内核只需要 Python 3.11 以上版本的标准库，Rust 加速可选。Studio 另需 aiohttp 和本机转换档。准备完数据可独立运行，无需启动游戏、联网或安装训练框架。

下文保留早期研究用例。已配置转换档的工作区会拒绝混用历史示例的不同规则和机制。用单独的旧版检出目录复现实验。

[稳定候选 RC1 与独立验收](docs/stable-188329.md) · [开发路线图](ROADMAP.md) · [行为对照](docs/behavior-profile.md) · [外部脚本经济诊断](docs/worker-windows.md) · [精细战斗和弹道对照](sim/combat.md) · [模拟器改进清单与验收条件](docs/improvements.md) · [复现与版本](docs/package.md)

[原版 PER 与 XS 脚本的离线加载、扫描和兼容性边界](docs/script-host.md)

## 对局保存

默认保存到运行目录下的 `data/simulations/<类型>/`，按 UTC 时间和随机后缀生成新文件。未给 `--output` 时仍向标准输出写入结果，实际保存路径写到标准错误。不会覆盖同名文件。批量任务写一份包含各对局记录的 JSON。

- 只改本次输出文件可用 `--output D:/matches/first.json`，导出回放时文件扩展名用 `.html`。
- 只改本次数据根目录可用 `--data-dir D:/matches`。持久配置可将 [示例](.env.example) 复制为 `.env`，写入 `AOE2_DATA_DIR=D:/matches`。已有的同名系统环境变量优先。带空格的路径可用引号。相对路径从启动目录计算。
- `--stdout-only` 让 JSON 命令只输出到终端。三种命令行选项互斥。只导入 Python 模块或调用纯模拟函数不会触发保存。
- 自动保存适用于常规局、竞技场、场景、多方战斗、批处理、验收、矩阵运行、超时诊断及 2D 回放。交互存档和玩家视角导出仍需显式指定，避免把裁判数据混入公开视角。内置 `data/` 和本地 `.env` 已忽略。自选目录如位于版本库内，请自行确认其跟踪状态。

## 试用 0.6.10 的战斗机制

先运行 `python -E -S -B -m sim.viewer scenario sim/examples/crossfire.json --interval 0.1 --output data/viewer/crossfire.html`，打开生成的 HTML。该例用合成武器演示在途弹、穿透、误击、范围伤害和光环。[如何切换参数、核对命中与扣血](sim/combat.md)。常规对局和指定兵种对战可用同一份 `--systems` 文件。未指定时沿用既有算法，旧实验输入和战局记录都可保留。

## 第一场对战

在克隆后的仓库根目录运行。Windows 可将 `python` 换为 `py -3.11`。文件名已存在时请换一个名称。

```sh
python -E -S -B -m sim arena --left knight:4,archer:2 --right pikeman:6 --seed 17 --seconds 45 --trace
python -E -S -B -m sim match --terrain coast --teams 1,1,2 --strategies rush,balanced,boom --seconds 180 --seed 17 --data-dir data
python -E -S -B -m sim.viewer scenario sim/examples/shore.json --output data/viewer/shore.html
```

打开生成的 `data/viewer/shore.html` 即可查看地图、时间轴和统计。示例中的二对一可改为单挑、多方混战或其他组队。队伍、文明、兵种和控制器由调用者指定。[原始结果](data/README.md)写在本地，不随 Git 提交。

| 想做什么 | 文档 |
|---|---|
| 设置常规开局、胜负、队伍和兵种 | [使用说明](sim/README.md) · [多方战斗](sim/armies.md) · [地图](sim/landscape.md) |
| 接入控制器、保存、恢复和分支 | [交互会话](sim/session/README.md) · [玩家视野](sim/perspectives.md) · [PER 支持范围](sim/per/README.md) |
| 查看 2D 战局与数据 | [离线查看器](sim/viewer.md) · [资源与战损](sim/accounting.md) |
| 批量复现同一组实验 | [批处理](sim/batch.md) · [换边验收](sim/acceptance.md) · [规则预检](sim/preflight.md) |
| 构建可选 Rust 后端 | [编译与接口](sim/native/abi.md) · [Python 绑定](sim/native/binding.md) |
| 导出可重放核验的学习证据 | [证据与拒绝原因](docs/rl-training-eligibility.md) |
| 区分长局的真实终局、未决、超时和脚本错误 | [常规陆图长窗口诊断](docs/host-long-window-diagnostics.md) |
| 了解决定版数据的解析库、版本支持和导入建议 | [Genieutils 源码核对](docs/genieutils-research.md) |
| 了解 FreeAoE 的任务、采集与视野设计 | [FreeAoE 源码核对](docs/freeaoe-research.md) |
| 了解 openage 引擎哪些设计值得借鉴 | [Openage 源码核对](docs/openage-research.md) |
| 回归测试和离线打包 | [发布检查与 Python 安装包](docs/verification.md) · [版本与子模块](docs/package.md) |

## 适用范围

内置规则为可公开复核的参考参数。路径、碰撞、火力、经济和科技的近似会改变对局结果。完整实机校准仍待完成。模拟器的 PER 子集无法直接执行完整官方极限 AI 或 Immortal。结果仅适合在声明的规则、地图和控制器之间作比较。

本仓库包含引擎、参考规则、示例、测试、查看器和独立打包工具。游戏安装文件、转换后的私人数据、真实玩家记录、教师包和模型权重均由调用方自行保管。与 [AOE2_BOT](https://github.com/Halo103109/AOE2_BOT) 的 AI 研发分开维护。[MIT 许可](LICENSE)。
