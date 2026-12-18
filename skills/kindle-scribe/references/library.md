# 书库、标签和归档

`$cli` 指向技能里的 `scripts/kindle.py`，`$job` 是绝对任务目录。按本次目标选一行执行。

| 目的 | 命令 | 约束 |
| --- | --- | --- |
| 在电脑找书 | `python $cli reading find '作品名' --local-only` | 查看 `local` 和缓存书目。`live=false` 时无法确认设备现状 |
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
