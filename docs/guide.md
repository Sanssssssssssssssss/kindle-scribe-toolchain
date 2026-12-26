**简体中文** · [English](guide.en.md) · [项目首页](../README.md)

# 从本机书架开始

先用 Windows 和 Python 3.13 或 3.14 跑一次[九页样例](../README.md#先在电脑上试读)。成功后打开样例目录下的 `data/reading/overview/index.html`，选《星港》的阅读目录，跳到第 10 话。应打开第 2 册第 1 页。这个样例使用独立配置，不会写入你的书架。

以下命令从**仓库或解压包根目录**的 PowerShell 执行。已有配置可以直接运行这三行。

```powershell
$cli = (Resolve-Path skills/kindle-scribe/scripts/kindle.py).Path
$cfg = python $cli doctor --require desktop | ConvertFrom-Json
$homeDir = $cfg.data_root
```

## 1. 找到文件和待办

双击 `scripts/library.cmd` 生成并打开本机书架。也可以把以下命令交给 Agent。

| 想做什么 | PowerShell 命令 | 看哪里 |
| --- | --- | --- |
| 查看本机概况 | `python $cli library overview` | `report` 打开书架，`to_add` 列出可补条目 |
| 找某个系列 | `python $cli library overview --title '星港'` | `series[].files` 和 `reading_pages`，有同名时优先完整匹配 |
| 查全库目录更新 | `python $cli library overview --refresh --text` | 进度和本次报告。只查一个系列时加 `--title` |
| 离线看上次整库查新 | `python $cli updates last --text` | 保留上次整库检查时的范围和退出码 |
| 看执行中的任务 | `python $cli task list --title '星港'` | `job`、阶段、计数和下一步 |

书架基于本机 `ready` 成品、`reading/jobs` 内的回执和已登记的旧合订本。容量统计只算其中的分册文件。想读请求在 `queue`，尚未完成的任务在 `tasks`。查设备当前剩余容量需要单独连接设备并盘点。Calibre 的 `library list` 仍然使用其独立书库。

**书架是离线快照。** 新增、移除、查新后重新打开双击入口即可刷新。直接打开生成的 HTML 只会显示生成时的内容。按书名生成的报告单独保存。查新需要 [source 能力](../skills/kindle-scribe/references/setup.md)，只向配置的目录服务查询作品和分组。首次查询没有历史对照。换版本、补书或从旧版升级后出现“待复查”时，按需重新查一次。查不到时先看[匹配、暂停与恢复](../skills/kindle-scribe/references/updates.md)。

## 2. 做一套自己的 PDF

将有权使用的页面按话分目录。例如在 `$homeDir` 下放入这些文件。

```text
inbox/Starport/
  第1话/001.jpg
  第1话/002.jpg
  第2话/001.jpg
  第10话/001.jpg
```

```powershell
$pages = Join-Path $homeDir 'inbox/Starport'
$job = Join-Path $homeDir 'reading/jobs/starport-v1'
python $cli task run --input $pages --job $job --title 'Starport' --author 'Lin Zhou' --format pdf --no-upscale --text
python $cli task locate --job $job --chapter '第10话'
python $cli library overview --title 'Starport' --text
```

按原页序制作，默认无裁边、无超分。用 `--max-pages` 和 `--max-mib` 调整分册预算。若想先看处理方案，把 `run` 改为 `plan`，执行时只传 `task run --job $job`。已建任务固定参数，更换范围或版本时使用新任务目录和独立版本名。模型与原生版设置见[任务说明](../skills/kindle-scribe/references/tasks.md)。

- **查看制作进度并跳页**　`progress.html` 显示当前进度。PDF 验收后从 `reading-index.html` 进入分册，浏览器没有跳页时按目录上的页码或 PDF 书签定位。旧任务的目录副本保存在书架下。
- **合并话与半话**　优先按原始标签定位。若第 10 话属于“第 9–11 话”，`matches.pdf.kind=range` 返回整组首页。118.5 话单独匹配，卷号和话号分别处理。歧义时看 `error.context.candidates`。
- **送往 Scribe**　明确需要投递时再准备原生工具和 USB 文件传输。原生分册、写入回读、账号标签和设备上的实际显示各有检查步骤。换书、归档与账号权限见[书库操作](../skills/kindle-scribe/references/library.md)。

配置原厂设备时，先读[账号标签](kindle-account.md)和[分类验收](kindle-tags.md)。已有授权执行环境的设备可查[可选 KC 接口](kindle-kc.md)。

## 3. 出错后接着做

| 现象 | 建议操作 |
| --- | --- |
| 书架为空 | 核对 `doctor` 的 `data_root`，确认成品和任务在同一个书库。放在任意文件夹里的 PDF 不会被扫描 |
| 返回 `partial` | 仍可打开 `report`。退出码 2 时看 `warnings` 和查新未匹配项，4 时先检查失败的目录查询。离线打开书架成功仅代表快照已生成 |
| 任务还在运行 | 从任务目录打开 `progress.html`，或运行 `python $cli task watch --job $job` 等到结束 |
| 进程中断 | 先查 `task status --job $job`，核对原任务的输入、设备及授权范围后用 `task resume --job $job` |
| 目录失效或 `VERIFY_FAILED` | 书架会跳过受影响的 PDF 版本。保留原图和任务，核对丢失、替换或损坏的分册。恢复原文件后续做。目录定位是轻量检查，完整核验见[交付验收](verification.md) |

## 4. 接入其他 Agent

默认 stdout 是一份 JSON，`--text` 适合人读。制作任务可加 `--progress events` 从 stderr 收取逐行事件。交付检查 `schema_version`、`state`、`receipts` 和最初请求范围。失败读取 `error.code`、`next_action`。书架默认返回摘要，按需读取 `manifest` 或加 `--details`。

| 数据根目录下的位置 | 用途 |
| --- | --- |
| `ready/` | 实际成品 |
| `reading/jobs/<任务名>/` | 任务计划、进度、索引和校验记录 |
| `reading/overview/index.html`、`index.json` | 本机书架与完整明细，筛选结果用 `filtered` 文件名 |
| `reading/updates/` | 绑定、最近查询、成功对比基准和查新报告 |
| `recovery/` | 移出书籍及可读附属资料的备份 |

从旧版本升级时保留数据目录，替换代码后运行 `doctor` 核对路径和依赖。复制式安装的技能需重新运行带 `--install-skill` 的安装命令。报告、索引和日志可能含私人书名、绝对路径或设备信息，只在本机保存。开发与反馈见[贡献指南](../CONTRIBUTING.md)。

### 遇到错误时

先看 `reply`。例如制作 PDF 时某一话有 43 页，每册上限为 40 页，回复会指出具体章节和页数，建议拆分该话或调高上限。修改预算需另建任务。要查询某个错误码，运行 `python $cli task explain CHAPTER_TOO_LARGE --text`，外接盘断开时也能查。

自动化按 `error.category`、`error.stage` 和 `error.code` 定位原因，按 `next_action.owner` 和 [重试规则](../skills/kindle-scribe/references/tasks.md#交互与错误) 决定下一步。设备空间缺口 `error.context.shortfall_bytes` 已计入预留量。书架或查新返回 `partial` 时，保留成功项，按 `pending_actions` 处理异常。原始诊断 `error.detail` 只供排障。

## 5. 把书库放在外置盘

1. 等当前任务结束。用 `python $cli library storage` 查看书库目录、工具目录和磁盘可用空间，用 `python $cli library overview --text` 记下系列数和文件数。
2. 将 `data_root` 下已有的 `inbox`、`ready`、`reading`、`catalog`、`library`、`recovery` 和旧任务用到的 `.preview` 复制到同一个新目录。保留相对路径和修改时间，逐文件核对 SHA-256。代码和 `tools_root` 留在电脑。已有 `.kindle-library-id` 时一并复制。
3. `--attach` 让本机工具使用已复制的书库。**仅在首次绑定已校验且没有标识的书库时**，用下面的命令创建标识。

```powershell
$target = Read-Host '输入外置盘上书库根目录的完整路径'
python $cli library storage --attach $target --init
```

**已有标识或盘符变化**时，将 `$target` 设为当前书库根目录，执行 `python $cli library storage --attach $target`。保留原标识。换电脑或本机配置丢失时，在同一条命令后加 `--previous-root 'D:\原书库'`，填旧回执中的书库根目录。旧盘无需连接，多次迁移可重复指定。

用 `python $cli doctor --require storage` 核对新路径和 `storage.protected=true`，重新运行 `python $cli library overview --text` 生成书架。核对系列数和文件数、打开一册并检查旧任务后，再清理已核验的原副本。旧回执中的库内路径会在读取时映射。用新目录下的 `job` 路径续做，库外的输入仍需从原位置读取。

| 错误码 | 恢复方法 |
| --- | --- |
| `LIBRARY_OFFLINE` | 接回外置盘，确认书库目录可访问。盘符变了就重新连接 |
| `LIBRARY_MISMATCH` | 核对磁盘、目录和原标识，切回正确的书库。不要重新生成标识 |
| `LIBRARY_CONFIG` | 在没有 `KINDLETOOL_HOME` 或 `KINDLETOOL_ROOT` 临时覆盖的会话里操作，检查 `--attach` 参数 |

## 6. 书库保护与 Calibre

3.5 版按 `ready/` 里的实际成品盘点。以下命令默认返回 JSON，都可以加 `--text` 看摘要。单独保留书籍备份，校验清单只能发现差异。

| 命令 | 用途 |
| --- | --- |
| `python $cli library audit` | 按作品、版本、文件统计，列出书架漏收的成品。默认只查文件信息，加 `--hashes` 才读取内容，按 SHA-256 找出相同副本。硬链接单独统计 |
| `python $cli library protect --create` | 核对库存后，首次在 `catalog/protection/` 建立 SHA-256 基线。以后仅在已有书籍内容完整且有新增时写新版。缺书或内容改变时先核对备份 |
| `python $cli library protect --append` | 快检原有书籍，保留旧摘要，仅为新增书籍计算 SHA-256。参数单独使用。需要完整校验时用 `--deep` |
| `python $cli library protect` | 日常快检相对路径、大小和修改时间。加 `--deep` 重读全部成品并校验 SHA-256 |
| `python $cli library index --title '星港'` | 预览 Calibre 目录，加 `--apply` 才生成。此命令和 `audit` 都可省略 `--title` 处理全库 |

用 `doctor --require calibre` 检查当前环境。若已有外接书库，确认 `data_root` 指向预期磁盘。看到 `data_root_source=project` 时，先检查环境中的配置路径。

只加书时，工具会从最近 8 份目录中查找可用版本，沿用旧条目并回读完整新目录。`reused_records` 表示沿用条数，`written_records` 表示本轮写入条数。已有完整匹配时直接复用。找不到匹配版本时重新建库。

安装 Calibre 后，生成的每版独立书目库和 HTML 都放在 `catalog/calibre/`。按作品、版本、格式查找，每个文件有一条原书链接。移动、改名或换盘符后要重新生成。运行 `library overview` 可在书架上打开匹配当前全库的版本目录。目录只存书目信息和链接，默认 Calibre 库保持原样。无需复制个人书库或上传到 Amazon。

需要校对作者时，在书库的 `catalog/calibre/authors.json` 保存 `{"schema_version":1,"files":{"星港/EPUB/星港.epub":{"size":12345,"mtime_ns":123456789,"authors":["林舟"]}}}`。用 `library audit` 中的 `relative_path`、`size`、`mtime_ns` 替换示例。文件版本吻合才采用记录。重新运行 `library index --apply`，核对 `counts.saved_authors`。更新会生成独立目录，旧目录和书籍原文均保留。

**本机打包 EPUB**。沿用第 2 节的 `$pages`，可省略系列和编号。指定编号时需提供系列名。

```powershell
python $cli library pack --input $pages --title '星港' --author '林舟' --series '群星' --number 1 --direction ltr --text
```

前传可设为 `--number 0`。多作者写作 `--author '林舟 & 江南'`，名称本身含有 & 时用 &&。旧 EPUB 2 若无法准确保留作者将停止。纯文档可在书架筛选，漫画查新自动跳过。

页图目录或 CBZ 沿用原页序，首图作封面。翻页方向默认 `ltr`，可选 `rtl`。改用 UTF-8 TXT、DOCX 转 EPUB 或在 EPUB 副本上更新书目信息时，去掉 `--direction ltr`。Calibre 回读书目信息后，成品和回执写入 `ready/` 下的新目录，目标已存在时停止。导入 EPUB 时会检查本地资源与阅读顺序，省略系列信息时沿用书中已有的系列。

原厂 Scribe 无法通过 USB 直接阅读 EPUB。明确要在 Scribe 上看漫画时，用原页图执行 `task run --format native` 制作原生分册。
