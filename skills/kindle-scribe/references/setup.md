# 安装与版本

支持 Windows、Python 3.13+。USB 和书籍校验使用已安装的 Calibre。原生固定版式 MOBI 编译还需要用户已有的 KindleGen，可在安装时通过 `--kindlegen` 指定；插件不附带这个程序。没有原生编译器时仍可使用查书、PDF 转换、归档和账号功能。

```powershell
git clone https://github.com/Sanssssssssssssssss/kindle-scribe-toolchain.git
cd kindle-scribe-toolchain
python scripts/bootstrap.py --data-root 'D:/KindleLibrary' --install-skill
python skills/kindle-scribe/scripts/kindle.py doctor
```

已有工具目录可用 `--tools-root` 和 `--reuse-existing` 复用；不同 Git 版本的依赖不会被重置。工具使用 `dependencies.lock.json` 固定的仓库提交和下载摘要，Python 依赖记录在 `requirements/`。软件、模型和运行资料放在数据目录，不提交 Git。

本机配置位于 `%LOCALAPPDATA%/KindleTool/settings.json`。`KINDLETOOL_CONFIG` 可覆盖配置文件，`KINDLETOOL_HOME` 覆盖数据根目录，`KINDLETOOL_TOOLS` 覆盖依赖目录。兼容旧的 `KINDLETOOL_ROOT` 数据目录设置。账号登录在独立的浏览器资料中保存，不出现在发布包。

插件根目录包含可移植 `plugin.json`、兼容的 `.codex-plugin/plugin.json` 和技能。通过支持的 Codex CLI 可用 `codex plugin marketplace add Sanssssssssssssssss/kindle-scribe-toolchain --ref v2.1.0` 跟踪版本。桌面端重新载入后从对应来源安装。单独 skill 可由 bootstrap 安装，无需 Computer Use。

更新时先查看版本说明，再切换发布标签并运行 bootstrap。数据目录独立于插件缓存，升级不会迁移书库。依赖缺失、源站不可用、USB 未连接和设备界面未验证应分别报告。
