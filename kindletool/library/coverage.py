"""Reconcile local reading editions with public chapter labels, never with list indices."""
from collections import defaultdict
from decimal import Decimal
from hashlib import file_digest, sha256
import json
import math
from pathlib import Path
import re
import unicodedata

from kindletool.comics.bundles import read_json, write_json
from kindletool.library.reading import title_key
from kindletool.tasks.editions import checked_index, local_book
from kindletool.tasks.errors import Problem

NUMBER = r'\d{1,5}(?:\.\d{1,4})?'
RANGE = re.compile(rf'^(?:第)?(?P<pre>[卷话])?(?P<a>{NUMBER})(?:[-~至–—](?:第)?(?P<b>{NUMBER}))?(?P<post>[卷话])?$')
EDITION = re.compile(r'\s*[（(](?:中文连载版|中文連載版|全\d+[话話]|第\d+卷|番外与彩页)[）)]$')
LEGACY = re.compile(r'^(.+) - \d+\s+(.+)$')


def identity(title):
    return title_key(EDITION.sub('', title))


def fingerprint(item):
    """Compare local coverage between reports without hashing all the book bytes."""
    payload = {
        'series': identity(item['title']),
        'units': {kind: sorted(values) for kind, values in item['units'].items() if values},
        'ranges': {kind: sorted({(number(a), number(b)) for a, b in pairs})
                   for kind, pairs in item.get('ranges', {}).items() if pairs},
        'inferred': sorted(item['inferred']),
        'files': sorted(Path(file).parts[-3:] for file in item['files']),
    }
    return sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def number(value):
    return format(Decimal(value).normalize(), 'f')


def labels(raw):
    """Use an explicit unit. In particular, a bundle number is not a chapter."""
    text = unicodedata.normalize('NFKC', raw).replace('話', '话')
    text = re.sub(r'\s+', '', text)
    text = re.sub(r'(?<=[卷话])(?:完|完[结結]|\(完(?:[结結])?\))$', '', text)
    match = RANGE.fullmatch(text)
    if not match or not (match['pre'] or match['post']):
        return None, set()
    if match['pre'] and match['post'] and match['pre'] != match['post']:
        return None, set()
    unit = 'chapter' if (match['pre'] or match['post']) == '话' else 'volume'
    a = Decimal(match['a'])
    b = Decimal(match['b'] or match['a'])
    if b < a or b - a > 3000:
        return None, set()
    result = {number(a), number(b)}
    if a != b:
        result.update(str(i) for i in range(int(a) + 1, int(b) + 1))
    return unit, result


def _validate_entries(title, entries):
    if (not isinstance(title, str) or not identity(title) or not isinstance(entries, list)
            or not entries or not all(isinstance(entry, str) and entry.strip() for entry in entries)):
        raise ValueError('Missing series or invalid chapter labels')


def _legacy_file(value, ready):
    """Older exports store paths relative to the library or its ready directory."""
    path = Path(value)
    if path.is_absolute():
        return path
    if path.anchor or not path.parts or '..' in path.parts:
        raise ValueError('Invalid relative book path')
    return (ready.parent if path.parts[0].casefold() == 'ready' else ready) / path


def import_native(root, store, path):
    """Keep only chapter labels and file identity, never the old account/USB journal."""
    ready = (root / 'ready').resolve()
    register = store / 'native.json'
    data = read_json(register) if register.is_file() else {}
    rows = read_json(path)
    if not isinstance(rows, list) or not rows:
        raise ValueError('Invalid native receipt')
    for book in rows:
        _validate_entries(book['series'], book['native_chapters'])
        file = _legacy_file(book['file'], ready).resolve(strict=True)
        if not file.is_relative_to(ready) or book.get('verified') is not True:
            raise ValueError('Expected a verified book in ready')
        with file.open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != book['sha256']:
                raise ValueError('Native digest changed')
        data[file.relative_to(ready).as_posix()] = dict(series=book['series'], entries=book['native_chapters'],
                                                        size=file.stat().st_size, modified=file.stat().st_mtime_ns)
    write_json(register, data)
    return len(rows)


def job_directory(value, jobs):
    """Accept Windows 8.3 names while keeping receipts in the same unlinked jobs tree."""
    path = Path(value)
    if not path.is_absolute() or path.drive.casefold() != jobs.drive.casefold() or '..' in path.parts:
        raise ValueError('Invalid job path')
    for parent in (path, *path.parents):
        if parent.is_symlink() or parent.is_junction():
            raise ValueError('Linked job path')
    canonical = path.resolve(strict=True)
    if not canonical.is_relative_to(jobs.resolve()) or not canonical.is_dir():
        raise ValueError('Task references a different library')
    return canonical


def _include_pdf(status, root, include):
    by_file = defaultdict(list)
    for label, entry in checked_index(status, 'pdf', root=root).items():
        by_file[entry['file']].append(label)
    for file, entries in by_file.items():
        include(status['title'], file, entries)


def packed_books(ready, warnings):
    """Use only verified, current EPUB receipts, even for a quick reading lookup."""
    if ready.is_symlink() or ready.is_junction():
        warnings.append(str(ready))
        return
    for receipt in ready.glob('*/EPUB*/book.json'):
        try:
            if receipt.is_symlink() or receipt.resolve() != receipt:
                raise ValueError
            packed = read_json(receipt, raw=True)
            name = packed['filename']
            if (not isinstance(name, str) or Path(name).name != name or ':' in name
                    or Path(name).suffix.lower() != '.epub' or packed['state'] != 'verified'):
                raise ValueError
            book = receipt.parent / name
            if book.is_symlink() or book.resolve() != book:
                raise ValueError
            info = book.stat()
            if info.st_size != packed['bytes'] or info.st_mtime_ns != packed['mtime_ns']:
                raise ValueError
            # Series ordering belongs to the catalogue. Only actual page bookmarks
            # establish manga coverage, even if the book title is a number.
            ordinal = packed.get('number')
            if ordinal is not None and (not packed['series'] or type(ordinal) not in (int, float)
                                        or not math.isfinite(ordinal) or ordinal < 0):
                raise ValueError('Invalid EPUB series number')
            entries = [b[0] for b in packed.get('bookmarks', [])]
            title = packed['title']
            series = packed['series'] or title
            _validate_entries(title, entries or ['正文'])
            _validate_entries(series, entries or ['正文'])
            if not info.st_size or not book.is_file():
                raise ValueError
            yield book, series, title, ordinal, entries
        except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError, OverflowError):
            warnings.append(str(receipt))


def select_paths(title, candidates):
    """Prefer a complete series or book name over partial hits, including sequels."""
    key, series_key = title_key(title), identity(title)
    exact, partial = set(), set()
    for path, series, original in candidates:
        group = identity(series)
        if group and series_key == group and key == series_key:
            exact.add(path)
            continue
        names = {title_key(path.stem), title_key(path.name)}
        if original:
            names.add(title_key(original))
        if key in names:
            exact.add(path)
        elif (series_key and series_key in group) or any(key in name for name in names):
            partial.add(path)
    return exact or partial


def matching_files(local, title):
    return select_paths(title, ((path, item['title'], item['packed_titles'].get(path))
                                for item in local.values() for path in item['files']))


def collect(root):
    """Read output metadata only. A stale receipt without a local file is insufficient."""
    ready = (root / 'ready').resolve()
    series, warnings, books = {}, [], {}
    packed_numbers, packed_titles, documents = {}, {}, set()
    bad_record = (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError, OverflowError)

    def include(title, file, entries, exact=True):
        path = local_book(Path(file), ready)
        if path is None or not path.stat().st_size:
            return
        _validate_entries(title, entries)
        value = (title, entries, exact)
        # Conflicting manifests for a reused path cannot both describe the same file.
        if path not in books:
            books[path] = value
        elif books[path] and books[path] != value:
            warnings.append(str(path))
            books[path] = None

    register = root / 'reading' / 'updates' / 'native.json'
    if register.is_file():
        try:
            registered = read_json(register).items()
        except bad_record:
            warnings.append(str(register))
            registered = ()
        for relative, book in registered:
            try:
                file = ready / relative
                if not file.is_relative_to(ready) or '..' in file.parts or file.is_symlink():
                    raise ValueError('Invalid registered path')
                if not file.is_file():
                    continue
                stat = file.stat()
                if stat.st_size != book['size'] or stat.st_mtime_ns != book['modified']:
                    # A changed book must not reappear as a filename estimate.
                    books[file] = None
                    raise ValueError('Registered book changed')
                include(book['series'], file, book['entries'], True)
            except bad_record:
                warnings.append(relative)
    jobs = root / 'reading' / 'jobs'
    for task in sorted(jobs.glob('*')):
        if not task.is_dir() or task.is_symlink() or task.is_junction():
            continue
        # A task that reused a custom pipeline directory still owns its verified index.
        # Follow that receipt only inside this library's job tree.
        state = task / 'status.json'
        if state.is_file() and not state.is_symlink():
            try:
                status = read_json(state)
                if 'pdf' in status.get('receipts', {}):
                    work = job_directory(status['pipeline_job'], jobs)
                    if (job_directory(status['job'], jobs) != task.resolve()
                            or (work / 'desktop.json').is_symlink()):
                        raise ValueError('Task path mismatch')
                    if work != (task / 'pipeline').resolve():
                        _include_pdf(status, root, include)
            except (Problem, *bad_record):
                warnings.append(str(state))
        for sub in ('', 'pipeline', 'desktop', 'scribe'):
            directory = task / sub
            if sub and (directory.is_symlink() or directory.is_junction()):
                continue
            for filename in ('desktop.json', 'build-results.json'):
                proof = directory / filename
                if not proof.is_file() or proof.is_symlink():
                    continue
                pdf = filename == 'desktop.json'
                try:
                    if sub == 'pipeline' and ((task / 'status.json').exists() or (task / 'task-plan.json').exists()):
                        status = read_json(task / 'status.json')
                        kind = 'pdf' if pdf else 'native'
                        if kind not in status.get('receipts', {}):
                            continue
                        if pdf:
                            # Keep direct links and update checks subject to the same evidence as jump links.
                            if (job_directory(status['job'], jobs) != task.resolve()
                                    or job_directory(status['pipeline_job'], jobs) != directory.resolve()):
                                raise ValueError('Task path mismatch')
                            _include_pdf(status, root, include)
                            continue
                    if not pdf and not (directory / 'build-complete.json').is_file():
                        continue
                    rows = read_json(proof)['books'] if pdf else read_json(proof)
                    if not isinstance(rows, list):
                        raise ValueError('Invalid book list')
                except (Problem, *bad_record):
                    warnings.append(str(proof))
                    continue
                for index, book in enumerate(rows, 1):
                    try:
                        if pdf:
                            if not all(isinstance(i, list) and len(i) >= 3 for i in book['toc']):
                                raise ValueError('Invalid PDF bookmark')
                            file = _legacy_file(book['file'], ready)
                            if file.suffix.lower() != '.pdf':
                                raise ValueError('Expected a PDF book')
                            if file.parent == ready:
                                title = re.sub(r' - \d+$', '', file.stem)
                            elif file.parent.parent == ready:
                                title = file.parent.name
                            else:
                                title = file.parent.parent.name
                            include(title, file, [i[1] for i in book['toc']])
                        elif book.get('verified') and book.get('native_chapters'):
                            include(book['series'], _legacy_file(book['file'], ready), book['native_chapters'])
                    except bad_record:
                        warnings.append(f'{proof}#{index}')
    for book, series_name, title, ordinal, entries in packed_books(ready, warnings):
        try:
            include(series_name, book, entries or ['正文'])
        except bad_record:
            warnings.append(str(book))
            continue
        packed_numbers[book] = ordinal
        packed_titles[book] = title
        if not entries:
            documents.add(book)

    # Older books predate the task receipts. Keep their coverage explicitly approximate.
    for file in sorted(ready.glob('*/*/*.mobi')):
        if file in books or file.is_symlink():
            continue
        match = LEGACY.fullmatch(file.stem)
        if not match:
            continue
        # Keep 卷05至07 together, but split mixed labels like 卷05至話071-075.
        pieces = re.split(r'至(?!\d)|[+＋]', match[2])
        try:
            include(match[1], file, pieces, False)
        except bad_record:
            warnings.append(str(file))

    for path, book in books.items():
        if book is None:
            continue
        title, entries, exact = book
        key = identity(title)
        record = series.setdefault(key, dict(title=EDITION.sub('', title), units=defaultdict(set),
                                             files=set(), inferred=set(), ranges=defaultdict(list)))
        record['files'].add(path)
        for entry in entries:
            unit, values = labels(re.sub(r'[+＋]番外$', '', entry))
            if unit and any(Decimal(x) > 0 for x in values):
                record['units'][unit].update(values)
                if len(values) > 1:
                    points = [Decimal(n) for n in values]
                    record['ranges'][unit].append((min(points), max(points)))
                if not exact:
                    record['inferred'].add(unit)
    for record in series.values():
        record['documents'] = record['files'] & documents
        record['document_only'] = record['files'] <= documents
        record['packed_numbers'] = {f: packed_numbers[f] for f in record['files'] if f in packed_numbers}
        record['packed_titles'] = {f: packed_titles[f] for f in record['files'] if f in packed_titles}
    return series, warnings


def compare(local, remote, previous=None, exact=True, ranges=()):
    """A successful query only advances the *seen* snapshot, never local coverage."""
    if not local or not remote:
        raise ValueError('No comparable units')
    latest = max(local, key=Decimal)
    end = max(remote, key=Decimal)
    new = {n for n in remote if Decimal(n) > Decimal(latest)}
    # An edition may begin in the middle of a series or take over from volumes.
    lower = min(local, key=Decimal)
    missing = {n for n in remote - local - new if Decimal(n) > Decimal(lower)} if exact else set()
    # A split chapter inside a bundled interval cannot be verified separately.
    uncertain = {n for n in missing if any(a < Decimal(n) < b for a, b in ranges)}
    missing -= uncertain
    state = ('updates' if new else 'gaps' if missing else 'behind'
             if Decimal(end) < Decimal(latest) else 'current')
    return dict(state=state, local=latest, latest=end, available=sorted(new, key=Decimal),
                missing=sorted(missing, key=Decimal), uncertain=sorted(uncertain, key=Decimal),
                since_last=None if previous is None else sorted((new | missing) - previous, key=Decimal))
