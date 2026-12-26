"""Resolve bookmarks only in the editions covered by the current task receipts."""

from kindletool.library.coverage import labels
from .editions import checked_index
from .errors import Problem
from .view import reading_html, write_html


def match_chapter(rows, chapter, edition):
    if chapter in rows:
        return {'kind': 'exact', 'label': chapter}
    unit, values = labels(chapter)
    if not unit:
        return None
    normalized, ranges = [], []
    for name in rows:
        candidate, numbers = labels(name)
        if candidate == unit:
            if numbers == values:
                normalized.append(name)
            elif len(values) == 1 and values < numbers:
                ranges.append(name)
    matches = normalized or ranges
    if len(matches) > 1:
        raise Problem('CHAPTER_AMBIGUOUS', edition=edition, chapter=chapter, candidates=matches)
    if matches:
        return {'kind': 'normalized' if normalized else 'range', 'label': matches[0]}


def locate(data, chapter, *, root=None):
    found, matches = {}, {}
    if not isinstance(data.get('receipts', {}), dict):
        raise Problem('VERIFY_FAILED', '任务回执无法读取。')
    editions = [e for e in ('pdf', 'native') if e in data.get('receipts', {})]
    if not editions:
        raise Problem('INDEX_MISSING')
    for edition in editions:
        rows = checked_index(data, edition, root=root)
        match = match_chapter(rows, chapter, edition)
        if match:
            found[edition] = rows[match['label']]
            matches[edition] = match
    if not found:
        raise Problem('CHAPTER_NOT_FOUND', chapter=chapter)
    return {'schema_version': 1, 'task_id': data['task_id'], 'state': 'completed',
            'exit_code': 0, 'chapter': chapter, 'locations': found, 'matches': matches}


def write_reading_page(data, path, *, root=None):
    """Build the same offline PDF index in a task or a caller-owned shelf cache."""
    rows = checked_index(data, 'pdf', root=root)
    page = reading_html(data['title'], data['receipts']['pdf'], rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_html(path, page)
    return path
