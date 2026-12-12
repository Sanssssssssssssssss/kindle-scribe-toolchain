# 可选 KC 接口

`python kindle.py kc` 接入 KC++ 的盘点、计划、任务和回执协议。依赖可用 `python scripts/bootstrap.py --features kc` 安装，提交固定在 `dependencies.lock.json`。

设备必须已有用户授权的 KC 执行环境或可登录的 SSH。原厂 Scribe 上仅通过 USB 上传 KC 文件不能使其执行，不将队列提交等同于设备已修改。普通原厂使用 USB 传书和账号标签。

```powershell
python kindle.py kc status
python kindle.py kc plan --out 'reading/kc-plan.json'
python kindle.py kc queue 'reading/kc-plan.json'
```

需要进一步参数时查看子命令 `--help`；只使用用户已配置的 SSH 别名，保留运行结果和设备回执。
