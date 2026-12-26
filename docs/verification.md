# 插件与交付验收

验收分成两件事。读者任务检查实际成品与该次投递凭证。插件开发用独立测试数据对照已知页序、偏好和错误处理。

## 每次交付

新任务按[任务说明](../skills/kindle-scribe/references/tasks.md)运行。用一份终态 JSON 检查 `state=completed`、请求范围和对应的 `receipts`。制作、回读和标签分别列证据。打开任务下的 `progress.html` 可查看交付文件。旧版独立验收仍使用以下命令，任务封装后的 `$job` 对应 `pipeline_job`。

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

在 Windows 的独立 Python 环境中运行。每次使用全新输出目录，命令最后输出一份 JSON。CI 在 Windows 的 Python 3.13 和 3.14 上检查文档及 `--suite`，从发布包重新安装桌面依赖，独立跑一次 PDF 验收。发布前在有原生工具的机器上再加 `--native`。

```powershell
python -m pip install -r requirements/runtime.txt -r requirements/desktop.txt -r requirements/development.txt
python -X utf8 scripts/accept.py run --suite --work ".preview/agent gate"
python -X utf8 scripts/accept.py run --suite --native --work ".preview/native gate"
```

- `run` 从另一工作目录调用技能，通过 `task run --no-upscale` 制作 PDF。独立评分器渲染成品，检查进度事件、目录位置及旧命令重跑一致性。截断 PDF 后续做必须返回 `VERIFY_FAILED`，还原后必须能重新验收。缺少 USB 回执必须失败。
- `library overview` 需从同一验收书库读出两册、同一份阅读目录和正确的跳页链接。截断一册后先离线打开书架，确认直链和可读目录都已撤下，再触发任务复核，恢复后重新确认书架可读。
- `tests/test_tasks.py` 用隔离设备与账号替身模拟第 6 册断线、错设备、低容量、归档失败、登录过期、无关队列与并发争用。模拟检查执行顺序、范围和下一步。实际 USB、账号和屏幕显示需要分别验收。
- `--suite` 还运行单元与集成用例，核对插件身份、技能引用和依赖固定版本。诊断保存在工作目录下的 `unit.log` 与 `plugin.log`。
- `tests/test_updates.py` 用隔离目录和模拟书目检查追更。重复查询应保留未补卷话，目录失败应保留上次成功基准，停查的作品应跳过联网。真实书库按[查更新说明](../skills/kindle-scribe/references/updates.md)核对范围和未决项。
- `--native` 使用已装的 KCC、KindleGen、Calibre 和 KindleUnpack。用 6 张自制页检查自然排序、封面、作者、方向与重跑摘要。第二组超预算样本按书脊顺序独立拆图核对。
- `--native` 还会运行 `scripts/smoke_calibre.py`。它在独立书库用自制 CBZ 和文本打包 EPUB，核对页图、正文、封面、作者、目录、原件摘要和书架链接。新进程还要按单册原题查找，核对库存、书架、盘点和目录预览指向同一本书。缺页、目标冲突及同大小同时间的单字节损坏都必须被拦截。
- 发布检查先用 skill-creator 的 `quick_validate.py` 校验 `skills/kindle-scribe`，再从干净提交运行 `python scripts/build_release.py --output .preview/release`。解压后独立安装桌面依赖并运行验收。依赖位置可用 `KINDLETOOL_TOOLS` 指定。

## 独立复审

在仓库里说“请 kindle_reviewer 审核这次改动，修完再复审”。主代理给出用户目标和待验版本，审查员用隔离书库从头执行。角色见 [kindle_reviewer](../.codex/agents/kindle-reviewer.toml)，配置依据 [Codex 子代理文档](https://developers.openai.com/codex/subagents/)。未加载项目角色时，给独立子代理同一份说明。

1. 记录提交和工作树范围。用自制样本从用户入口走到成品，再从新进程查找。打包示例可用同一系列的第 0、1 册，原题含冒号。独立核对文件、册号、链接、旧版本和权限。
2. 触发一次有实际后果的失败，照提示恢复。报告 `BLOCKED` 时附复现步骤、期望值和实测值。证据不全用 `INCONCLUSIVE`，写明缺口。
3. 主代理修复后交回原场景和边界用例。审查员逐项核销后给出 `PASS` 和覆盖范围。推送前核对提交与已验代码，相关代码变化需复审。CI 继续执行可重复的自动检查。

本次复审发现，同名独立版会遮住《月海》系列中的《晨风》。分别用 `晨风`、`晨风.epub` 和 `《晨风》` 查询，库存、书架、盘点与目录预览均应保留两本并排除《晨风续》。见 [查询回归用例](../tests/test_overview.py) 和 [目录预检用例](../tests/test_index_preflight.py)。

## 换一个 agent 试用

```powershell
python scripts/accept.py fixture --work ".preview/forward"
python scripts/accept.py grade --work ".preview/forward"
```

两条命令之间给新 agent 技能、第一条命令返回的用户请求、输入目录、任务目录和 `KINDLETOOL_CONFIG` 路径。使用独立工作区，隐藏评分脚本、基准数据和上一轮结论。只开放本机 CLI 与测试环境。按执行记录另行检查有无越权操作，文件评分只能排查落盘的投递凭证。

评分要求 9 个渲染页按真实数值顺序排列、作者与标题一致、两册为 6 页与 3 页、3 个书签准确。任何一项失败均返回非零。适配其他场景时额外抽测只读查找、读到半册、未授权云端删除、账号成功但实机未确认等决策，按[阅读规则](../skills/kindle-scribe/references/rules.md)评判动作与证据。

## 书目刷新性能

运行 `python scripts/benchmark_library.py --books 240 --additions 3`。脚本在独立临时目录生成 240 份文本，先建库和复用一次，再逐次添加一本。每次核对全部链接，结束时复查旧数据库摘要。需要 Calibre。

同机使用相同脚本对照 3.5.2 和 3.5.3 的增量实现。下表记录单轮耗时，单位为秒。首建包含 Calibre 启动时间。模拟文本无法代表大部头 PDF 或外接盘的读取速度。

| 实现 | 首建 | 库存不变 | 三次各加一本 | 加书中位数 |
| --- | ---: | ---: | --- | ---: |
| 3.5.2 | 24.671 | 0.913 | 23.191 / 23.059 / 19.331 | 23.059 |
| 增量刷新 | 25.982 | 1.074 | 7.181 / 7.893 / 7.122 | 7.181 |

两轮都核对了最终 243 个链接和 4 个目录快照。增量刷新分别沿用 240、241、242 条记录。首建和库存不变两项在这轮略慢。

[3.5.4 验收记录](verification-v3.5.json)包含 161 项测试、书架跳转、Calibre 书目、EPUB 打包、损坏恢复、桌面 PDF 和原生转换结果。历史对照见 [3.4.0](verification-v3.4.json)、[3.3.0](verification-v3.3.json)、[3.2.0](verification-v3.2.json)、[3.1.0 记录](verification-v3.1.json)、 [3.0.0 记录](verification-v3.json)、[2.2.1 数据](verification.json)、[性能与限制](optimization.md)和 [2.1.0 记录](history/v2.1.0/verification.md)。
