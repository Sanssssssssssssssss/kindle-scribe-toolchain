"""Run inside calibre-debug. Create a new catalogue using the Calibre database API."""
from html import escape
import json
from pathlib import Path
import shutil
import sys


def create(request, destination, seed=None):
    from calibre.ebooks.metadata.book.base import Metadata
    from calibre.ebooks.metadata.meta import get_metadata
    from calibre.library import db

    if destination.exists():
        raise ValueError('Expected an unused catalogue location')
    books = []
    for row in json.loads(request.read_text(encoding='utf-8')):
        path = Path(row['path'])
        if (not path.is_file() or path.resolve() != path or path.is_symlink()
                or path.stat().st_size != row['size'] or path.stat().st_mtime_ns != row['mtime_ns']):
            raise ValueError('Source no longer matches the inventory')
        authors = row.get('authors', [])
        if 'authors' not in row and row['format'] in ('mobi', 'azw3', 'pdf', 'epub'):
            # Only use embedded authors. The actual edition and title come from the inventory.
            with path.open('rb') as stream:
                try:
                    meta = get_metadata(stream, row['format'], force_read_metadata=True)
                    authors = meta.authors or []
                except Exception:
                    # Missing optional metadata must not exclude a readable file.
                    pass
        authors = [a for a in authors if a and a.strip().casefold() not in ('', 'unknown', '未知')]
        mi = Metadata(row.get('book_title', path.stem), authors or ['未知'])
        mi.series = row['title']
        mi.series_index = float(row['volume'] if row['volume'] is not None else 1)
        mi.tags = [row['format'].upper(), row['edition'], '已列入书架' if row['indexed'] else '另存版本']
        if not authors:
            mi.tags.append('作者待核对')
        mi.set_identifier('scribe', row['key'])
        mi.comments = (f'<p><a href="{escape(path.as_uri())}">打开原文件</a></p>'
                       f'<p>{escape(row["relative_path"])}</p>')
        books.append((mi, {}))
    if seed is not None:
        if (seed != request.parent / 'seed.db' or seed.is_symlink() or not seed.is_file()
                or destination.parent != request.parent):
            raise ValueError('Unexpected seed database')
        destination.mkdir()
        shutil.copyfile(seed, destination / 'metadata.db')
    library = db(str(destination))
    try:
        added, duplicates = library.new_api.add_books(
            books, add_duplicates=True, apply_import_tags=False, run_hooks=False)
        if duplicates or len(added) != len(books):
            raise ValueError('Incomplete catalogue')
    finally:
        library.close()


if __name__ == '__main__':
    create(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]) if len(sys.argv) > 3 else None)
