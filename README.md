# AOE2 Sim

可离线运行的即时战略模拟器。适合研究常规对局、指定兵种对战和多人协同。Python 3.11 以上版本的标准库即可运行，Rust 加速可选。没有游戏安装、网络、训练框架或特定 AI 的依赖。

## 第一场对战

在克隆后的仓库根目录运行。Windows 可将 `python` 换为 `py -3.11`。文件名已存在时请换一个名称。

```sh
python -E -S -B -m sim arena --left knight:4,archer:2 --right pikeman:6 --seed 17 --seconds 45 --trace --output data/arena/first.json
python -E -S -B -m sim match --terrain coast --teams 1,1,2 --strategies rush,balanced,boom --seconds 180 --seed 17 --output data/matches/coast.json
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
| 回归测试和离线打包 | [发布检查与 Python 安装包](docs/verification.md) |

## 适用范围

内置规则为可公开复核的参考参数。路径、碰撞、火力、经济和科技的近似会改变对局结果。完整实机校准仍待完成。模拟器的 PER 子集无法直接执行完整官方极限 AI 或 Immortal。结果仅适合在声明的规则、地图和控制器之间作比较。

本仓库包含引擎、参考规则、示例、测试、查看器和独立打包工具。游戏安装文件、转换后的私人数据、真实玩家记录、教师包和模型权重均由调用方自行保管。与 [AOE2_BOT](https://github.com/Halo103109/AOE2_BOT) 的 AI 研发分开维护。[MIT 许可](LICENSE)。
