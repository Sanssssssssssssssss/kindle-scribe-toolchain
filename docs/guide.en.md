[简体中文](guide.md) · **English** · [Project home](../README.en.md)

# Start with your local bookshelf

On Windows with Python 3.13 or 3.14, run the [nine-page sample](../README.en.md#try-it-on-your-pc). Open `data/reading/overview/index.html` inside the sample directory. Select the reading index for 星港 and jump to chapter 10. You should land on the first page of volume two. The sample uses its own settings and library.

Run the examples in PowerShell from the repository or extracted package root. For an existing installation, start here.

```powershell
$cli = (Resolve-Path skills/kindle-scribe/scripts/kindle.py).Path
$cfg = python $cli doctor --require desktop | ConvertFrom-Json
$homeDir = $cfg.data_root
```

## 1. Find a book or pending task

Double-click `scripts/library.cmd` to rebuild and open the local shelf. The CLI also works from an agent.

| Goal | PowerShell command | Result |
| --- | --- | --- |
| Summarize the library | `python $cli library overview` | Open `report` or read `to_add` for outstanding entries |
| Find one series | `python $cli library overview --title 'Starport'` | Check `series[].files` and `reading_pages`. Exact titles take priority |
| Refresh catalog data | `python $cli library overview --refresh --text` | Shows progress, then the report. Add `--title` to narrow the search |
| Read the last full catalog check offline | `python $cli updates last --text` | Preserves the earlier result and exit code |
| Find a task | `python $cli task list --title 'Starport'` | Returns the job path, stage, counters and next action |

The shelf uses local editions in `ready`, receipts under `reading/jobs` and registered older bundles. Size totals cover these book files. Read `queue` for outstanding reading requests and `tasks` for unfinished jobs. To measure storage on a Scribe, connect it and run a separate inventory. Calibre still uses its own database through `library list`.

**The HTML is an offline snapshot.** Run the launcher again after changing books or checking for updates. Filtered reports have separate filenames. Only an explicit refresh sends title and catalog queries to the configured service. Check availability with `python $cli doctor --require source`. A first check has no earlier baseline. After adding files, switching editions or upgrading an older report, 待复查 means the comparison needs to be refreshed.

To pause a title use `python $cli updates pause --title 'Starport'`. Replace `pause` with `resume` to restore checks. If the online catalog uses a different title, verify the edition and author before using `updates bind --help`. The [catalog reference](../skills/kindle-scribe/references/updates.md) covers the details in Chinese.

## 2. Make your own PDFs

Use page images you have permission to process. Put each chapter in a separate folder under `$homeDir`. These Chinese folder names mean chapters 1, 2 and 10.

```text
inbox/Starport/
  第1话/001.jpg
  第1话/002.jpg
  第2话/001.jpg
  第10话/001.jpg
```

```powershell
$pages = Join-Path $homeDir 'inbox/Starport'
$job = Join-Path $homeDir 'reading/jobs/starport-v1'
python $cli task run --input $pages --job $job --title 'Starport' --author 'Lin Zhou' --format pdf --no-upscale --text
python $cli task locate --job $job --chapter '第10话'
python $cli library overview --title 'Starport' --text
```

The defaults preserve page order and margins and leave upscaling off. Adjust volume limits with `--max-pages` and `--max-mib`. For a preview, replace `run` with `plan`, then execute `task run --job $job`. A saved job fixes its scope. Use a fresh directory and a distinct edition title when changing it.

- **Read a chapter.** Follow progress in `progress.html`. After verification, open `reading-index.html`. If your PDF viewer ignores page links, use the printed page number or bookmark. For older tasks the shelf builds a separate index.
- **Resolve a combined chapter.** Exact labels take priority. If chapter 10 belongs to a combined 9–11 entry, `matches.pdf.kind=range` locates the start of the group. Decimal chapters are separate. Volumes and chapters use distinct numbering. Check `error.context.candidates` for ambiguous labels.
- **Send to a Scribe.** Native volumes need the `comics` feature, Calibre and an existing KindleGen installation. Confirm the scope and use USB file transfer. Verify the transfer, account tags and on-device display separately. The Chinese [task guide](../skills/kindle-scribe/references/tasks.md) and [library reference](../skills/kindle-scribe/references/library.md) cover delivery and archiving.

For stock firmware, see the Chinese notes on [account tags](kindle-account.md) and [checking the result on the device](kindle-tags.md). The [optional KC interface](kindle-kc.md) requires an existing authorized runtime.

## 3. Recover from an interruption

| Symptom | Next step |
| --- | --- |
| Empty shelf | Check `data_root` in `doctor`. Keep tasks and outputs together. The shelf does not scan arbitrary PDF folders |
| A `partial` result | Open `report`. For exit 2 inspect `warnings` and unmatched series. For exit 4 inspect failed catalog queries. Offline success only indicates that the snapshot was built |
| A job is still running | Open its `progress.html` or run `python $cli task watch --job $job` |
| Process stopped | Inspect `task status --job $job`. Confirm the original inputs, device and approved scope before `task resume --job $job` |
| Broken index or `VERIFY_FAILED` | The shelf skips the affected PDF edition. Preserve the job and source pages. Check for missing, replaced or damaged volumes and restore them before resuming. Bookmark lookup performs lightweight checks. Full verification runs during delivery |

## 4. Integrate another agent

The default output is one JSON document on stdout. Use `--text` for a terminal summary. For task events request `--progress events` and read one JSON object per stderr line. Match `schema_version`, `state` and `receipts` to the requested scope. Handle failures through `error.code` and `next_action`. The shelf returns a compact summary by default. Read `manifest` or request `--details` for the full book list.

| Path under the library root | Contents |
| --- | --- |
| `ready/` | Local book files |
| `reading/jobs/<job>/` | Plan, progress, indexes and receipts |
| `reading/overview/index.html` and `index.json` | Shelf and inventory. Title filters use `filtered` as the basename |
| `reading/updates/` | Bindings, per-series results, successful comparisons and catalog reports |
| `recovery/` | Archived books and readable sidecars |

Keep the data directory when upgrading. Replace the code and check the paths and dependencies with `doctor`. If you installed a copied skill, rerun setup with `--install-skill`. Reports and logs can expose personal titles, file paths and device information. Keep them local. See the [contributing guide](../CONTRIBUTING.md) for the verification workflow.

### Responding to a failure

Start with `reply`, a short message in Chinese. If a chapter has 43 pages and the volume limit is 40, the message names the chapter and gives both counts. Split the chapter or increase the limit in a new job. Run `python $cli task explain CHAPTER_TOO_LARGE` to look up a code offline.

Route failures by `error.category`, `error.stage` and `error.code`. Check `next_action.owner` and `next_action.retry`. Wait for a busy resource (`wait`), recheck an interrupted job (`resume`), fix the cause (`after_fix`), use a fresh job for changed parameters (`new_task`), or stop automatic retries (`never`). For device space errors, `error.context.shortfall_bytes` includes the reserve. Keep successful results on `partial` and inspect `pending_actions`. Reserve `error.detail` for local diagnostics.

## 5. Use an external drive

1. Let active jobs finish. Run `python $cli library storage` to find the library, tools and available disk space. Record the series and file counts from `python $cli library overview --text`.
2. Under `data_root`, copy any existing `inbox`, `ready`, `reading`, `catalog`, `library`, `recovery` and any `.preview` folders used by older jobs into one new directory. Preserve relative paths and modification times. Compare each file’s SHA-256 digest. Keep the code and `tools_root` on the PC. Include `.kindle-library-id` if present.
3. `--attach` points the local tools at the copy. **Use `--init` only when attaching a verified library without an ID for the first time.** These commands create the ID.

```powershell
$target = Read-Host 'Full path to the library root on the external drive'
python $cli library storage --attach $target --init
```

**If the library already has an ID or the drive letter changed**, set `$target` to its current root and run `python $cli library storage --attach $target`. Keep the original ID. On a new computer or after losing your settings, append `--previous-root 'D:\Old Library'` with the original root from your receipts. Repeat for additional roots. The old drive can stay offline.

Run `python $cli doctor --require storage` and check the new path and `storage.protected=true`. Rebuild the shelf with `python $cli library overview --text`. Compare the series and file counts, open a book and inspect an older job before removing verified originals. The tool maps library paths in old receipts when reading them. Resume with the new `job` path. Inputs outside the library must remain accessible at their original locations.

| Error code | Recovery |
| --- | --- |
| `LIBRARY_OFFLINE` | Reconnect the drive and check that the directory is accessible. Reattach if its letter changed |
| `LIBRARY_MISMATCH` | Check the drive, directory and original ID. Select the correct library and keep its ID intact |
| `LIBRARY_CONFIG` | Use a session without `KINDLETOOL_HOME` or `KINDLETOOL_ROOT` overrides and check the `--attach` argument |

## 6. Library checks and Calibre

Version 3.5 checks the books on disk under `ready/`. All commands below return JSON by default and accept `--text` for a summary. Keep separate backups because the integrity manifest only detects differences.

| Command | Purpose |
| --- | --- |
| `python $cli library audit` | Count works, editions and files, including books missing from the shelf. Add `--hashes` to read the contents and identify identical copies by SHA-256. Hard links are counted separately |
| `python $cli library protect --create` | After reviewing the inventory, create a SHA-256 baseline in `catalog/protection/`. Subsequent runs save a new version only when books have been added and all previous contents match. Check backups for missing or changed books |
| `python $cli library protect --append` | Check the original books by path, size and timestamp, preserve prior digests and hash only additions. Use this flag alone. Run `--deep` for a full check |
| `python $cli library protect` | Quickly compare relative paths, sizes and modification times. Add `--deep` to recompute SHA-256 for all books |
| `python $cli library index --title 'Starport'` | Preview a Calibre catalog. Add `--apply` to create it. Omit `--title` from either this command or `audit` to cover the whole library |

Run `doctor --require calibre` first. Confirm `data_root` points to the expected drive. Check the configuration if `data_root_source=project` appears when you expect an external library.

For additions, the tool searches up to eight recent snapshots, carries over matching entries and checks the entire new catalog. See `reused_records` and `written_records` for the split. An exact match reuses the existing catalog. Without a matching snapshot, the tool builds a fresh catalog.

With Calibre installed, `--apply` stores a separate Calibre catalog and HTML page under `catalog/calibre/`. Browse by work, edition and format. Each record links to an original file. Rebuild after moving or renaming files or changing drive letters. The catalog stores metadata and links only, leaves your default Calibre library intact and requires no library copy or Amazon upload.

**Pack a local EPUB** using `$pages` from section 2. Series and volume number are optional. Supply the series name when setting a number.

```powershell
python $cli library pack --input $pages --title 'Starport' --author 'Lin Zhou' --series 'Stars' --number 1 --direction ltr --text
```

Prequels can use `--number 0`. Use `--author "Lin Zhou & Jiang Nan"` for two authors or && for a literal ampersand. Conversion stops if an older EPUB 2 cannot preserve the byline. The shelf has a document filter. Manga checks skip standalone documents.

For a page folder or CBZ, the first image becomes the cover and page order stays intact. Reading direction defaults to `ltr` and also accepts `rtl`. Omit `--direction ltr` to convert UTF-8 TXT or DOCX, or update metadata in a copy of an EPUB. After Calibre reads back the metadata, the book and receipt go into a new directory under `ready/`. An existing destination stops the operation. EPUB imports check local resources and spine references and retain embedded series data when no series is supplied. Run `library overview` to link the shelf to a matching full catalogue.

Save reviewed authors in `catalog/calibre/authors.json` under the data root. For example, use `{"schema_version":1,"files":{"Starport/EPUB/Starport.epub":{"size":12345,"mtime_ns":123456789,"authors":["Lin Zhou"]}}}`. Replace the example with the actual `relative_path`, `size` and `mtime_ns` returned by `library audit`. Only matching revisions use saved authors. Rerun `library index --apply` and check `counts.saved_authors`. The new catalogue preserves earlier snapshots and original books.

Stock Scribe firmware cannot open EPUBs copied directly over USB. For a requested Scribe comic, use the original page images with `task run --format native`.
