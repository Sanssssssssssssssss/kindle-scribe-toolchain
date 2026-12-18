# 从来源到验收

PowerShell 中先把 `$cli` 设为技能入口的绝对路径，`$homeDir` 取自 doctor 的 data_root。任务目录应在输入之外。已提供素材时无须搜索。

## 已有页图

每章一目录，章和页按数字排序。示例中的书名、作者、路径和预算取自本次请求。

```powershell
$job = Join-Path $homeDir 'reading/jobs/series-v1'
python $cli doctor --require desktop
python $cli manga pipeline prepare --input $pages --title '作品名' --author '作者' --format pdf --job $job
python $cli manga pipeline verify --target pdf --job $job
```

PDF 保留彩页和跨页，用书签跳章。默认每册 900 页、350 MiB 上限。用 `--max-pages 400 --max-mib 300` 可降低上限。明确要 Scribe 格式时先检查 `doctor --require native`，将 prepare 和 verify 的 pdf 换成 native。已有同一输入计划时用 `manga pipeline build --job $job` 加做原生版，或 `manga pipeline pdf --job $job` 加做电脑版。CBZ、EPUB、PDF 等打包输入用 native。PDF 输出仅接收页图，裁边为 0。

低分辨率页可以加 `--upscale`，或用 `--engine realcugan`、`--engine realesrgan`。同一任务锁定模型。原生版用 `--profile KS`、`KS3` 或 `KSCS`，不确定时查型号。右划下一页用 `--direction rtl`，无需颠倒文件。

需要跨版本接续或单章太大时，用 `--selection 清单.json`。JSON 是有序数组，folder 相对输入根目录，first、last 是自然排序后从 1 开始的闭区间，省略时选整章。先核对出版目录，避开重复番外、广告版与试阅缺口。

```json
[
  {"folder":"volumes/01","label":"卷01上","first":1,"last":100},
  {"folder":"volumes/01","label":"卷01下","first":101},
  {"folder":"serial/11","label":"话011"}
]
```

## 尚缺素材

```powershell
python $cli manga search '书名'
python $cli manga source comic $id --json
python $cli manga source chapters $id --group default --json
python $cli manga pipeline fetch $id --group default --format pdf --job $job
python $cli manga pipeline verify --target pdf --job $job
```

只取确认过且有权获取的版本。分组以实际返回为准。需要付费或缺少权限时提供可取得的版本和缺口。源站限速时按提示等待。下载并发 `--image-workers` 在 1–16 之间，默认 8。恢复使用相同命令和任务目录。不要按响应数组自行编号。

遇到页序或页面内容变化时保留现有文件，换新任务重取。旧原生书可用 `verify --target native` 只读复查。若结果包含 `legacy_page_order_unverified=true`，向读者说明原下载页序缺少凭证，重新取得有效来源后再制书或投递。

## 投递与判断

明确要求传书后对已验收的 native 任务运行 `manga pipeline install --job $job`，再 `verify --target usb`。要求分类时再执行 `manga pipeline tags --job $job` 和 `verify --target tags`，每条均加 `--job $job`。失败时先看 `manga pipeline status --job $job` 和对应日志。verify 返回单份 JSON，退出码 0 且 state 为 passed 才算对应阶段通过。验收只读本地文件和历史凭证。实机标签、手势和流畅度需要读者反馈。
