"""Read-only reconciliation of ready files, shelf records, hardlinks and content."""
from collections import Counter
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import stat
import sys

from kindletool.library import coverage
from kindletool.library.catalog import natural_key
from kindletool.library.reading import NATIVE, READING_FORMATS
from kindletool.library.updates import Parser
from kindletool.paths import ROOT
from kindletool.tasks.errors import Problem, classify, enrich


BOOKS = NATIVE.union(READING_FORMATS)
VOLUME = re.compile(r'^(?:(?P<title>.+?) - )?(?P<number>\d{1,5})(?:\s+.*)?$')


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _walk(ready, warnings):
    pending = [ready]
    while pending:
        folder = pending.pop()
        try:
            if _linked(folder.lstat()):
                warnings.append(f'跳过链接目录 {folder}')
                continue
            for path in folder.iterdir():
                try:
                    info = path.lstat()
                except OSError:
                    warnings.append(f'无法读取 {path}')
                    continue
                if _linked(info):
                    warnings.append(f'跳过链接 {path}')
                elif stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                elif stat.S_ISREG(info.st_mode) and path.suffix.lower() in BOOKS:
                    yield path, info
        except OSError:
            warnings.append(f'无法扫描目录 {folder}')


def _shelf(root, warnings, classified=None):
    # The legacy classifier also globs ready. Never invoke it on a tree with
    # uninspected paths or directory links.
    if warnings:
        return None
    for relative in ('reading', 'reading/jobs', 'reading/updates', 'reading/updates/native.json'):
        path = root / relative
        try:
            if _linked(path.lstat()):
                warnings.append(f'跳过链接 {path}')
                return None
        except FileNotFoundError:
            continue
        except OSError:
            warnings.append(f'无法读取 {path}')
            return None
    try:
        series, problems = coverage.collect(root) if classified is None else classified
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        warnings.append('无法核对书架记录。')
        return None
    warnings.extend(problems)
    return {file: record for record in series.values() for file in record['files']}


def _describe(path, ready, info, shelf):
    relative = path.relative_to(ready)
    numbered = VOLUME.fullmatch(path.stem)
    parent = relative.parts[0] if len(relative.parts) > 1 else ''
    label = parent or (numbered and numbered['title']) or path.stem
    record = shelf.get(path) if shelf else None
    title = record['title'] if record else coverage.EDITION.sub('', label) or label
    suffix = coverage.EDITION.search(label)
    edition = ([suffix[0].strip()[1:-1]] if suffix else []) + list(relative.parts[1:-1])
    volume = int(numbered['number']) if numbered else None
    if record and path in record['packed_numbers']:
        volume = record['packed_numbers'][path]
    original = record['packed_titles'].get(path) if record else None
    return dict(path=str(path), relative_path=relative.as_posix(), title=title,
                **({'book_title': original} if original and original != path.stem else {}),
                edition=' / '.join(edition) or '未标版本', format=path.suffix[1:].lower(),
                volume=volume,
                size=info.st_size, mtime_ns=info.st_mtime_ns,
                indexed=None if shelf is None else path in shelf)


def _snapshot(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _digest(path, info):
    # Do not attach a hash to an older size/timestamp while a conversion is running.
    if _linked(path.lstat()) or path.resolve(strict=True) != path:
        raise ValueError('file moved to a linked path')
    before = _snapshot(info)
    with path.open('rb') as stream:
        if _snapshot(os.fstat(stream.fileno())) != before:
            raise ValueError('file replaced before hashing')
        value = file_digest(stream, 'sha256').hexdigest()
    if _snapshot(path.lstat()) != before:
        raise ValueError('file changed during hashing')
    return value


def hash_progress(position, total):
    if position == 1 or position == total or position % 10 == 0:
        print(f'[{position}/{total}] 正在核对 SHA-256', file=sys.stderr, flush=True)


def collect(root: Path, *, title=None, hashes=False, progress=None, classified=None):
    """Inspect the shelf without writing an index, launching Calibre or opening a reader."""
    query = coverage.identity(title) if title is not None else ''
    if title is not None and not query:
        raise Problem('INVALID_OPTIONS', '请提供有效的书名。')
    root = Path(root).absolute()
    warnings = []
    if _linked(root.lstat()):
        raise Problem('LIBRARY_MISMATCH', reason='linked_root')
    # Canonicalize short Windows names before comparing task receipt paths.
    root = root.resolve(strict=True)
    ready = root / 'ready'
    entries = list(_walk(ready, warnings))
    files_complete = not warnings
    shelf = _shelf(root, warnings, classified)
    rows = [(_describe(path, ready, info, shelf), info) for path, info in entries]
    # Compare directory names separately so EPUB 2 precedes EPUB 2.5 and EPUB 10.
    rows.sort(key=lambda pair: [natural_key(part) for part in pair[0]['relative_path'].split('/')])
    files, physical, content = [], {}, {}
    duplicate_hashes = set()
    unique_bytes = duplicate_bytes = 0
    if query:
        selected = coverage.select_paths(title, ((Path(r['path']), r['title'], r.get('book_title'))
                                                  for r, _ in rows))
        rows = [(r, info) for r, info in rows if Path(r['path']) in selected]
    for i, (row, info) in enumerate(rows, 1):
        if hashes and progress:
            progress(i, len(rows))
        files.append(row)
        # FAT and some network drivers have no useful file index.
        identity = (info.st_dev, info.st_ino) if info.st_ino else row['path']
        if identity in physical:
            original = physical[identity]
            row['hardlink_of'] = original['path']
            if (row['size'], row['mtime_ns']) != (original['size'], original['mtime_ns']):
                warnings.append('链接对应的文件已改变 ' + row['path'])
            elif 'sha256' in original:
                row['sha256'] = original['sha256']
            continue
        physical[identity] = row
        unique_bytes += row['size']
        if not row['size']:
            warnings.append('空文件 ' + row['path'])
        elif hashes:
            try:
                digest = _digest(Path(row['path']), info)
            except (OSError, ValueError):
                warnings.append('文件无法校验或已改变 ' + row['path'])
                continue
            row['sha256'] = digest
            if digest in content:
                row['duplicate_of'] = content[digest]
                duplicate_hashes.add(digest)
                duplicate_bytes += row['size']
            else:
                content[digest] = row['path']
    total = sum(f['size'] for f in files)
    counts = dict(series=len({coverage.identity(f['title']) for f in files}),
                  editions=len({(coverage.identity(f['title']), f['edition']) for f in files}),
                  files=len(files), formats=dict(Counter(f['format'] for f in files)),
                  indexed=sum(f['indexed'] is True for f in files),
                  unindexed=sum(f['indexed'] is False for f in files),
                  unindexed_bytes=sum(f['size'] for f in files if f['indexed'] is False),
                  unknown=sum(f['indexed'] is None for f in files),
                  hardlinks=len(files) - len(physical), bytes=total, hardlink_bytes=total - unique_bytes,
                  unique_bytes=unique_bytes, duplicate_groups=len(duplicate_hashes) if hashes else None,
                  duplicate_bytes=duplicate_bytes if hashes else None)
    reply = (f"盘点到 {counts['series']} 部作品，{len(files)} 个文件。"
             f"书架已列出 {counts['indexed']} 个，未列出 {counts['unindexed']} 个。")
    if counts['unindexed']:
        reply += f"未列出文件合计 {counts['unindexed_bytes']/2**20:,.1f} MiB。"
    if counts['unknown']:
        reply += f"另有 {counts['unknown']} 个文件暂时无法核对书架。"
    if hashes:
        reply += f"确认 {len(duplicate_hashes)} 组内容相同的独立文件。"
    if warnings:
        reply += '部分项目需要复核，请查看 warnings。'
    result = dict(schema_version=1, state='partial' if warnings else 'completed',
                  exit_code=2 if warnings else 0, counts=counts, files=files, files_complete=files_complete,
                  warnings=sorted(set(warnings)), hashes=hashes, reply=reply)
    if warnings:
        result['next_action'] = dict(owner='agent', action='inspect_receipts', retry='after_fix',
                                     message='检查链接、不可读文件和书架回执，排除原因后重新盘点。')
    return result


def main(argv):
    parser = Parser(prog='kindle.py library audit', allow_abbrev=False,
                    description='只读盘点 ready 下的成品，核对书架收录、版本和硬链接。')
    parser.add_argument('--title', help='按作品名筛选，优先完整匹配')
    parser.add_argument('--hashes', action='store_true', help='读取所选文件计算 SHA-256，识别相同内容')
    view = parser.add_mutually_exclusive_group()
    view.add_argument('--text', action='store_true')
    view.add_argument('--json', action='store_true')
    try:
        args = parser.parse_args(argv)
        result = collect(ROOT, title=args.title, hashes=args.hashes, progress=hash_progress if args.text else None)
    except (Exception, KeyboardInterrupt) as exc:
        problem = classify(exc, 'library_audit')
        result = dict(schema_version=1, **problem.outcome())
        if problem.code == 'INVALID_OPTIONS':
            result['next_action']['message'] = '请查看 library audit --help。'
        result = enrich(result, stage='library_audit')
    if '--text' in argv and '--json' not in argv:
        print(result['reply'])
        if summary := result.get('counts'):
            print(f"按文件路径合计 {summary['bytes']/2**20:,.1f} MiB，"
                  f"合并 {summary['hardlinks']} 个硬链接后 {summary['unique_bytes']/2**20:,.1f} MiB。")
        for row in result.get('files', []):
            label = {True: '已列出', False: '未列出', None: '待核对'}[row['indexed']]
            extra = '硬链接' if 'hardlink_of' in row else '同内容' if 'duplicate_of' in row else ''
            print(label, row['title'], row.get('book_title', ''), row['edition'], row['relative_path'], extra)
        for warning in result.get('warnings', []):
            print('!', warning)
    else:
        print(json.dumps(result, ensure_ascii=False))
    return result['exit_code']
