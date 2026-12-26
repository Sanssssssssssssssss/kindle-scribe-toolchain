"""Validate the on-disk edition, its task receipt and the bookmark index together."""
from pathlib import Path

from kindletool.comics.bundles import read_json
from kindletool.paths import ROOT
from .errors import Problem


def local_book(file, ready):
    """Compare canonical paths so an 8.3 Windows alias still identifies the same library."""
    if (not file.is_absolute() or file.drive.casefold() != ready.drive.casefold()
            or '..' in file.parts or file.is_symlink()):
        return None
    resolved = file.resolve()
    if resolved.is_relative_to(ready) and resolved.is_file():
        return resolved
    return None


def edition_books(work, edition):
    if edition == 'pdf':
        return read_json(work / 'desktop.json')['books']
    return read_json(work / 'build-results.json')


def index_books(books, edition):
    index = {}
    for volume, book in enumerate(books, 1):
        names = ([x[1] for x in book['toc']] if edition == 'pdf' else book['native_chapters'])
        previous = 0
        for entry, label in enumerate(names, 1):
            row = {'volume': volume, 'entry': entry, 'file': book['file']}
            if edition == 'pdf':
                page = book['toc'][entry - 1][2]
                if (type(page) is not int or not previous < page <= book['pages']
                        or (entry == 1 and page != 1)):
                    raise Problem('VERIFY_FAILED', 'PDF 目录页码与分册不符。')
                row['page'] = previous = page
            if not isinstance(label, str) or not label or label in index:
                raise Problem('VERIFY_FAILED', '目录标签缺失或重复，无法唯一定位。')
            index[label] = row
    return index


def checked_index(data, edition, *, root=None):
    """Lightweight lookup. Full conversion and byte verification belong to task run/resume."""
    try:
        receipt = data.get('receipts', {}).get(edition)
        if not data.get('index_file') or not receipt:
            raise Problem('INDEX_MISSING')
        job = Path(data['job'])
        index = job / 'reading-index.json'
        path = job / f'verify-{edition}.json'
        if (index != Path(data['index_file']) or path != Path(receipt['path'])
                or index.is_symlink() or path.is_symlink()):
            raise ValueError
        proof = read_json(path)
        books = edition_books(Path(data['pipeline_job']), edition)
        files = [b['file'] for b in books]
        if (proof['state'] != 'passed' or proof['target'] != edition or not books
                or proof['source_hash'] != data['source_hash'] or proof['series'] != data['title']
                or len(books) != receipt['count'] or receipt['files'] != files
                or len(set(files)) != len(files)
                or not sum(b['pages'] for b in books) == proof['pages'] == receipt['pages']):
            raise ValueError
        ready = (Path(root or ROOT) / 'ready').resolve()
        checked_at = path.stat().st_mtime_ns
        for i, (book, verified) in enumerate(zip(books, proof['books'], strict=True)):
            file = Path(book['file'])
            if (local_book(file, ready) is None
                    or file.suffix.lower() != ('.pdf' if edition == 'pdf' else '.mobi')
                    or any(book[k] != verified[k] for k in ('file', 'title', 'pages', 'sha256'))):
                raise ValueError
            stat = file.stat()
            if (not stat.st_size or stat.st_mtime_ns > checked_at
                    or ('sizes' in receipt and stat.st_size != receipt['sizes'][i])
                    or ('bytes' in book and stat.st_size != book['bytes'])):
                raise ValueError
        rows = index_books(books, edition)
        if (not rows or len(rows) != proof['chapters'] or read_json(index)[edition] != rows
                or len({r['volume'] for r in rows.values()}) != len(books)):
            raise ValueError
        return rows
    except (OSError, ValueError, AttributeError, KeyError, TypeError, IndexError) as exc:
        raise Problem('VERIFY_FAILED', '目录、验收记录或本机分册已变化，请复核后再定位。', edition=edition) from exc
