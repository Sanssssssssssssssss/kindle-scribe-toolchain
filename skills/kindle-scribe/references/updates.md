# 手动查漫画更新

在配置好 `source` 的书库中，双击项目里的 `scripts/check_updates.cmd`，或从技能目录调用下列命令。以 `doctor` 返回的 `data_root` 为准。查询仅使用作品和目录接口，按需执行。

```powershell
python $cli updates check
python $cli updates check --title '星港' --text
python $cli updates last
```

默认输出一份 JSON。加 `--text` 可看逐套进度。整库报告在 `reading/updates/library.html` 和同名 JSON。`--title` 优先按完整系列名匹配，找不到同名系列时才查包含此关键词的书。结果另存为 `filtered.html` 和同名 JSON。`last` 离线读取上次整库结果，保留当时的退出码。

要一并查看本机分册、任务和最近查询结果，用 `python $cli library overview`。加 `--refresh` 会主动查询目录。两种入口共用查询锁和每套书上次成功的记录。

## 读懂结果

- 优先用本机 `ready` 下仍存在的成品和任务目录。旧版合订书可用 `updates import --receipt <build-results.json>` 校验每册 SHA-256 后登记。只有旧版文件名可用时标记为推算。已登记文件的大小或修改时间发生变化，或多份目录对同一个文件的记录冲突时，跳过该册并在 `warnings` 中列出位置。
- 按正篇话号或卷号核对，优先用话号。合并话按区间计算，小数话单独保留。番外、试读、无编号条目和卷话之间的推算不计入更新。
- `available` 是超出本机进度的卷话，可能早已出版。`missing` 是可核实的中间缺项，`uncertain` 是合并范围里需复核的小数编号。`since_last` 仅含上次成功查询后新发现的待补项，首次为 `null`。再次查询仍显示未补内容。
- 先报告可补范围和新发现项，再附 `report` 和未决套数。目录落后时注明本机超前。需补书时另按用户指定的版本和范围操作。

例如本机到第 2 话，首次查询目录到第 4 话，`available` 为 `["3","4"]`。下次目录多了第 5 话，本机仍未补书时，`available` 为 `["3","4","5"]`，`since_last` 只有 `["5"]`。

## 匹配与停查

用完整本机系列名修改设置。同名有歧义时，核对作者、语言和版本后再绑定。`--source` 填 `manga search` 返回的 `path_word`，`--group` 填该作品的分组标识。以下标识为示例。

```powershell
python $cli updates bind --title '星港' --source starport --group default --unit chapter
python $cli updates pause --title '星港'
python $cli updates resume --title '星港'
python $cli updates unbind --title '星港'
```

暂停的书列在 `paused_titles`，本次跳过联网。暂停期间更改绑定后仍须用 `resume` 恢复。绑定或解绑会重置该作品的对比基准。

## 排障与缓存

退出码 0 表示查询完成，2 表示有待核对的作品或本地记录，4 表示有目录查询失败或另一查询正在执行。`state=partial` 时先读取其余结果。操作本身失败时读取 `error.code` 与 `next_action`。

| 记录 | 处理方式 |
| --- | --- |
| `rows[].code` 为 `AMBIGUOUS`、`NO_MATCH`、`EDITION_CHANGED` | 核对作者和版本，再确认来源标识 |
| `UNIT_MISMATCH`、`NO_GROUP` | 对照可用分组，选择与本机相同的卷或话 |
| `TIMEOUT`、`INCOMPLETE`、`DUPLICATE_ENTRY` | 保留上次成功记录，稍后用完整系列名重查 |
| `warnings` | 按记录路径检查原文件，`#数字` 对应清单内从 1 开始的分册序号 |

`reading/updates/latest.json` 保存各系列最近一次查询结果，包括失败。文件损坏时，下次查询尝试从尚存的整库报告和最近一次筛选报告恢复。`seen.json` 只保存成功对比的基准。每行 `binding` 记录手动指定的来源、分组和单位，`local_fingerprint` 根据本机系列、分册名和卷话范围生成，用于识别过期结果。验收文件完整性仍需检查制作回执。
