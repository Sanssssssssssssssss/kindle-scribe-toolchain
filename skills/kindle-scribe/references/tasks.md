# 本机交付任务

从技能入口取 `$cli`。默认只做电脑 PDF，保留原顺序和页边，左划前进，关闭超分。先确认输入作品和用户意图。把任务作为 `reading/jobs` 下的独立子目录，便于其他会话接手。

## 创建与查看

```powershell
$homeDir = (python $cli doctor | ConvertFrom-Json).data_root
$pages = Join-Path $homeDir 'inbox/Starport'
$job = Join-Path $homeDir 'reading/jobs/starport-01'
python $cli task run --input $pages --title 'Starport' --author 'Lin Zhou' --job $job --format pdf --no-upscale --json
python $cli task locate --job $job --chapter '第10话'
```

- `--format pdf|native|both` 选择版本。PDF 只接收本机图像目录。两个版本独立分册，按目录标签查位置。
- `--no-upscale`、`--upscale`（Waifu2x）和 `--engine waifu2x|realcugan|realesrgan` 三选一。依赖不足时返回具体原因。不要在失败时擅自更换模型或画质。
- 默认 `--profile KS --direction ltr --crop 0 --max-pages 900 --max-mib 350 --workers 2`。仅原生版可选裁边。可重复 `--author`，用 `--selection` 明确章节范围。
- 要先确认处理方式，用 `task plan` 代替 `task run`。它只制定本机计划。之后执行 `task run --job $job`。新范围请另建任务，同名成品冲突时用独立版本名。
- `task list [--title 书名] [--root 任务父目录]` 按创建时间列最近 20 个任务。用 `task status --job $job` 查一次快照。已有进程在执行就用 `task watch --job $job` 等待。中断后用 `task resume --job $job` 复核并续做。
- 旧流程使用 `manga pipeline` 原命令。要接入新任务，用 `--from-job <已有 pipeline 目录>` 代替输入和处理参数，搭配新的 `--job` 及所需格式。新任务的原流程目录见 `pipeline_job`。

## 阅读目录与续读

PDF 验收通过后，从结果的 `reading_page` 或任务的 `progress.html` 打开 `reading-index.html`。选择分册、点击书签，或输入话号跳页。合并话会打开该组第一页。若阅读器忽略 `#page=`，按目录显示的页码或 PDF 书签定位。

```powershell
python $cli task locate --job $job --chapter '第180话'
python $cli task locate --job $job --chapter '第184.5话' --text
```

读取 `locations.pdf` 和 `locations.native` 中实际返回的版本。每版包含 `volume`、`entry` 和 `file`，PDF 另有 `page`。册号、书签序号和页码从 1 开始。`matches` 同时返回各版命中的原标签 `label` 和匹配方式 `kind`。

| kind | 含义 | 示例 |
| --- | --- | --- |
| `exact` | 原标签优先 | `番外01` 命中同名书签 |
| `normalized` | 同单位、同编号 | `第180话` 命中 `话0180` |
| `range` | 落在合并区间，页码为整组起点 | `第180话` 命中 `第176-184话` |

卷话分开查询。半话需有明确编号。无单位数字只匹配原标签。遇到 `CHAPTER_AMBIGUOUS`，从 `error.context.candidates` 核对后使用原标签。无匹配返回 `CHAPTER_NOT_FOUND`，无可用验收索引返回 `INDEX_MISSING`。

定位会对照任务的 `reading-index.json`、回执、转换目录和本机文件状态。原文件变动或记录不符时返回 `VERIFY_FAILED`。需要重新核对成品字节时使用 `manga pipeline verify --target pdf --job <pipeline_job>`，原生版把目标改为 `native`。

## 传书与归档

用户明确要求后才加 `--install`。只在确认要打标时加 `--tags`。先从同一台设备用 `python $cli device inventory --limit 0` 取得 `device_id` 和旧册的完整 `path`。逐一核对书名、范围和可归档标志，歧义时让用户选定。永久删除云端书籍不属于任务操作。

```powershell
# 已核对目标设备和一册旧书，明确授权换入、移出和标签整理
python $cli task run --job $swap --from-job $pipeline --format native --install --tags --device-id $id --remove $oldPath --cleanup-tags
# 只归档并移出一册
python $cli task run --job $archive --archive-only --device-id $id --remove $oldPath
```

`--remove` 可重复，只接受已选设备上完整文件的路径。换书先核对容量和新书回读，再逐本备份旧书、校验后移出，最后核对盘点差异。仅当 `usb_released=true` 时提示本任务 USB 步骤已结束。标签清理只使用本任务的备份 ID。未知成员需保留，按 [书库与归档](library.md) 处理。

## 交互与错误

默认 stdout 仅一份 JSON。手动看交付单用 `--text`。stderr 的 `--progress auto|bar|events|off` 选择自动、终端条、逐行 JSON 或静默。事件有任务 ID、序号、阶段、已做数、总数、单位、心跳和最后进展时间。总数 0 表示该阶段不计量。心跳约 10 秒一次，单独判断进展。执行期间可直接打开任务下的 `progress.html` 查看。命令等待到完成、出错或需要用户操作，宿主支持事件时才主动推送。

| 退出码 | 状态 | 下一步 |
| --- | --- | --- |
| 0 | planned / running / completed | 依次表示已规划、仍在执行、已完成。对照请求检查 receipts |
| 2 | waiting_for_input | 参数、选书、目录或登录需处理 |
| 3 | waiting_for_device | 依提示连接正确设备、释放容量 |
| 4 | retryable | 忙碌时等待已有任务，或排除瞬时错误再续做 |
| 5 | blocked | 范围、归档或证据冲突，停止写入并核查 |
| 6 | failed | 检查转换器和错误类型，保留任务 |

第一次遇到某个错误码时可离线查询。示例命令为 `python $cli task explain DEVICE_FULL --text`。去掉 `--text` 可读 `issue` 中的分类与恢复方法。查询命令成功只表示找到了说明。

`reply` 汇总本次已核验的成果、受阻步骤和下一步。用户需要做什么由 `next_action.owner` 决定。给用户显示简明原因 `error.message`，利用 `error.category` 分组，按 `error.code` 和 `error.stage` 分派处理。`error.detail` 可能含本机路径，仅供排障。查新或书架部分成功时，优先处理 `next_action`，其余事项见 `pending_actions`。

| next_action.retry | 处理方式 |
| --- | --- |
| `wait` | 等资源释放，忙碌任务用 `task watch`，避免创建副本 |
| `resume` | 先确认原进程已结束，按原计划复核续做 |
| `after_fix` | 排除具体原因。未建计划时重发修正过的命令，已有计划时核对任务再续做 |
| `new_task` | 修改参数需要新任务目录。变更版本、覆盖或投递前核对用户范围 |
| `never` | 停止自动重试，先核对文件、回执或账号状态 |

`error.retryable` 兼容原状态码，不能作为自动执行许可。例子中一话 43 页、每册最多 40 页时，`CHAPTER_TOO_LARGE` 在 `error.context` 返回章节名及实际页数和上限。可建议按页拆分这一话。设备空间不足看 `shortfall_bytes`，它已包含预留空间。

固定读取 `schema_version=1`、`state`、`stage`、`error.code`、`error.context`、`next_action.owner/action/message`。参数错误可能发生在创建任务之前。严禁仅凭退出码宣布交付。错误定义见 `kindletool/tasks/errors.py`。

- `DEVICE_MISSING`、`DEVICE_MULTIPLE`、`DEVICE_CHANGED` 分别要求接线、只留目标设备、接回原设备。`DEVICE_FULL` 返回需用、可用和预留字节。
- `ACCOUNT_LOGIN` 仅需用户完成登录，原任务续做会沿用已核验的设备步骤。`TAG_INCOMPLETE` 保留待查成员。账号提交明细、账号总数和实机显示分别报告。
- `ARCHIVE_FAILED`、`VERIFY_FAILED`、`DEVICE_DIFF` 核对文件与回执后再继续。`PLAN_CONFLICT` 需要检查原计划，禁止扩大范围重试。
- `TASK_BUSY` 等待当前任务。`INTERRUPTED` 表示上次进程已退出。恢复后同一错误再次出现时，返回原因、已完成项和下一步，避免循环重试。
