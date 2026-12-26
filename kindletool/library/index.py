"""Build a standalone metadata-only Calibre library and a portable local file index."""
from hashlib import file_digest, sha256
from html import escape
import json
import os
import re
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory, gettempdir
from urllib.parse import quote, unquote

from kindletool.tasks.errors import Problem
from .audit import collect
from .organize import available, directory, publish, run_calibre


WINDOWS_DB_LIMIT = 88


def _saved_authors(root, rows):
    """Apply local catalogue corrections only to exactly matching file revisions."""
    path = root / 'catalog' / 'calibre' / 'authors.json'
    if path.is_symlink() or path.resolve() != path:
        raise Problem('UNSAFE_DESTINATION')
    if not path.exists():
        return
    try:
        saved = json.loads(path.read_text(encoding='utf-8-sig'))
        if saved['schema_version'] != 1 or not isinstance(saved['files'], dict):
            raise ValueError
        for row in rows:
            item = saved['files'].get(row['relative_path'])
            if item is None or (item['size'], item['mtime_ns']) != (row['size'], row['mtime_ns']):
                continue
            names = item['authors']
            if not isinstance(names, list) or not names or not all(
                    isinstance(n, str) and n.strip() and not any(ord(c) < 32 for c in n) for n in names):
                raise ValueError
            row['authors'] = names
    except (KeyError, ValueError, TypeError) as exc:
        raise Problem('AUTHOR_RECORD_INVALID') from exc


def _inventory(root, title, classified=None):
    audit = collect(root, title=title, classified=classified)
    if audit['state'] != 'completed' or audit['warnings']:
        raise Problem('LIBRARY_CHANGED', reason='incomplete_audit', warnings=len(audit['warnings']))
    if not audit['files']:
        raise Problem('BOOK_NOT_FOUND')
    _saved_authors(root, audit['files'])
    for row in audit['files']:
        row['key'] = sha256(row['relative_path'].encode()).hexdigest()
    return audit, _fingerprint(audit['files'])


def _fingerprint(rows):
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True)
    return sha256(('calibre-v1\n' + payload).encode()).hexdigest()


def _seed(parent, rows, temp):
    """Select an intact subset without opening the user's old Calibre database for writes."""
    candidates = []
    for folder in parent.iterdir():
        if len(folder.name) != 16 or not all(c in '0123456789abcdef' for c in folder.name):
            continue
        try:
            if folder.is_symlink() or folder.is_junction() or not folder.is_dir():
                continue
            meta = folder / 'manifest.json'
            if not meta.is_symlink() and meta.is_file():
                candidates.append((meta.stat().st_mtime_ns, folder))
        except OSError:
            continue
    # Bound metadata reads even when a long-lived library has many snapshots.
    for _, folder in sorted(candidates, reverse=True)[:8]:
        try:
            info = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
            if 'keys' in info:
                previous = set(info['keys'])
            else:
                # 3.5.0–3.5.2 stored the relative file names only in the verified HTML.
                # Use them as opaque IDs, never as paths to open.
                page = folder / 'index.html'
                if _digest(page) != info['html']:
                    continue
                hrefs = re.findall(r'<a\s[^>]*?href="\.\./\.\./\.\./ready/([^"]+)"', page.read_text(encoding='utf-8'))
                previous = {sha256(unquote(h).encode()).hexdigest() for h in hrefs}
            if len(previous) != info['counts']['files']:
                continue
            if not 0 < len(previous) < len(rows):
                continue
            subset = [r for r in rows if r['key'] in previous]
            if len(subset) != len(previous):
                continue
            fingerprint = _fingerprint(subset)
            if info['fingerprint'] != fingerprint or folder.name != fingerprint[:16]:
                continue
            source = folder / 'db' / 'metadata.db'
            if (_digest(source) != info['database'] or _digest(folder / 'index.html') != info['html']
                    or any(source.with_name(source.name + ext).exists() for ext in ('-journal', '-wal'))):
                continue
        except (Problem, OSError, TypeError, KeyError, ValueError):
            # A stale, edited or pre-upgrade snapshot is not a trusted seed.
            continue
        seed = temp / 'seed.db'
        shutil.copyfile(source, seed)
        if _digest(seed) != info['database']:
            raise Problem('LIBRARY_CHANGED', reason='seed_copy')
        return [r for r in rows if r['key'] not in previous], [seed]
    return rows, []


def _request(rows):
    """Use the desktop reader for PDF metadata without spooling each large PDF."""
    try:
        import pymupdf
    except ImportError:
        pymupdf = None
    if pymupdf:
        for row in rows:
            if row['format'] != 'pdf' or 'authors' in row:
                continue
            path = Path(row['path'])
            if path.is_symlink() or path.resolve() != path:
                raise Problem('LIBRARY_CHANGED', reason='pdf_path')
            try:
                with pymupdf.open(str(path)) as doc:
                    author = (doc.metadata or {}).get('author') or ''
                row['authors'] = [author] if author.strip() else []
            except (OSError, RuntimeError, ValueError):
                # Calibre can still try a different parser.
                pass
    return json.dumps(rows, ensure_ascii=False)


def _digest(path):
    if path.is_symlink() or path.resolve() != path or not path.is_file():
        raise Problem('UNSAFE_DESTINATION')
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def _check(rows, data):
    try:
        records = json.loads(data)
        by_key = {record['identifiers']['scribe']: record for record in records}
        if len(by_key) != len(records) or len(rows) != len(records):
            raise ValueError
        for row in rows:
            record = by_key[row['key']]
            if (record['formats'] or record['series'] != row['title']
                    or record['title'] != row.get('book_title', Path(row['path']).stem)
                    or row['format'].upper() not in record['tags']
                    or f'href="{Path(row["path"]).as_uri()}"' not in record['comments']
                    or (row['volume'] is not None and record['series_index'] != row['volume'])):
                raise ValueError
        return by_key
    except (KeyError, TypeError, ValueError) as exc:
        raise Problem('VERIFY_FAILED', reason='calibre_records') from exc


def _html(rows, counts, records):
    from .index_view import render
    groups = {}
    for row in rows:
        record = records[row['key']]
        href = '../../../ready/' + quote(row['relative_path'])
        author = record.get('authors') or '未知'
        if isinstance(author, list):
            author = ' & '.join(author)
        fmt = row['format'].upper()
        extra = '' if row['indexed'] else '<em>另存版本</em>'
        groups.setdefault(row['title'], []).append(
            f'<a data-format="{fmt}" data-extra="{int(not row["indexed"])}" href="{href}">'
            f'<b>{escape(record["title"])}</b><span>{escape(author)} · {escape(row["edition"])}</span>'
            f'<small>{extra} {fmt} · {row["size"]/1048576:.1f} MiB</small></a>')
    return render(groups, counts)


def _reuse(target, fingerprint):
    if target.is_symlink() or target.is_junction() or target.resolve() != target:
        raise Problem('UNSAFE_DESTINATION', path=str(target))
    path = target / 'manifest.json'
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError
        info = json.loads(path.read_text(encoding='utf-8'))
        unknown = info['unknown_authors']
        if (info['fingerprint'] != fingerprint or type(unknown) is not int or unknown < 0
                or 'html' not in info or 'database' not in info):
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise Problem('OUTPUT_CONFLICT', path=str(target), file=str(path), reason='manifest') from exc
    for key, path in (('html', target / 'index.html'), ('database', target / 'db' / 'metadata.db')):
        if not path.is_file() or info[key] != _digest(path):
            raise Problem('OUTPUT_CONFLICT', path=str(target), file=str(path), reason=key)
    return unknown


def shelf_link(root, classified=None):
    """Only link the shelf to a matching full inventory, never an older or filtered one."""
    base = root / 'catalog' / 'calibre'
    try:
        if not base.is_dir() or base.resolve() != base:
            return None
        audit, fingerprint = _inventory(root, None, classified)
        target = base / fingerprint[:16]
        if target.is_dir():
            _reuse(target, fingerprint)
            return dict(report=str(target / 'index.html'), files=audit['counts']['files'])
    except (OSError, KeyError, TypeError, ValueError, Problem):
        return None
    return None


def organize(root, title=None, apply=False):
    available()
    audit, fingerprint = _inventory(root, title)
    rows, counts = audit['files'], audit['counts']
    target = root / 'catalog' / 'calibre' / fingerprint[:16]
    db_path = str(target / 'db')
    if os.name == 'nt' and len(db_path) > WINDOWS_DB_LIMIT:
        raise Problem('CALIBRE_PATH_LIMIT', tool='calibre-debug', path=db_path,
                      length=len(db_path), limit=WINDOWS_DB_LIMIT,
                      root_limit=WINDOWS_DB_LIMIT - (len(db_path) - len(str(root))))
    reused = target.exists() or target.is_symlink() or target.is_junction()
    if reused:
        unknown = _reuse(target, fingerprint)
    counts['saved_authors'] = sum('authors' in row for row in rows)
    summary = f"{counts['series']} 部作品、{len(rows)} 个文件，含 {counts['unindexed']} 个书架未列出的版本"
    result = dict(schema_version=1, exit_code=0, counts=counts, fingerprint=fingerprint)
    if not apply:
        plan = '已有目录校验通过，可用 --apply 复用' if reused else '可用 --apply 生成独立书目和网页'
        result.update(state='planned', reply=f'{summary}。{plan}。')
        return result
    reused_records = len(rows)
    if not reused:
        directory(root, 'catalog', 'calibre')
        # Avoid thousands of synchronous database journal writes on a removable disk.
        # Only the new metadata database is staged locally. Commit on the library volume.
        # Windows limits the path for a newly created database more strictly than an existing one.
        scratch = root if os.name == 'nt' and len(gettempdir()) + 14 >= 75 else None
        with TemporaryDirectory(prefix='', dir=scratch) as local, TemporaryDirectory(dir=target.parent) as td:
            temp = Path(local).resolve()
            stage = directory(Path(td), 'new')
            request = temp / 'books.json'
            pending, seed = _seed(target.parent, rows, temp)
            reused_records = len(rows) - len(pending)
            request.write_text(_request([dict(r) for r in pending]), encoding='utf-8')
            library = temp / 'db'
            run_calibre(temp / 'profile', 'calibre-debug', '-e', Path(__file__).with_name('calibre_index.py'),
                        '--', request, library, *seed, timeout=1800)
            if not (library / 'metadata.db').is_file():
                raise Problem('VERIFY_FAILED', reason='calibre_database')
            data = run_calibre(temp / 'profile', 'calibredb', 'list', '--fields',
                               'title,identifiers,formats,series,series_index,tags,authors,comments',
                               '--for-machine', f'--with-library={library}')
            records = _check(rows, data)
            source_db = library / 'metadata.db'
            digest = _digest(source_db)
            destination = stage / 'db'
            shutil.copytree(library, destination, symlinks=True)
            if (any(f.is_symlink() or f.is_junction() for f in destination.rglob('*'))
                    or _digest(destination / 'metadata.db') != digest):
                raise Problem('VERIFY_FAILED', reason='database_copy')
            unknown = sum('作者待核对' in r['tags'] for r in records.values())
            page = stage / 'index.html'
            page.write_text(_html(rows, counts, records), encoding='utf-8')
            info = dict(schema_version=1, fingerprint=fingerprint, counts=counts, unknown_authors=unknown,
                        keys=[r['key'] for r in rows],
                        html=_digest(page), database=digest)
            (stage / 'manifest.json').write_text(json.dumps(info, indent=2), encoding='utf-8')
            available()
            if _inventory(root, title)[1] != fingerprint:
                raise Problem('LIBRARY_CHANGED', reason='during_index')
            publish(root, stage, target)
    action = '已复用' if reused else '已生成并回读'
    delta = f'沿用 {reused_records} 条，新增 {len(rows) - reused_records} 条。' if not reused and reused_records else ''
    result.update(state='completed', library=str(target / 'db'), report=str(target / 'index.html'),
                  reused_records=reused_records, written_records=len(rows) - reused_records,
                  reused=reused, unknown_authors=unknown, copied_books=0,
                  reply=f'{action}独立 Calibre 目录。{delta}{summary}，{unknown} 个作者待核对。')
    return result
