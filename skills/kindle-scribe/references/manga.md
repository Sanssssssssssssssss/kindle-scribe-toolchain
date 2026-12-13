# 漫画流程

下列命令的入口为技能旁 `scripts/kindle.py`。源码环境也可直接运行根目录 `kindle.py`。

## 从指定来源一次完成

```powershell
python kindle.py manga search '作品名' --limit 5
python kindle.py manga source comic '作品标识' --json
python kindle.py manga pipeline fetch '作品标识' --group default --job 'reading/jobs/作品-v1'
python kindle.py manga pipeline status --job 'reading/jobs/作品-v1'
```

`fetch` 自动使用来源的书名和作者。只选一个分组，正篇、外传、单行本分开处理。书名或作者需修正时用 `--title` 和可重复的 `--author`。原始页图保存在该任务的 `downloads`。可加 `--limit 2` 取前两章，报告实际范围。

用户已授权传书和分类且设备已连接时，可直接加 `--install --tags`。下载中断时原命令续跑。已有 `workflow.json` 时可用 `run --job <目录>` 离线接着构建，USB 中断后可只运行 `install`，账号同步失败后可只运行 `tags`。加入新章节或改分组时使用新任务目录。

普通页图默认两个转换进程，`--workers` 调节并行数，页图转换最多四个进程。超分时每次运行一个 GPU 任务。任务完成后重复构建会复核源页、章节、成品和封面的摘要，`build-metrics.json` 记录本次用时和复用量。

## 分步与本地文件

```powershell
python kindle.py manga source chapters '作品标识' --group default --json
python kindle.py manga source download-group '作品标识' --group default --output-root 'inbox/pages' --skip-existing
python kindle.py manga pipeline plan --input 'inbox/pages/所选作品/正篇' --title '作品名' --author '作者' --job 'reading/jobs/作品-v1'
python kindle.py manga pipeline build --job 'reading/jobs/作品-v1' --workers 2
python kindle.py manga pipeline install --job 'reading/jobs/作品-v1'
python kindle.py manga pipeline tags --job 'reading/jobs/作品-v1'
```

来源下载默认按完整章节处理，可先用 `download-group --limit 1` 检查来源；测试下载的残缺章节不得作为整套完成。下载支持有界重试和跳过已完成页；源站版本或地址变化时用 `KINDLETOOL_MANGA_API_DOMAIN` 或本机配置覆盖域名。

`plan` 锁定输入 SHA-256、章序、作者和输出参数。章节目录和页码使用数字排序；需调整正篇、番外等顺序时先整理输入目录。默认每本不超过 900 页、350 MiB 资源，按章节边界分册。单个章节超过预算会明确报错，先拆分该章节再新建任务，不强行生成超大书。

`plan --upscale` 对不足屏幕尺寸的页做 2× Waifu2x；`--crop 0` 默认保留边缘，只有用户需要裁边时用 `--crop 1`。默认 `--direction ltr` 对应向左划下一页，故事页序不反转。其他阅读方向需明确指定。

`build` 验证原生 MOBI 的作者、封面、目录和图片解码。`install` 仅添加本任务新册，不清理其他书。任务可重跑；输入、成品或标识不符会停止，使用新任务目录处理新的来源版本。`run --install --tags` 可连续执行已规划任务，实际写入前需处于用户授权范围。

`reading want '作品名' --file '文件.epub' --comic --upscale` 是原有 PDF 阅读队列；原生分册使用上面的 pipeline。`comic <文件> --profile KS` 也可单独生成 PDF。旧仓库接口保留在 `manga loader` 和 EPUB 超分入口中，依赖可通过 bootstrap 的 `legacy` 功能安装。
