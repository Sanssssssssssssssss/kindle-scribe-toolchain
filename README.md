<h1 align="center">
  <img src="./docs/assets/wordmark.svg" width="336" alt=""><br>
  <sub>Kindle Scribe Toolchain</sub>
</h1>

<p align="center">
  <strong>简体中文</strong> &nbsp;·&nbsp; <a href="./README.en.md">English</a>
</p>

<p align="center">
  <img src="./docs/assets/scribe.webp" width="100%" alt="几页海岸列车漫画沿着红色书签，在电子阅读器上排成完整的一页">
</p>

<p align="center">
  <strong>合成一本漫画，每一话都有书签。</strong><br>
  先用九页样书试读，再把自己的漫画做成带目录的 PDF 或分册传到 Scribe。
</p>

<p align="center">
  <strong><a href="#先在电脑上试读">试读样书</a></strong> &nbsp;·&nbsp; <a href="#交给-codex">交给 Codex</a> &nbsp;·&nbsp; <a href="./docs/guide.md">使用手册</a> &nbsp;·&nbsp; <a href="./skills/kindle-scribe/references/setup.md">Scribe 配置</a>
</p>

在本机书架查更新、按话续读，读完再归档。

## 先在电脑上试读

在 **Windows** 上安装 **Python 3.13 或 3.14**，从项目根目录打开 PowerShell。已有书库时，省略首行的 `--data-root` 和路径。

```powershell
python scripts/bootstrap.py --features desktop --data-root "$HOME/KindleLibrary"
$cli = (Resolve-Path skills/kindle-scribe/scripts/kindle.py).Path
$cfg = python $cli doctor --require desktop | ConvertFrom-Json
$py = Join-Path $cfg.tools_root 'runtime/Scripts/python.exe'
$demo = Join-Path $env:TEMP ([guid]::NewGuid())
& $py scripts/accept.py run --work $demo
(Get-ChildItem "$demo/data/ready" -Recurse -Filter *.pdf).FullName
```

无需连接 Kindle。看到 `"state": "passed"` 后，打开 `$demo/data/reading/overview/index.html` 试用样例书架。样例《星港》共 **9 页**，目录按第 1、2、10 话排列。

<details>
<summary><strong>用自己的漫画做一本 PDF</strong></summary>

在书库的 `inbox/Starport` 下，每话建一个文件夹，图片用页码命名。在同一窗口运行，书名和作者换成自己的。

```powershell
$pages = Join-Path $cfg.data_root 'inbox/Starport'
$job = Join-Path $cfg.data_root 'reading/jobs/starport-v1'
python $cli task run --input $pages --job $job `
  --title 'Starport' --author 'Lin Zhou' --format pdf --no-upscale --text
```

打开任务目录里的 `progress.html` 看进度，完成后用 `reading-index.html` 按话跳页。中断后用 `python $cli task resume --job $job`。更多选项见[任务与错误处理](./skills/kindle-scribe/references/tasks.md)。

</details>

## 交给 Codex

双击 `scripts/library.cmd` 打开离线书架，或运行 `python $cli library overview --text`。需要联网查新时加 `--refresh`。

安装时加上 `--install-skill`，在下一轮对话中调用 `$kindle-scribe`。

| 你可以这样说 | 工具会做什么 |
| --- | --- |
| “我想看《星港》，先做成 PDF 放电脑。” | 先查书库，缺书时登记想读，素材齐了就按章节分册。 |
| “看看书架漏了哪些书，给我做个 Calibre 目录。” | [盘点与保护](./docs/guide.md#6-书库保护与-calibre)覆盖各版成品。目录链接原书，也可把页图或文档打包成 EPUB。 |
| “查一下哪些漫画更新了。” | [按需查更新](./skills/kindle-scribe/references/updates.md)，列出本机可补的卷话。也可双击 `scripts/check_updates.cmd`。 |
| “传到 Scribe，按系列打标签。” | 制作原生分册，USB 写入后逐册回读，再核对账号标签。 |
| “第一册看完了，帮我收起来。” | 确认书目，备份书和可读取的阅读资料，校验后移除设备副本。 |

原生分册需安装 `comics`、Calibre 和 KindleGen。同步标签需安装 `account` 并登录亚马逊。

[外置书库](./docs/guide.md#5-把书库放在外置盘) · [超分实测](./docs/optimization.md)

---

[漫画制作](./skills/kindle-scribe/references/manga.md) · [书库与归档](./skills/kindle-scribe/references/library.md) · [参与开发](./CONTRIBUTING.md) · [Agent 指南](./skills/kindle-scribe/SKILL.md) · [验收方法](./docs/verification.md) · [更新记录](./CHANGELOG.md)
