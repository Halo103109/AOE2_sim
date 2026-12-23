# 版本与 Git 子模块

[main](https://github.com/Halo103109/AOE2_sim) 维护可独立克隆、安装、测试的完整工程。所有模拟器开发在这里进行。[package](https://github.com/Halo103109/AOE2_sim/tree/package) 仅发布 `main` 下的 `sim/` 目录，让 [AOE2_BOT](https://github.com/Halo103109/AOE2_BOT) 直接把它检出到 `sim/`，保持模块名和目录结构。不要在发布分支直接开发。

## 首版基线

0.6.8 的[完整项目](https://github.com/Halo103109/AOE2_sim/tree/afc48bef5a3fb1e8087c159e9d6ae9966ef60394)与[包提交](https://github.com/Halo103109/AOE2_sim/tree/472b7a850337d50a9792ee9022a5e96c60543010)对应同一模拟器源树 `4308a6a0e7ea05bf6ea90742b78eade85f90ca5d`。包含 234 份文件，保留了原有模拟器的 218 个相关提交。复现实验要使用调用方锁定的提交，独立克隆本项目可以使用最新版本。

0.6.9 加入对局文件的自动保存、显式路径和本地设置。该版本改变命令行与文件布局。**不要直接用新文件覆盖历史实验锁定的版本。** 调用方在确认输出一致后单独决定何时更新引用。

0.7.0 增加[本机实时演练](studio.md)和转换档核验。安装包包含预编译的界面与许可说明。安装 `.[studio]` 可选依赖即可启用本机服务。转换数据、脚本包和回放仍留在使用者自己的目录。此版本不更新 Bot 历史实验锁定的子模块。

0.6.10 增加[精细战斗](../sim/combat.md)。新版本的 `--systems` 独立于 `--rules`，只有两者都保存才能完整复现自定义武器。历史训练项目的固定提交维持不变。需要新功能时使用独立仓库，记录实际提交与两份输入摘要。

## 维护方式

在干净、完整的主线克隆中验证测试、打包与换边后，使用 Git 自带的子树导出命令生成发布提交。检查源树相同且可以从远端已有的发布分支快进后再推送。以下命令使用 PowerShell。

```powershell
git fetch origin main package
$package = git subtree split --prefix=sim origin/main
if ($LASTEXITCODE) { throw "split failed" }
if ((git rev-parse "$package^{tree}") -ne (git rev-parse origin/main:sim)) { throw "tree mismatch" }
git merge-base --is-ancestor origin/package $package
if ($LASTEXITCODE) { throw "check publication history" }
git push origin "${package}:refs/heads/package"
```

使用方应在自己的提交里固定子模块版本，同时留存输入指纹与实验记录。仅升级本仓库不会自动更改已部署的 AI。
