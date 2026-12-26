---
name: kindle-scribe
description: 用 Windows CLI 打开漫画书架、按话续读、查更新、找书或校验本机和外置书库，生成 Calibre 目录，把有权使用的内容打包成 EPUB、电脑 PDF 或 Kindle Scribe 分册，按需超分、USB 传书、打系列标签或归档已读书。适用于只在电脑准备、暂缓投递以及区分本机和云端的请求。
---

# Kindle Scribe

从本技能目录运行 `python "<技能目录>/scripts/kindle.py" doctor`。以下用 `$cli` 指向这个脚本。以输出的 `data_root` 放书和任务，切换工作目录也使用绝对路径。缺依赖时查 [安装](references/setup.md)，按所需能力安装。使用 CLI，勿读取截图或操作桌面。

**本机任务优先用 [task](references/tasks.md)**。先用 `task list --title "书名"` 查已做版本。一次 `task run` 等待到完成或返回具体问题。任务中给用户 `<任务目录>/progress.html`。跨会话通过 `task watch` 等待，按 `error.code` 和 `next_action` 决定下一步，避免循环查询。旧任务可沿用原命令。

**向用户反馈**。以 `reply` 为依据，先给已核验进度和受阻原因，再说明谁来处理及下一步。优先自行完成已授权的操作。需要用户参与时一次只问当前缺少的决定或操作。任务错误按 [重试规则](references/tasks.md#交互与错误) 处理，保留原有投递范围。

| 用户的目的 | 执行范围 | 完成依据 |
| --- | --- | --- |
| 迁移书库、外置盘断线或盘符变化 | 先查 `library storage`，按[外置书库](references/setup.md#外置书库)核对目录和标识。挂载失败时暂停读写 | `doctor --require storage`、迁移校验、书架与旧任务复查 |
| 看书架、继续读、接手其他会话 | `library overview` 取离线摘要，按书名加 `--title` 取分册及 `reading_pages`。需要定位时用对应 `job` 执行 `task locate --chapter` | [书架与目录](references/library.md) 中的本机文件、页码和匹配类型 |
| 问库存、找资源 | 查本机和缓存，缺书时查明作品、作者、语言和版本。只查找时止于候选 | 列出匹配与缺口 |
| 盘点、保护书库、建 Calibre 目录 | 按[书库说明](references/library.md#盘点保护和打包)用 `library audit` 盘点、`library protect` 核对基线、`library index` 预览目录 | 报告差异、警告或已生成的目录链接 |
| 本机打包 EPUB | 用 `library pack` 处理页图、CBZ、UTF-8 TXT、DOCX 或 EPUB | 提供成品和 Calibre 回读回执 |
| 查更新、追更 | 要同时生成书架用 `library overview --refresh`，只问更新用 [`updates check`](references/updates.md)，两者选一，指定书名可加 `--title`。只看上次全库结果用 `updates last` | 列出可补卷话、上次查询后新发现的内容和未能核对的套数，附报告链接 |
| 想看、只在本机做好 | 已给页图直接准备。没给文件时先查 `reading find "书名" --local-only`，缺源可用 `reading want "书名" --local-only` 登记 | [漫画流程](references/manga.md) 的本机验收 |
| 传到设备、打标签 | 在明确要求的范围内分别执行安装和分类。一次只运行一个 MTP 命令 | USB 回读、账号关联、实机显示分别报告 |
| 看完、移除、恢复 | 先唯一定位完整分册。只读完部分话数时保留该册。明确整套才用 `--series` | [归档与标签](references/library.md) 的备份与复查 |

**本机限制**。仅准备时不用普通 `reading want`，它连接设备后可直接传书。不要运行 `sync`、`install` 或 `tags`。保留已有注册。永久删除云端资料需要本次明确的书目范围和授权摘要。

**阅读偏好**。默认原页序、左划下一页、无裁边、保留作者和封面。按章节和容量分册，页数、方向和模型可按用户要求调整。用户已给明确范围时可批量执行。把偏好、操作边界和验证要求按 [规则表](references/rules.md) 区分。

**交付**。任务仅在 `state=completed` 且对应回执齐全时完成。给出能打开的文件、覆盖范围、校验结论和未决项。换书附归档、剩余容量、拔线时机及标签证据。PDF 优先给 `reading_page`。续读用 `task locate` 分版本定位，`range` 须注明是合并条目的起始页。构建、验收或断点不一致时保留任务，禁止拼装成功回执。
