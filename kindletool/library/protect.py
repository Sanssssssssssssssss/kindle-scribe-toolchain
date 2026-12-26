"""Append-only manifests for checking the local ready tree. No book writes."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from kindletool.library import audit, storage
from kindletool.library.updates import Parser
from kindletool.paths import ROOT
from kindletool.tasks.errors import Problem, classify, enrich
from kindletool.tasks.progress import exclusive

NAME = re.compile(r'(\d{8})-(\d{8}T\d{12}Z)-([0-9a-f]{64})\.json')
NOTICE = '基线只保存校验信息，请另存独立备份。'


def _checked(path, *, folder=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (audit._linked(info) or not (stat.S_ISDIR if folder else stat.S_ISREG)(info.st_mode)
            or (not folder and info.st_nlink != 1)):
        raise Problem('VERIFY_FAILED', reason='unsafe_manifest_path')
    return True


def _store(root, *, create=False):
    if not _checked(root, folder=True) or root.resolve() != root:
        raise Problem('LIBRARY_MISMATCH', reason='unsafe_root')
    directory = root
    for part in ('catalog', 'protection'):
        directory /= part
        if not _checked(directory, folder=True):
            if not create:
                return None
            directory.mkdir(exist_ok=True)
            if not _checked(directory, folder=True):
                raise Problem('VERIFY_FAILED', reason='unsafe_manifest_path')
    return directory


def _current(directory):
    if not directory:
        return None, {}
    # iterdir surfaces I/O errors instead of treating an unreadable store as empty.
    names = sorted(p for p in directory.iterdir() if p.suffix.lower() == '.json')
    previous, books = None, {}
    # A valid latest file does not establish that its predecessors still exist
    # intact. Check the small manifests in sequence without reopening any books.
    for seq, path in enumerate(names, 1):
        match = NAME.fullmatch(path.name)
        try:
            if not match or int(match[1]) != seq or not _checked(path):
                raise ValueError('Invalid manifest sequence')
            books = _read_manifest(path, match, previous, books)
        except (ValueError, RecursionError) as exc:
            raise Problem('VERIFY_FAILED', reason='baseline_invalid', manifest=path.name) from exc
        previous = path
    return previous, books


def _read_manifest(path, match, previous, books):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != match[3]:
        raise ValueError('Invalid manifest digest')
    record = json.loads(raw)
    if (not isinstance(record, dict) or type(record.get('schema_version')) is not int
            or record['schema_version'] != 1 or record.get('algorithm') != 'sha256'
            or record.get('scope') != 'ready' or record.get('created_at') != match[2]
            or record.get('previous') != (previous.name if previous else None)
            or not isinstance(record.get('books'), dict) or not record['books']
            or not all(_valid_entry(k, v) for k, v in record['books'].items())
            or any(record['books'].get(k) != v for k, v in books.items())):
        raise ValueError('Invalid manifest or previous evidence changed')
    return record['books']


def _valid_entry(name, data):
    return (not any(c in name for c in (':', '\\', '\x00'))
            and all(part not in ('', '.', '..') for part in name.split('/'))
            and isinstance(data, dict)
            and type(data.get('size')) is int and data['size'] > 0
            and type(data.get('mtime_ns')) is int
            and isinstance(data.get('sha256'), str)
            and re.fullmatch('[0-9a-f]{64}', data['sha256']))


def _rows(scan, deep):
    if deep and any(not row.get('sha256') for row in scan['files']):
        return None
    keys = ('size', 'mtime_ns', 'sha256') if deep else ('size', 'mtime_ns')
    return {row['relative_path']: {key: row[key] for key in keys} for row in scan['files']}


def _publish(root, directory, previous, books):
    number = int(previous.name[:8]) + 1 if previous else 1
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    doc = dict(schema_version=1, created_at=stamp, previous=previous.name if previous else None,
               scope='ready', algorithm='sha256', books=books)
    raw = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True).encode('utf8')
    path = directory / f'{number:08}-{stamp}-{sha256(raw).hexdigest()}.json'
    temp = directory / f'.{uuid4().hex}.tmp'
    out = temp.open('xb')
    try:
        with out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        if (storage.check() or _store(root) != directory or not _checked(temp)
                or temp.read_bytes() != raw or _checked(path)):
            raise Problem('VERIFY_FAILED', reason='publication_failed')
        # Windows rename refuses an existing destination; never use replace here.
        temp.rename(path)
        if path.read_bytes() != raw:
            raise Problem('VERIFY_FAILED', reason='publication_failed')
    finally:
        if not storage.check() and _store(root) == directory and _checked(temp):
            temp.unlink()
    return path


def _failed(reason, hint, **extra):
    changed = reason in ('changed', 'scan_changed', 'baseline_changed')
    result = Problem('LIBRARY_CHANGED' if changed else 'VERIFY_FAILED', reason=reason).outcome()
    result['error']['message'] = '书库内容有变化' if changed else '书库完整性检查未通过'
    result['next_action'].update(action='inspect_library', message=hint)
    return enrich(dict(schema_version=1, **result, **extra), stage='protect')


def _new_book(path, metadata):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_size != metadata['size']
            or info.st_mtime_ns != metadata['mtime_ns']):
        raise ValueError('File changed after inventory')
    return dict(metadata, sha256=audit._digest(path, info))


def _snapshot(scan):
    return {row['relative_path']: (row['size'], row['mtime_ns'], row.get('hardlink_of'))
            for row in scan['files']}


def _conflicting_links(scan, books):
    # Multiple names for one physical file cannot have different content.
    names = {row['path']: row['relative_path'] for row in scan['files']}
    conflicts = set()
    for row in scan['files']:
        if target := row.get('hardlink_of'):
            first, alias = names[target], row['relative_path']
            if books[first]['sha256'] != books[alias]['sha256']:
                conflicts.update((first, alias))
    return sorted(conflicts)


def _compare(root, previous, expected, *, create, deep, append, progress):
    scan = audit.collect(root, hashes=deep, progress=progress)
    if issue := storage.check():
        return issue
    # Stale book receipts can be caused by the exact change we need to report.
    # A partial directory walk, however, cannot establish that a book is missing.
    partial = scan['state'] != 'completed'
    warning = '盘点不完整。请先检查 library audit 的警告。'
    books = _rows(scan, deep)
    if books is None or (partial and (not previous or not scan.get('files_complete'))):
        return _failed('incomplete_scan', warning, warnings=scan['warnings'])
    if not books and not previous:
        return _failed('empty_library', 'ready 目录没有电子书，无法建立基线。')
    keys = books.keys()
    added = sorted(keys - expected.keys()) if previous else []
    missing = sorted(expected.keys() - keys)
    changed = sorted(k for k in keys & expected.keys() if any(
        value != expected[k][name] for name, value in books[k].items()))
    counts = dict(files=len(books), bytes=scan['counts']['bytes'], added=len(added),
                  missing=len(missing), changed=len(changed))
    details = dict(manifest=str(previous) if previous else None, deep=deep, counts=counts,
                   changes=dict(added=added, missing=missing, changed=changed), created=False)
    diff = f'新增 {len(added)} 个，缺失 {len(missing)} 个，变更 {len(changed)} 个。'
    if partial:
        reason = 'changed' if missing or changed else 'incomplete_scan'
        return _failed(reason, diff + warning, warnings=scan['warnings'], **details)
    if missing or changed or (added and not (create or append)):
        hint = ('核对文件及原备份，保留原基线。' if missing or changed
                else '确认新增书目后运行 library protect --append，完整重读可用 --create。')
        return _failed('changed', diff + hint, **details)
    method = 'SHA-256 完整校验' if deep else '路径、大小和修改时间快检'
    reply = f'{len(books)} 个文件通过{method}。'
    if append:
        # Never replace an old digest with a value derived from the fast scan.
        merged = expected.copy()
        details['append'] = True
        counts.update(quick_checked=len(expected), hashed=0)
        for i, name in enumerate(added, 1):
            if progress:
                progress(i, len(added))
            try:
                merged[name] = _new_book(root / 'ready' / name, books[name])
            except (OSError, ValueError) as exc:
                if issue := storage.check():
                    return issue
                reason = 'scan_changed' if isinstance(exc, ValueError) else 'incomplete_scan'
                return _failed(reason, f'新增文件 {name} 无法校验，请检查文件并重试。', **details)
            counts['hashed'] += 1
        books = merged
        reply = f'已快检原有 {len(expected)} 本，保留原摘要。已为新增 {len(added)} 本计算 SHA-256。'
    publish = (create or append) and (added or not previous)
    if deep or publish:
        # A long verification can outlive a transfer or a baseline replacement,
        # even when this command is only checking an existing manifest.
        fresh = audit.collect(root)
        if issue := storage.check():
            return issue
        if fresh['state'] != 'completed' or _snapshot(fresh) != _snapshot(scan):
            return _failed('scan_changed', '盘点时文件发生变化，请等写入结束后重新校验。')
        if not publish and _current(_store(root))[0] != previous:
            return _failed('baseline_changed', '校验期间基线发生变化，请核对清单后重新检查。')
    if scan['counts']['hardlinks']:
        conflicts = _conflicting_links(scan, books if deep or append else expected)
        if conflicts:
            return _failed('changed', '同一文件的硬链接摘要不一致，请运行 library protect --deep 复核。',
                           warnings=conflicts, **details)
    if publish:
        directory = _store(root, create=True)
        lock = directory / '.create.lock'
        _checked(lock)
        with exclusive(lock):
            if _current(directory)[0] != previous:
                return _failed('baseline_changed', '已有另一进程建立了基线，请重新检查。')
            path = _publish(root, directory, previous, books)
        details.update(manifest=str(path), created=True)
        if create:
            reply = f'已为 {len(books)} 个成品文件建立 SHA-256 基线。'
    return dict(schema_version=1, state='completed', exit_code=0, reply=reply + NOTICE, **details)


def run(root, *, create=False, deep=False, append=False, progress=None):
    try:
        if append and (create or deep):
            raise Problem('INVALID_OPTIONS', '--append 不能与 --create 或 --deep 同用。')
        if issue := storage.check():
            return issue
        root = Path(root).absolute()
        previous, expected = _current(_store(root))
        if not previous and not create:
            result = Problem('TASK_MISSING', reason='baseline_missing').outcome()
            result['error']['message'] = '还没有书库校验基线'
            result['next_action'].update(action='create_baseline', message='核对成品后运行 library protect --create。')
            return enrich(dict(schema_version=1, **result), stage='protect')
        return _compare(root, previous, expected, create=create, deep=deep or create, append=append,
                        progress=progress)
    except (Problem, OSError, ValueError, RecursionError, KeyboardInterrupt) as exc:
        if issue := storage.check():
            return issue
        if isinstance(exc, (ValueError, RecursionError)) or isinstance(exc, Problem) and exc.code == 'VERIFY_FAILED':
            reason = exc.context.get('reason', 'baseline_invalid') if isinstance(exc, Problem) else 'baseline_invalid'
            if isinstance(exc, Problem) and (name := exc.context.get('manifest')):
                return _failed(reason, '请核对受损的历史清单并从独立备份恢复。', warnings=[name])
            return _failed(reason, '基线目录或清单异常，请检查目录、链接和清单内容。')
        return enrich(dict(schema_version=1, **classify(exc, 'protect').outcome()), stage='protect')


def main(argv):
    parser = Parser(prog='kindle.py library protect', allow_abbrev=False,
                    description='核对 ready 成品清单。' + NOTICE)
    parser.add_argument('--create', action='store_true', help='完整重读，初次建档或追加新书，保留旧基线')
    parser.add_argument('--append', action='store_true', help='快检旧书，仅为新增书籍计算 SHA-256，需已有基线，单独使用')
    parser.add_argument('--deep', action='store_true', help='重读所有电子书并检查 SHA-256')
    view = parser.add_mutually_exclusive_group()
    view.add_argument('--text', action='store_true')
    view.add_argument('--json', action='store_true')
    try:
        args = parser.parse_args(argv)
        result = run(ROOT, create=args.create, deep=args.deep, append=args.append,
                     progress=audit.hash_progress if args.text else None)
    except Problem as exc:
        result = dict(schema_version=1, **exc.outcome())
        result['next_action']['message'] = '请查看 library protect --help。'
        result = enrich(result, stage='protect')
    if '--text' in argv and '--json' not in argv:
        print(result['reply'])
        if result.get('manifest'):
            print(result['manifest'])
        for key, label in [('added', '新增'), ('missing', '缺失'), ('changed', '变更')]:
            for file in result.get('changes', {}).get(key, ()):
                print(label, file)
        for warning in result.get('warnings', ()):
            print('!', warning)
    else:
        print(json.dumps(result, ensure_ascii=False))
    return result['exit_code']
