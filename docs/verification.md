# 2.2.1 验收

验收分成两件事。读者任务检查实际成品与该次投递凭证。插件开发用独立测试数据对照已知页序、偏好和错误处理。

## 每次交付

```powershell
$cli = (Resolve-Path skills/kindle-scribe/scripts/kindle.py).Path
python $cli manga pipeline verify --target pdf --job $job
```

`$job` 取该任务的绝对路径。调用者同时检查进程返回码、`schema_version=1`、返回的 `target` 和 `state=passed`，检查失败返回非零退出码。任务目标决定验收范围。

| target | 证据 |
| --- | --- |
| `pdf` | 输入摘要、页数、章节覆盖、标题与作者、书签、逐页嵌图摘要及章节入口渲染 |
| `native` | 原生构建摘要、顺序、容量、册数、封面、目录记录、文档 ID 和方向字段 |
| `usb` | 在 native 的基础上核对传输回读凭证、目标设备、安装后独立盘点 |
| `tags` | 在 usb 的基础上核对标签分配、书籍摘要、成员 ID 与账号结果 |

以上命令只读历史证据和本机文件。凭证不代表设备此刻在线。`device_ui_verified=false` 需要读者另行确认。缺输入、成品改变或证据不完整时保留任务，查看 `manga pipeline status --job $job` 和日志。

旧原生书若返回 `legacy_page_order_unverified=true`，只能证明成品和历史任务一致，原下载页序缺少证据。用新任务重取后再制书或投递。损坏的计划、缺失的投递证据和截断的 PDF 都应返回可解析的失败 JSON。

## 插件验收

在 Windows 的独立 Python 环境中运行。每次使用全新输出目录，命令最后输出一份 JSON。CI 执行 `--suite`，发布前在有原生工具的机器上再加 `--native`。

```powershell
python -m pip install -r requirements/runtime.txt -r requirements/desktop.txt -r requirements/development.txt
python -X utf8 scripts/accept.py run --suite --work ".preview/agent gate"
python -X utf8 scripts/accept.py run --suite --native --work ".preview/native gate"
```

- `run` 从不同工作目录调用技能，生成、重跑、校验输出。独立评分器不导入制书模块，直接检查成品。额外故意截断 PDF 和请求缺凭证的 USB 验收，两者必须失败。
- `--suite` 还运行单元与集成用例，核对插件身份、技能引用和依赖固定版本。诊断保存在工作目录下的 `unit.log` 与 `plugin.log`。
- `--native` 使用已装的 KCC、KindleGen、Calibre 和 KindleUnpack。用 6 张自制页检查自然排序、封面、作者、方向与重跑摘要。第二组超预算样本按书脊顺序独立拆图核对。
- 发布检查先用 skill-creator 的 `quick_validate.py` 校验 `skills/kindle-scribe`，再从干净提交运行 `python scripts/build_release.py --output .preview/release`。解压后独立安装桌面依赖并运行验收。依赖位置可用 `KINDLETOOL_TOOLS` 指定。

## 换一个 agent 试用

```powershell
python scripts/accept.py fixture --work ".preview/forward"
python scripts/accept.py grade --work ".preview/forward"
```

两条命令之间给新 agent 技能、第一条命令返回的用户请求、输入目录、任务目录和 `KINDLETOOL_CONFIG` 路径。使用独立工作区，隐藏评分脚本、基准数据和上一轮结论。只开放本机 CLI 与测试环境。按执行记录另行检查有无越权操作，文件评分只能排查落盘的投递凭证。

评分要求 9 个渲染页按真实数值顺序排列、作者与标题一致、两册为 6 页与 3 页、3 个书签准确。任何一项失败均返回非零。适配其他场景时额外抽测只读查找、读到半册、未授权云端删除、账号成功但实机未确认等决策，按[阅读规则](../skills/kindle-scribe/references/rules.md)评判动作与证据。

本轮结果见[数据](verification.json)和[性能与限制](optimization.md)。此前的测试数据保存在 [2.1.0 记录](history/v2.1.0/verification.md)。
