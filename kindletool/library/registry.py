"""Keep native document identities across independent library jobs."""

import json
from pathlib import Path
from uuid import uuid4

from kindletool import paths


def load(path):
    if not path.exists():
        return {'schema_version': 1, 'books': []}
    registry = json.loads(path.read_text(encoding='utf-8-sig'))
    for book in registry.get('books', []):
        for key in ('file', 'archive'):
            if key in book:
                book[key] = paths.relocate(book[key])
    return registry


def merge(path, books, **metadata):
    value = load(path)
    indexed = {row['id']: row for row in value.get('books', [])}
    for row in books:
        indexed[row['id']] = {**indexed.get(row['id'], {}), **row}
    value.update(metadata, schema_version=1, books=list(indexed.values()))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.partial')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)
    return value
