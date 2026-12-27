<h1 align="center">
  <img src="./docs/assets/wordmark.svg" width="336" alt=""><br>
  <sub>Kindle Scribe Toolchain</sub>
</h1>

<p align="center">
  <a href="./README.md">简体中文</a> &nbsp;·&nbsp; <strong>English</strong>
</p>

<p align="center">
  <img src="./docs/assets/scribe.webp" width="100%" alt="Loose panels of a seaside train follow a red bookmark onto an e-reader screen">
</p>

<p align="center">
  <strong>One book, with a bookmark for every chapter.</strong><br>
  Try a nine-page sample, then turn your manga into a bookmarked PDF or send volumes to your Scribe.
</p>

<p align="center">
  <strong><a href="#try-it-on-your-pc">Try the sample</a></strong> &nbsp;·&nbsp; <a href="#use-it-with-codex">Use Codex</a> &nbsp;·&nbsp; <a href="./docs/guide.en.md">User guide</a> &nbsp;·&nbsp; <a href="./skills/kindle-scribe/references/setup.md">Scribe setup</a>
</p>

Browse the local shelf, check for updates, pick up at a chapter and archive finished books.

## Try it on your PC

On **Windows** with **Python 3.13 or 3.14**, open PowerShell in the project root. If you already have a library, omit `--data-root` and its path.

```powershell
python scripts/bootstrap.py --features desktop --data-root "$HOME/KindleLibrary"
$cli = (Resolve-Path skills/kindle-scribe/scripts/kindle.py).Path
$cfg = python $cli doctor --require desktop | ConvertFrom-Json
$py = Join-Path $cfg.tools_root 'runtime/Scripts/python.exe'
$demo = Join-Path $env:TEMP ([guid]::NewGuid())
& $py scripts/accept.py run --work $demo
(Get-ChildItem "$demo/data/ready" -Recurse -Filter *.pdf).FullName
```

No Kindle required. When you see `"state": "passed"`, open `$demo/data/reading/overview/index.html` to try the sample shelf. The sample has **nine pages** with bookmarks for chapters 1, 2 and 10, in that order.

<details>
<summary><strong>Make a PDF from your own pages</strong></summary>

In your library’s `inbox/Starport`, make one folder per chapter and name images by page number. Use the same PowerShell window and substitute your title and author.

```powershell
$pages = Join-Path $cfg.data_root 'inbox/Starport'
$job = Join-Path $cfg.data_root 'reading/jobs/starport-v1'
python $cli task run --input $pages --job $job `
  --title 'Starport' --author 'Lin Zhou' --format pdf --no-upscale --text
```

Open `progress.html` in the job folder to follow the conversion, then `reading-index.html` to jump to a chapter. Resume with `python $cli task resume --job $job`. Agents can read one JSON result on stdout and request progress events on stderr with `--progress events`.

</details>

## Use it with Codex

Double-click `scripts/library.cmd` to open your offline shelf or run `python $cli library overview --text`. Add `--refresh` to check the catalog online.

Add `--install-skill` to the setup command, then invoke `$kindle-scribe` in your next turn.

| Try asking | What happens |
| --- | --- |
| “Find Starport and make PDFs for my PC.” | Checks the library, adds missing titles to your reading list and splits available pages at chapter boundaries. |
| “Find books missing from my shelf and build a Calibre catalog.” | [Check all editions](./docs/guide.en.md#6-library-checks-and-calibre), link to the originals in Calibre, or pack images and documents into EPUBs. |
| “Which series have updates?” | Run `python $cli updates check` or double-click `scripts/check_updates.cmd` to compare local books with catalog entries on demand. |
| “Send it to my Scribe and tag the series.” | Builds native volumes, verifies each USB transfer and checks account tags. |
| “I finished volume one. Archive it.” | Identifies the volume, verifies a backup with available reading data and removes the device copy. |

Native volumes require the `comics` feature, Calibre and KindleGen. Tag sync requires the `account` feature and an Amazon sign-in.

[External drives](./docs/guide.en.md#5-use-an-external-drive) · [Upscaling benchmarks](./docs/optimization.md)

---

Chinese guides · [Comics](./skills/kindle-scribe/references/manga.md) · [Library](./skills/kindle-scribe/references/library.md) · [Contributing](./CONTRIBUTING.md) · [Agent instructions](./skills/kindle-scribe/SKILL.md) · [Verification](./docs/verification.md) · [Changelog](./CHANGELOG.md)
