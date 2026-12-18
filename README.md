# Kindle Scribe Toolchain

用 Windows CLI 和 `kindle-scribe` 技能找书、制作电脑 PDF 或 Scribe 分册、验收成品、传书、分类和归档。2.2.0 支持仅在本机准备。已有页图时，做 PDF 只需 Python 3.13 或 3.14 和桌面依赖。

[给 agent 的操作说明](skills/kindle-scribe/SKILL.md) · [阅读规则](skills/kindle-scribe/references/rules.md) · [优化计划与数据](docs/optimization.md) · [验收方法](docs/verification.md)

## 从干净目录开始

在有访问权限的仓库检出目录或解压后的插件根目录运行 PowerShell。首次安装把数据放在用户目录。已有书库时沿用原配置，省略 `--data-root`。需要同时安装独立技能时加 `--install-skill`。

```powershell
$library = Join-Path $env:USERPROFILE 'KindleLibrary'
python scripts/bootstrap.py --features desktop --data-root $library
$cli = (Resolve-Path skills/kindle-scribe/scripts/kindle.py).Path
python $cli doctor --require desktop
$homeDir = (python $cli doctor | ConvertFrom-Json).data_root
```

技能入口会选择安装好的 Python。用以下自检在独立目录生成 9 张测试图，实际做书、重跑、渲染验收并检查错误处理。

```powershell
$python = Join-Path (python $cli doctor | ConvertFrom-Json).tools_root 'runtime/Scripts/python.exe'
& $python scripts/accept.py run --work (Join-Path $env:TEMP ([guid]::NewGuid()))
```

## 在本机做好一本漫画

把有权使用的图片按每话一个文件夹放入 `inbox/作品名`，文件夹、页码按数字排序。将下面的作品名和作者换成本次书目。任务目录放在输入文件夹之外。

```powershell
$pages = Join-Path $homeDir 'inbox/作品名'
$job = Join-Path $homeDir 'reading/jobs/作品名-v1'
python $cli manga pipeline prepare --input $pages --title '作品名' --author '作者' --format pdf --job $job
python $cli manga pipeline verify --target pdf --job $job
```

验收返回 `state=passed`、每册路径、页数和 SHA-256。PDF 在 `ready/作品名/电脑阅读`。同一任务可重跑。改动源页、分册预算或超分引擎时用新任务，其他版本用可区分的书名。

| 用户请求 | 入口和完成条件 |
| --- | --- |
| 只查找、先别发 | `reading find '作品名' --local-only`。缺文件用 `reading want '作品名' --local-only` 登记。需要素材时按[查找与选版](skills/kindle-scribe/references/manga.md)继续 |
| 要 Scribe 版 | [安装原生工具](skills/kindle-scribe/references/setup.md)后用 `--format native` 和 `verify --target native`。已有图片任务可直接 `manga pipeline build --job $job` |
| 传书、分类 | 明确要求后，依次用 `install`、`verify --target usb`、`tags`、`verify --target tags`。每步带 `manga pipeline` 前缀和 `--job $job` |
| 读完一册 | 唯一定位完整文件，按[归档流程](skills/kindle-scribe/references/library.md)留存原书与可读的阅读资料，验收后再移除 |

默认原页序、左划前进、无裁边，每册上限 900 页与 350 MiB。`--upscale` 只对偏小页采用 Waifu2x，另有 `--engine realcugan` 与 `--engine realesrgan`。USB 和原生校验需要 Calibre，原生编译还需要已有的 KindleGen。账号和旧项目接口按需启用。

## 仓库结构

| 目录 | 内容 |
| --- | --- |
| `kindle.py`、`kindletool/` | CLI，`comics/` 负责来源和制书，`library/` 负责阅读、标签和账号，`device/` 负责设备 |
| `skills/kindle-scribe/` | 触发条件、操作范围、入口脚本和按场景加载的说明 |
| `scripts/`、`tests/` | 安装、验收、基准、打包和回归用例 |
| `requirements/`、`dependencies.lock.json`、`vendor/`、`patches/` | 固定的依赖、上游来源与补丁 |
| `plugin.json`、`.codex-plugin/`、`.agents/plugins/` | 插件清单与本地市场入口 |
| `docs/`、`examples/` | 验收记录、设备说明和授权格式示例 |

配置在 `%LOCALAPPDATA%/KindleTool/settings.json`，位置可覆盖。书库、账号会话和临时任务放在本机数据目录。发布采用 Git 文件清单，依赖按提交或摘要锁定。详见[更新记录](CHANGELOG.md)和[第三方来源](THIRD_PARTY_NOTICES.md)。
