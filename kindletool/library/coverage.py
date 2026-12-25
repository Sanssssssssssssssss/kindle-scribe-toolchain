"""Reconcile local reading editions with public chapter labels, never with list indices."""
from collections import defaultdict
from decimal import Decimal
from hashlib import file_digest
from pathlib import Path
import re
import unicodedata

from kindletool.comics.bundles import read_json, write_json
from kindletool.library.reading import title_key

NUMBER = r'\d{1,5}(?:\.\d{1,4})?'
RANGE = re.compile(rf'^(?:第)?(?P<pre>[卷话])?(?P<a>{NUMBER})(?:[-~至–—](?:第)?(?P<b>{NUMBER}))?(?P<post>[卷话])?$')
EDITION = re.compile(r'\s*[（(](?:中文连载版|中文連載版|全\d+[话話]|第\d+卷|番外与彩页)[）)]$')
LEGACY = re.compile(r'^(.+) - \d+\s+(.+)$')


def identity(title):
    return title_key(EDITION.sub('', title))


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


def import_native(root, store, path):
    """Keep only chapter labels and file identity, never the old account/USB journal."""
    ready = (root / 'ready').resolve()
    register = store / 'native.json'
    data = read_json(register) if register.is_file() else {}
    rows = read_json(path)
    if not isinstance(rows, list) or not rows:
        raise ValueError('Invalid native receipt')
    for book in rows:
        file = Path(book['file']).resolve(strict=True)
        if not file.is_relative_to(ready) or not book.get('verified') or not book.get('native_chapters'):
            raise ValueError('Expected a verified book in ready')
        with file.open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != book['sha256']:
                raise ValueError('Native digest changed')
        data[file.relative_to(ready).as_posix()] = dict(series=book['series'], entries=book['native_chapters'],
                                                        size=file.stat().st_size, modified=file.stat().st_mtime_ns)
    write_json(register, data)
    return len(rows)


def collect(root):
    """Read output metadata only. A stale receipt without a local file is insufficient."""
    ready = (root / 'ready').resolve()
    series, warnings, indexed = {}, [], set()

    def include(title, file, entries, exact):
        path = Path(file).resolve()
        if not path.is_relative_to(ready) or not path.is_file() or path.stat().st_size == 0:
            return
        if exact:
            indexed.add(path)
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

    register = root / 'reading' / 'updates' / 'native.json'
    if register.is_file():
        for relative, book in read_json(register).items():
            file = ready / relative
            if not file.is_file():
                continue
            if file.stat().st_size == book['size'] and file.stat().st_mtime_ns == book['modified']:
                include(book['series'], file, book['entries'], True)
            else:
                warnings.append(relative)
    jobs = root / 'reading' / 'jobs'
    for task in sorted(jobs.glob('*')):
        if not task.is_dir() or task.is_symlink() or task.is_junction():
            continue
        for sub in ('', 'pipeline', 'desktop', 'scribe'):
            directory = task / sub
            for filename in ('desktop.json', 'build-results.json'):
                proof = directory / filename
                if not proof.is_file():
                    continue
                try:
                    if sub == 'pipeline' and (task / 'status.json').exists():
                        kind = 'pdf' if filename == 'desktop.json' else 'native'
                        if kind not in read_json(task / 'status.json').get('receipts', {}):
                            continue
                    rows = read_json(proof)
                    if filename == 'desktop.json':
                        for book in rows['books']:
                            include(Path(book['file']).parent.parent.name, book['file'],
                                    [i[1] for i in book['toc']], True)
                    elif (directory / 'build-complete.json').is_file():
                        for book in rows:
                            if book.get('verified') and book.get('native_chapters'):
                                include(book['series'], book['file'], book['native_chapters'], True)
                except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError):
                    warnings.append(str(proof))
    # Older books predate the task receipts. Keep their coverage explicitly approximate.
    for file in sorted(ready.glob('*/*/*.mobi')):
        if file.resolve() in indexed or file.is_symlink():
            continue
        match = LEGACY.fullmatch(file.stem)
        if not match:
            continue
        # A mixed label such as 卷05至話071-075 represents different units.
        pieces = re.split(r'至|[+＋]', match[2])
        include(match[1], file, pieces, False)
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
