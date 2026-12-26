"""Build a standalone metadata-only Calibre library and a portable local file index."""
from hashlib import file_digest, sha256
from html import escape
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from urllib.parse import quote

from kindletool.tasks.errors import Problem
from .audit import collect
from .organize import available, directory, publish, run_calibre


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


def _inventory(root, title):
    audit = collect(root, title=title)
    if audit['state'] != 'completed' or audit['warnings']:
        raise Problem('LIBRARY_CHANGED', reason='incomplete_audit', warnings=len(audit['warnings']))
    if not audit['files']:
        raise Problem('BOOK_NOT_FOUND')
    _saved_authors(root, audit['files'])
    for row in audit['files']:
        row['key'] = sha256(row['relative_path'].encode()).hexdigest()
    payload = json.dumps(audit['files'], ensure_ascii=False, sort_keys=True)
    fingerprint = sha256(('calibre-v1\n' + payload).encode()).hexdigest()
    return audit, fingerprint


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
                    or row['format'].upper() not in record['tags']
                    or Path(row['path']).as_uri() not in record['comments']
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
            f'<b>{escape(Path(row["path"]).stem)}</b><span>{escape(author)} · {escape(row["edition"])}</span>'
            f'<small>{extra} {fmt} · {row["size"]/1048576:.1f} MiB</small></a>')
    return render(groups, counts)


def _reuse(target, fingerprint):
    if target.is_symlink() or target.is_junction() or target.resolve() != target:
        raise Problem('UNSAFE_DESTINATION')
    path = target / 'manifest.json'
    if path.is_symlink() or not path.is_file():
        raise Problem('OUTPUT_CONFLICT')
    try:
        info = json.loads(path.read_text(encoding='utf-8'))
        if (info['fingerprint'] != fingerprint or info['html'] != _digest(target / 'index.html')
                or info['database'] != _digest(target / 'db' / 'metadata.db')):
            raise ValueError
        return info['unknown_authors']
    except (KeyError, TypeError, ValueError) as exc:
        raise Problem('OUTPUT_CONFLICT') from exc


def shelf_link(root):
    """Only link the shelf to a matching full inventory, never an older or filtered one."""
    base = root / 'catalog' / 'calibre'
    try:
        if not base.is_dir() or base.resolve() != base:
            return None
        audit, fingerprint = _inventory(root, None)
        target = base / fingerprint[:16]
        if target.resolve() != target:
            return None
        manifest = target / 'manifest.json'
        if manifest.is_symlink() or not manifest.is_file():
            return None
        info = json.loads(manifest.read_text(encoding='utf-8'))
        page = target / 'index.html'
        if info['fingerprint'] == fingerprint and info['html'] == _digest(page):
            return dict(report=str(page), files=audit['counts']['files'])
    except (OSError, KeyError, TypeError, ValueError, Problem):
        return None
    return None


def organize(root, title=None, apply=False):
    available()
    audit, fingerprint = _inventory(root, title)
    rows, counts = audit['files'], audit['counts']
    counts['saved_authors'] = sum('authors' in row for row in rows)
    summary = f"{counts['series']} 部作品、{len(rows)} 个文件，含 {counts['unindexed']} 个书架未列出的版本"
    result = dict(schema_version=1, state='planned', exit_code=0, counts=counts,
                  fingerprint=fingerprint, reply=f'{summary}。可用 --apply 生成独立书目和网页。')
    if not apply:
        return result
    target = directory(root, 'catalog', 'calibre') / fingerprint[:16]
    if os.name == 'nt' and len(str(target / 'db')) >= 89:
        raise Problem('CALIBRE_PATH_LIMIT', tool='calibre-debug', limit=88)
    reused = target.exists() or target.is_symlink() or target.is_junction()
    if reused:
        unknown = _reuse(target, fingerprint)
    else:
        # Avoid thousands of synchronous database journal writes on a removable disk.
        # Only the new metadata database is staged locally. Commit on the library volume.
        with TemporaryDirectory(prefix='kt') as local, TemporaryDirectory(dir=target.parent) as td:
            temp = Path(local).resolve()
            stage = directory(Path(td), 'new')
            request = temp / 'books.json'
            request.write_text(_request(rows), encoding='utf-8')
            library = temp / 'db'
            run_calibre(temp / 'profile', 'calibre-debug', '-e', Path(__file__).with_name('calibre_index.py'),
                        '--', request, library, timeout=1800)
            if not (library / 'metadata.db').is_file():
                raise Problem('VERIFY_FAILED', reason='calibre_database')
            data = run_calibre(temp / 'profile', 'calibredb', 'list', '--fields',
                               'identifiers,formats,series,series_index,tags,authors,comments',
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
                        html=_digest(page), database=digest)
            (stage / 'manifest.json').write_text(json.dumps(info, indent=2), encoding='utf-8')
            available()
            if _inventory(root, title)[1] != fingerprint:
                raise Problem('LIBRARY_CHANGED', reason='during_index')
            publish(root, stage, target)
    action = '已复用' if reused else '已生成并回读'
    result.update(state='completed', library=str(target / 'db'), report=str(target / 'index.html'),
                  reused=reused, unknown_authors=unknown, copied_books=0,
                  reply=f'{action}独立 Calibre 目录。{summary}，{unknown} 个作者待核对。')
    return result
