# 书库、标签和归档

```powershell
python kindle.py device status
python kindle.py device inventory --limit 0
python kindle.py catalog
python kindle.py reading find '作品名'
python kindle.py reading finish '作品名 - 01 卷01-04'
python kindle.py tags local sync --apply
python kindle.py reading sync
python kindle.py reading status
```

USB 使用支持数据传输的线，设备选择文件传输；一次只运行一个 MTP 命令。`device send` 与原生合订安装会回读 SHA-256。现有文件的移除先预览，实际移除必须保留书籍和可见 `.sdr` 的可校验备份。归档目录位于数据根目录的 `recovery`。

```powershell
python kindle.py tags account login --site uk
python kindle.py manga pipeline tags --job 'reading/jobs/作品-v1'
python kindle.py manga organize status --job 'reading/jobs/已有合订任务'
python kindle.py manga organize publish-tags --job 'reading/jobs/已有合订任务'
python kindle.py manga reading-direction prepare --job 'reading/jobs/方向-v1' --library-job 'reading/jobs/已有合订任务' --direction ltr
python kindle.py manga reading-direction install --job 'reading/jobs/方向-v1'
```

英国站是默认值；其他站点使用相应账号入口。设备已经识别本地文件后再发布标签更可靠。书库顶部横排只有部分快捷标签，完整系列目录从「#所有标签 / #All tags」打开。设备需要联网同步；批量导入后如果书库卡住，先保留任务回执，再做一次真正重启。不要把“未下载”数量解释为正在下载的队列。

标签登记保存在 `catalog/本地合订本标签.json`，独立任务会合并登记，保留之前书籍。原生漫画的方向更新只改方向字段，不反转页序或更换书籍标识。账号回读和设备显示分别验收。

`tags local sync --apply` 仅处理阅读队列中已移除且归档校验通过的整册。先保留仍在读的本地成员和账号成员，再更新标签；没有其他成员时移除空系列标签。存在未登记成员或归档不匹配时保留原标签并报告待处理，不删除云端书籍记录。

`manga organize` 保留对已有已备份个人漫画的合订、替换和云端清理能力。清理范围来自任务清单，安装回读、原文件归档和新册覆盖必须完整。永久删除需 `authorization.json` 中的明确许可、目标数量和排序编号的 SHA-256；这与 `--apply` 一起构成执行条件。示例结构见仓库 `examples/cloud-authorization.example.json`，不得把示例当作实际授权。

KC 和 SSH 功能只用于已有授权运行环境的设备；原厂 Scribe 不能仅靠上传脚本执行 KC。Wi-Fi 浏览器传书使用 `library add`、`wifi --host <电脑局域网地址>`；原厂系统尚无等价的任意远程文件管理接口。
