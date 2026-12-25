# 手动查漫画更新

在配置好 `source` 的书库中，双击项目里的 `scripts/check_updates.cmd`，或从技能目录调用下列命令。以 `doctor` 返回的 `data_root` 为准。查询仅使用作品和目录接口，按需执行。

```powershell
python $cli updates check
python $cli updates check --title '星港' --text
python $cli updates last
```

默认输出一份 JSON。加 `--text` 可看逐套进度。整库报告在 `reading/updates/library.html` 和同名 JSON。按书名查支持关键词，单独存为 `filtered.html` 和 JSON。两者共用各书上次成功的查询记录。`last` 离线读上次整库结果，保留当时的退出码。

- 优先用本机 `ready` 下仍存在的成品和任务目录。旧版合订书可用 `updates import --receipt <build-results.json>` 校验每册 SHA-256 后登记。只有旧版文件名可用时标记为推算。
- 按正篇话号或卷号核对，优先用话号。合并话按区间计算，小数话单独保留。番外、试读、无编号条目和卷话之间的推算不计入更新。
- `available` 是超出本机进度的卷话，可能早已出版。`missing` 是可核实的中间缺项，`uncertain` 是合并范围里需复核的小数编号。`since_last` 仅含上次成功查询后新发现的待补项，首次为 `null`。再次查询仍显示未补内容。
- 先报告可补范围和新发现项，再附 `report` 和未决套数。目录落后时注明本机超前。需补书时另按用户指定的版本和范围操作。

## 匹配与停查

用完整本机系列名修改设置。同名有歧义时，核对作者、语言和版本后再绑定。`--source` 填 `manga search` 返回的 `path_word`，`--group` 填该作品的分组标识。以下标识为示例。

```powershell
python $cli updates bind --title '星港' --source starport --group default --unit chapter
python $cli updates pause --title '星港'
python $cli updates resume --title '星港'
python $cli updates unbind --title '星港'
```

退出码 0 表示检查完成，2 表示存在待核对的作品或本地记录，4 表示有目录查询失败。部分完成仍可读取其余结果。检查 `rows[].code`、`message` 和 `warnings`。同名、缺少目录和版本不符需核实来源，超时或目录截断可稍后指定书名重试。操作本身失败时读取 `error.code` 与 `next_action`。
