# Kindle Scribe 工作方式

通过 CLI 完成本项目任务；优先阅读 `skills/kindle-scribe/SKILL.md`，按需加载其 references。使用 `python kindle.py doctor` 核对环境。代码目录与持久数据目录由 `kindletool/paths.py` 解析，不写死盘符或个人账号信息。

## 阅读与归档

- 想看时先查库存。仅本机或暂缓投递时用 `reading find --local-only` 和 `reading want --local-only`，已提供源图可直接准备。明确要求发送后才解除投递限制。
- 本机页图优先用 `task run`，默认只做 PDF，任务内部逐目标验收。续做、进度和错误处理见 `skills/kindle-scribe/references/tasks.md`。沿用旧版 `manga pipeline prepare` 时，交付前执行相应的 `manga pipeline verify --target pdf|native|usb|tags --job <目录>`。
- 漫画的原生分册使用 `manga pipeline plan/build/install/tags`，按章节边界、页数和资源预算分册。默认原页序、LTR、无裁边，作者和封面必须保留。
- 看完时先唯一定位完整文件；只有明确看完整套才用 `--series`。先归档书籍和可读出的 `.sdr`，回读校验后再移除。
- `tags local sync --apply` 只清理阅读队列已确认移除、归档完整的本地成员；保持其他本地及账号成员，未知成员保留待处理。
- 永久云端删除需要明确授权、任务书目范围和范围摘要；不得继承其他任务的许可。

## 标签与设备

账号成员回读不能代替实机显示验收。原厂 Scribe 通过 USB 传书和账号标签管理，KC/SSH 仅用于已授权的设备运行环境。一个时刻只运行一个 MTP 命令，书籍写入逐本回读 SHA-256，保留任务回执以便重跑。

## 开发与发布

- 用 `rg` 查找；修改前检查现有任务和依赖，保护原文件及备份。
- 功能修改和发布请独立的 `kindle_reviewer` 按 [复审流程](docs/verification.md#独立复审) 验收。遇到阻断项，主代理继续修复，审查员复测原场景后再发布。
- 实质行为修改运行相关 unittest。发布前运行 `python scripts/accept.py run --suite --native --work <新目录>`、技能校验和发布包检查。解压到独立目录验证真实转换。低影响文档修改不另写镜像测试。
- 用 `scripts/build_release.py` 生成基于 Git 清单的发布包，禁止打包账号资料、书库、依赖二进制、个人回执及实验输出。
- 更新版本号、插件清单和更新记录；依赖用提交号或摘要固定，保留第三方来源与许可。推送前审阅暂存清单。
- 报告简短，区分已登记、已整理、已回读和待处理；链接详细回执，不把模拟或账号接口结果称作实机验收。
