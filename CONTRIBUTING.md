# 贡献指南

从 [README](README.md) 运行九页样例，先复现要改的行为。提交说明写清使用场景、改动、验收结果和仍需实机确认的部分。故障反馈请附版本号、命令、退出码和脱敏后的 `error.code`。

## 找到入口

| 位置 | 职责 |
| --- | --- |
| `kindle.py`、`kindletool/paths.py` | CLI 分派和目录解析，支持独立配置与数据目录 |
| `kindletool/tasks/` | 任务计划、阶段切换、恢复、进度和交付证据 |
| `kindletool/comics/`、`kindletool/library/` | 分册与校验、书库记录、更新查询和归档 |
| `kindletool/device/` | 设备盘点与传输，实机验证前先确认设备和授权范围 |
| [技能](skills/kindle-scribe/SKILL.md)、`docs/` | Agent 的操作边界和使用文档 |
| `tests/`、`scripts/` | 隔离测试、安装、验收与打包 |

## 在 Windows 上验证

在仓库根目录打开 PowerShell，使用 Python 3.13 或 3.14。将测试环境和输出放在独立目录，避免复用正在阅读的书库。

```powershell
$work = Join-Path $env:TEMP ([guid]::NewGuid())
python -m venv "$work/venv"
$py = Join-Path $work 'venv/Scripts/python.exe'
& $py -m pip install -r requirements/runtime.txt -r requirements/desktop.txt -r requirements/development.txt
& $py -X utf8 scripts/check_docs.py
```

- 文档变更先核对示例命令，再运行上面的离线检查。它检查相对链接、图片、标题锚点与双语入口，外站状态另行核对。
- 行为变更先跑相关用例。例如 `& $py -X utf8 -m unittest discover -s tests -p test_updates.py`。涉及错误恢复时覆盖失败后重跑、授权范围和已有输出。
- 跨模块改动执行 `& $py -X utf8 scripts/accept.py run --suite --work "$work/suite"`。每次验收用新目录。测试数据使用自制页面和模拟设备，验收范围见[验证说明](docs/verification.md)。

## 发布前

1. 同步 `kindletool/paths.py`、`plugin.json`、`.codex-plugin/plugin.json` 的版本，补充[更新记录](CHANGELOG.md)、双语 README 和受影响的技能说明。新增依赖固定版本或摘要，记录[来源和许可](THIRD_PARTY_NOTICES.md)。
2. 按[安装说明](skills/kindle-scribe/references/setup.md)准备原生工具，在验收环境执行 `& $py -m pip install -r requirements/comics.txt`。运行 `& $py -X utf8 scripts/accept.py run --suite --native --work "$work/native"`，并用 skill-creator 的 `quick_validate.py` 校验 `skills/kindle-scribe`。
3. 执行 `git diff --cached --stat` 和 `git diff --cached --check`，逐项审阅暂存内容。账号会话、设备标识、私人书目、原图、个人回执及工具二进制文件只留本地。
4. 从已审阅的干净提交运行 `& $py -X utf8 scripts/build_release.py --output "$work/release"`。检查 `SHA256SUMS` 和 `release-manifest.json`。解压到独立目录，用全新环境仅装运行和桌面依赖，运行文档检查及 `scripts/accept.py run`。完整命令见 [Windows CI](.github/workflows/verify.yml)。
