# 账号标签

首次使用 `python kindle.py tags account login --site uk` 完成一次登录。后续命令使用隔离的无界面会话发起接口请求，凭据保留本机。配置其他默认站点可使用 bootstrap 的 `--site` 或 `KINDLETOOL_SITE`。

```powershell
python kindle.py tags account list --match '作品名'
python kindle.py tags account plan --out 'reading/account-plan.json'
python kindle.py tags account apply 'reading/account-plan.json'
python kindle.py manga pipeline tags --job 'reading/jobs/作品-v1'
```

普通账号书目根据账号编号关联。项目生成的 USB 原生漫画携带稳定文档编号，可直接建立标签引用，无需再次投递云端书籍；这不等于账号拥有该 USB 文件。接口分页中的可见账号成员数与标签原始成员数不同，后者可能包含本地文档引用。

关联之间保留等待时间，成员数延迟时有界重试。标签重建先验证新关联，再移除旧标签并恢复名称；存在无法确认的成员时保留原标签。账号回读和设备联网同步后的标签显示分开记录。

永久删除文档仅接受任务清单和 `authorization.json` 的匹配范围摘要。新册安装、原件备份和覆盖检查必须先通过；`--apply` 不是对新范围的独立授权。
