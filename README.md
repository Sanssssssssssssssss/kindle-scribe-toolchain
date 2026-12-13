# Kindle Scribe Toolchain

用一句「想看哪部漫画」或「哪本看完了」，调用可版本管理的 CLI、Skill 和插件，完成查找、分册、超分、传书、标签及归档。

支持 Windows、Python 3.13+。USB 和格式校验需要 Calibre；原生固定版式 MOBI 还需要用户已有的 KindleGen。设备保持原厂注册即可使用 USB 和账号标签；KC/SSH 是已有运行环境的可选入口。

## 安装

```powershell
git clone https://github.com/Sanssssssssssssssss/kindle-scribe-toolchain.git
cd kindle-scribe-toolchain
python scripts/bootstrap.py --data-root 'D:/KindleLibrary' --install-skill
python skills/kindle-scribe/scripts/kindle.py doctor
```

已有依赖可加 `--tools-root <目录> --reuse-existing`；其他亚马逊站点用 `--site us` 或 `--site jp`。原生编译器可通过 `--kindlegen <程序路径>` 指定。bootstrap 将工具装入数据目录，账号会话留在本机，书库不会写入插件缓存。

`skills/kindle-scribe/scripts/kindle.py` 自动选择项目运行环境；下列简写 `python kindle.py` 适用于已安装所需 Python 依赖的源码环境。也可以将脚本路径替换为技能入口。

## 从漫画到设备

先搜索，选定作品标识和版本。下例会下载选定分组并在电脑上生成已校验的合订本。完成后重复同一条 `fetch` 可离线校验，无需再次请求源站。

```powershell
python kindle.py manga search '作品名'
python kindle.py manga source comic '作品标识' --json
python kindle.py manga pipeline fetch '作品标识' --group default --job 'reading/jobs/作品-v1'
python kindle.py manga pipeline status --job 'reading/jobs/作品-v1'
```

如需同时传书和打标签，接好设备后在 `fetch` 后加 `--install --tags`。已经建好任务时，使用 `manga pipeline run --job <任务目录> --install --tags`。可用 `--limit 2` 只取前两章，完整版本另建任务。

已有本地页图或压缩包时可以分步操作。

```powershell
python kindle.py manga pipeline plan --input 'inbox/pages/所选作品/正篇' --title '作品名' --author '作者' --job 'reading/jobs/本地作品'
python kindle.py manga pipeline build --job 'reading/jobs/本地作品'
python kindle.py manga pipeline install --job 'reading/jobs/本地作品'
python kindle.py manga pipeline tags --job 'reading/jobs/本地作品'
```

查找接口复用带来源记录的轻量适配器，源站域名可配置。章节和页面按数字排序；任务锁定源文件摘要，默认每本不超过 900 页、350 MiB 资源，保留作者、封面和章节目录。默认原页序、向左划下一页、无裁边；需要时在 `plan` 加 `--upscale`、`--crop 1`。单个章节超过预算会停止并要求先拆分。

`build` 可断点重跑，编译后检查封面、作者、原生目录、图片解码和文件摘要。`install` 逐本回读，不清理其他书；`run --install --tags` 可连续执行已规划任务。标签的账号回读与设备联网同步后的显示分别记录，完整目录入口为「#所有标签」。

## 阅读与维护

```powershell
python kindle.py reading want '作品名'
python kindle.py reading find '作品名'
python kindle.py reading finish '作品名 - 01 卷01-04'
python kindle.py tags local sync --apply
python kindle.py reading sync
python kindle.py device status
```

看完整个文件才归档该册；只有明确读完整套才加 `reading finish --series`。归档包含书籍和可读出的 `.sdr`，校验后清理本机；原生标签清理会保留未读本地成员和账号成员。云端下载的移除与永久删除分开处理，后者必须有对应范围的明确授权。

`comic <文件> --profile KS` 提供 PDF 转换，`manga epub-upscale <文件> --plan` 预检 EPUB 超分。旧仓库接口保留在 `manga loader` 和 `manga epub-upscale --legacy`。USB 能读出容量；原厂 Wi-Fi 浏览器可配合 `library add`、`wifi` 传书，尚无任意远程文件管理接口。

## Skill 与插件

根目录 `plugin.json` 是可移植插件清单，`.codex-plugin/plugin.json` 提供 Codex 兼容信息，`.agents/plugins/marketplace.json` 指向本插件。

```powershell
codex plugin marketplace add Sanssssssssssssssss/kindle-scribe-toolchain --ref v2.1.0
```

桌面端重新载入后从该来源安装；bootstrap 也可独立安装 `kindle-scribe` skill。打包方式遵循 [OpenAI 插件文档](https://developers.openai.com/plugins/build/plugins)。

## 版本、数据与验证

代码版本在 `kindle_paths.py` 和两个插件清单中保持一致。依赖仓库固定到 `dependencies.lock.json` 的提交，Python 依赖固定在 `requirements/`；模型包及便携解包程序校验 SHA-256，旧仓库修复保存在 `patches/`。开发检查先安装 `requirements/development.txt`。

配置位于 `%LOCALAPPDATA%/KindleTool/settings.json`。`KINDLETOOL_HOME`、`KINDLETOOL_TOOLS`、`KINDLETOOL_CONFIG` 可覆盖本机位置。书籍、任务、备份、账号状态和测试产物均不进入 Git 或发布包。

```powershell
python -m unittest discover -s tests -p 'test_*.py'
python scripts/smoke_native.py --output '<独立测试目录>'
python scripts/benchmark_native.py --baseline '<旧版源码目录>' --output '<新测试目录>'
python scripts/build_release.py --output '<发布目录>'
```

[详细工作流](skills/kindle-scribe/SKILL.md) · [验证范围](docs/verification.md) · [更新记录](CHANGELOG.md) · [第三方来源](THIRD_PARTY_NOTICES.md)
