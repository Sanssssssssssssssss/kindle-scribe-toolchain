# 书库、标签和归档

`$cli` 指向技能里的 `scripts/kindle.py`，`$job` 是绝对任务目录。按本次目标选一行执行。

## 本机书架

- `python $cli library overview` 离线建书架。优先读 `counts`、`to_add`、`tasks`、`queue`、`warnings`，给读者 `report` 链接。全量 JSON 在 `manifest`，只有确实需要所有分册路径时加 `--details`。
- `python $cli library overview --title '星港'` 返回所选 `series[]`，单独保存报告。用系列名看全套，用单册原题或文件名查对应卷。独立版和系列册重名时完整列出，按路径与版本核对。`series[].books[]` 列出 EPUB 的原题、系列编号和路径。队列的 `local_candidate` 表示本机有同名成品，核对版本后再决定后续操作。优先用 `reading_pages[]` 里目标版本的 `path` 和 `job`。用 `task locate --job $job --chapter '第10话'` 查页。仅有旧版文件时可打开分册，不推断未收录的书签。
- `--refresh` 才会查询线上目录。退出码 2 或 4 时先看是否有 `report`，有则可用其余结果。未查新、已暂停、目录落后、待复查都不能说明已追平。查询范围和错误见[更新说明](updates.md)。
- `queue` 列出阅读请求，`tasks` 列出尚未完成的制作和投递任务。交付前以具体任务回执为准。书架不证明设备仍有某本书。完整手册位于代码根目录的 `docs/guide.md`。

## 盘点、保护和打包

以下命令默认返回 JSON，加 `--text` 可读摘要。只在本机操作，勿把个人书库整库复制或上传到 Amazon。

- `python $cli library audit` 以 `ready/` 实存文件核对书架，可加 `--title '星港'`。先看 `counts` 和 `warnings`，再看 `files[].indexed`。仅需比对内容时加 `--hashes`。漏列、硬链接和相同内容均不能作为删除依据。
- `python $cli library protect` 快检路径、大小和修改时间。加 `--deep` 重算全库 SHA-256。核对库存后用 `--create` 完整读取并建档。日常加书后用 `--append` 快检原书并仅对新增文件计算摘要。旧书缺失或内容改变时保留原基线并核对备份。校验清单不含书籍内容。
- 书目整理和制书前用 `doctor --require calibre` 核对依赖和 `data_root`。如果预期外接盘却显示 `data_root_source=project`，先核对 `KINDLETOOL_CONFIG`，避免在项目目录生成第二套书库。
- `python $cli library index --title '星港'` 预览单部作品，省略 `--title` 看全库。确认需要建目录才加 `--apply`。交付 `catalog/calibre/` 下新建的独立 Calibre 书目库和 HTML。核对 `reused_records` 和 `written_records`，分别报告沿用和新写数量。每个文件一条原书链接，改名、移动或更换盘符后重新生成。作者校对见[书目记录](../../../docs/guide.md#6-书库保护与-calibre)。使用 `library audit` 的相对路径、大小和修改时间绑定本次核对的文件，更新后复查 `counts.saved_authors`。
- `python $cli library pack --input $pages --title '星港' --author '林舟' --series '群星' --number 1` 生成本机 EPUB。系列和编号可省略，编号需要系列名，前传可用 0。多位作者用 ` & ` 分隔，作者名内的 & 用 `&&`。纯文档会跳过漫画查新。页图目录和 CBZ 保留原页序、首图作封面，可选 `--direction ltr`（默认）或 `rtl`。UTF-8 TXT、DOCX 转换和 EPUB 副本改书目信息时省略方向。检查 `file`、`receipt` 和 `calibre_verified`，用 `reading find '星港' --local-only` 核对 `result.local` 中的成品路径。遇到 `OUTPUT_CONFLICT` 先核对 `error.context.path`，同系列同编号改书名仍会冲突。用户同时要求整理入库时，先确认 `protect` 的差异只包含本次新增成品。已有基线用 `protect --append`，再用 `index --apply` 和 `overview` 更新目录和入口。没有基线时先核对全库。明确要求 Scribe 漫画时用原页图走 [task 原生分册](tasks.md)。

## 阅读操作

| 目的 | 命令 | 约束 |
| --- | --- | --- |
| 在电脑找书 | `python $cli reading find '作品名' --local-only` | 查看 `result.reply` 和 `local`。`local_count` 统计本机候选，`matched` 只统计设备匹配，`device_source` 区分实机、缓存和无记录 |
| 先登记 | `python $cli reading want '作品名' --local-only` | 可加 `--file` 准备单文件。查询用 `reading status` |
| 恢复单文件投递 | `python $cli reading want '作品名' --allow-send` | 用户明确要传且匹配唯一才执行。分册任务另用 pipeline |
| 盘点设备 | `python $cli device inventory --limit 0` | USB 文件传输模式。MTP 命令串行 |
| 已读一册 | `python $cli reading finish '精确书名或设备文件路径'` | 会归档并移除。先用 `reading find` 匹配完整分册。明确整套才加 `--series` |
| 核对归档与标签 | `python $cli tags local sync` | 预览后按范围加 `--apply`。未知成员和其他在读成员保留 |
| 处理待办 | `python $cli reading sync` | 会执行多项已登记操作。先核对 `reading status`。仅查找或本机准备时跳过 |

书籍和可读取的 `.sdr` 归档在数据目录的 `recovery` 下，校验通过再移除。多册任务按实际文件边界判断，读到一本中途先保留。`tags local sync --apply` 只清理已确认移除、归档完整的本地成员。未知成员或归档不匹配时保留标签并报告待处理。

## 账号标签

仅当需要账号操作时按实际站点初始化 `python $cli tags account login --site uk`，可选站点见安装说明。Scribe 已识别书后再 `python $cli manga pipeline tags --job $job`，用 `python $cli manga pipeline verify --target tags --job $job` 核对凭证。系列登记在 `catalog/本地合订本标签.json`。

书库顶部只展示部分快捷标签。联网同步后到「所有标签」看目标系列和册数。显示状态待读者确认。不要根据“未下载”数量推断队列长度。卡住时先保留任务回执，必要时请读者重启设备。

`manga organize` 用于已有的合订替换任务。永久删除要求本次明确授权、原书备份、新册覆盖和设备回读，`authorization.json` 中核对数量与排序编号的 SHA-256。示例在仓库 `examples/cloud-authorization.example.json`。仅移除下载或清理标签不授权云端删除。

原厂 Scribe 可使用 USB 或 `library add`、`wifi --host <电脑局域网地址>` 配合设备浏览器取书。KC 和 SSH 只适用于已配置的授权运行环境。
