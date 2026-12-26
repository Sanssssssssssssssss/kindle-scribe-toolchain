# 安装与排障

支持 Windows 和 Python 3.13 或 3.14。使用包含 `kindle.py`、`kindletool/`、`skills/` 的完整仓库或发布包。只有技能目录时需要用户有权访问的完整插件。无需先安装旧漫画项目。

在仓库根目录运行以下 PowerShell 命令。安装会写入当前用户配置。没有配置时可用独立的书库目录。

```powershell
$library = Join-Path $env:USERPROFILE 'KindleLibrary'
python scripts/bootstrap.py --data-root $library --features desktop
$cli = (Resolve-Path skills/kindle-scribe/scripts/kindle.py).Path
python $cli doctor --require desktop
$homeDir = (python $cli doctor | ConvertFrom-Json).data_root
```

| 需要的能力 | 安装选项 | 检查 |
| --- | --- | --- |
| 页图到 PDF、搜索、下载 | `--features desktop` | `doctor --require desktop`、`doctor --require source` |
| 原生漫画 | `--features comics,desktop --kindlegen <已有程序路径>`，另装 Calibre | `doctor --require native` |
| 选择性 2 倍超分 | 在 features 中加 `upscale`、`realcugan` 或 `realesrgan` | `doctor --require waifu2x` 或对应引擎名 |
| 账号标签 | 在 features 中加 `account`，按实际站点配置 | 首次交互登录由用户完成 |
| 旧项目接口、KC | 分别选 `legacy`、`kc` | 仅对应流程需要 |

`--install-skill` 可选，安装到当前用户技能目录。复用工具时传 `--tools-root` 和 `--reuse-existing`。不要为完成本机任务去注册设备、授权账号或安装旧项目。

配置默认在 `%LOCALAPPDATA%/KindleTool/settings.json`。可用 `KINDLETOOL_CONFIG` 隔离配置，`KINDLETOOL_HOME` 和 `KINDLETOOL_TOOLS` 分别覆盖数据和依赖目录。跨工作目录使用技能入口的绝对路径。缺少原生编译器时报告缺失项，需要本机阅读可先交付 PDF。

## 外置书库

先查 `python $cli library storage` 的 `data_root`、`tools_root`、`free_bytes` 和 `protected`。等待写入结束，按[迁移步骤](../../../docs/guide.md#5-把书库放在外置盘)复制并逐文件校验，保留本机工具。连接时使用常规配置，避免 `KINDLETOOL_HOME` 和 `KINDLETOOL_ROOT` 覆盖。

- 首次绑定已校验且没有标识的书库，执行 `python $cli library storage --attach $target --init`。`$target` 指向新书库根目录。命令只写标识和配置，文件复制需另行完成。
- 换电脑或本机配置丢失，在 `--attach` 后用 `--previous-root` 补登记历史书库根目录的绝对路径，可重复指定。
- 已有标识或盘符变化时保留 `.kindle-library-id`，用 `python $cli library storage --attach $target`。返回 `LIBRARY_OFFLINE` 时接回盘，`LIBRARY_MISMATCH` 时核对原标识和目录，`LIBRARY_CONFIG` 时检查临时覆盖和参数。
- 运行 `python $cli doctor --require storage`，确认目录和 `storage.protected=true`。重新读取 `data_root`，用 `library overview` 生成新书架并对照分册数，检查旧任务的 `job` 和目录定位。保留原始回执。清理已核验副本前确认迁移范围。
