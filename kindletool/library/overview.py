"""Join local book, task, queue and update records without invoking the device."""
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import sys

from kindletool.comics.bundles import read_json, write_json
from kindletool.library import coverage, updates
from kindletool.library.catalog import natural_key
from kindletool.library.reading import FINISHED_WANTS, title_key
from kindletool.library.update_view import describe, STATES
from kindletool.paths import ROOT
from kindletool.tasks.errors import Problem, classify, enrich
from kindletool.tasks.navigation import write_reading_page
from kindletool.tasks.progress import exclusive, snapshot

INVALID = (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError, InvalidOperation)


def _optional(path, warnings):
    if path.is_file():
        try:
            data = read_json(path)
            if isinstance(data, dict):
                return data
        except INVALID:
            pass
        warnings.append(str(path))
    return {}


def _update(item, binding, cached, warnings):
    if item.get('document_only'):
        return {'state': 'document'}
    if binding.get('paused'):
        return {'state': 'paused'}
    if not cached:
        return {'state': 'unchecked'}
    try:
        row, stamp = cached['row'], cached['checked_at']
        datetime.fromisoformat(stamp)
        current = {k: binding[k] for k in ('source', 'group', 'unit') if binding.get(k)}
        if row.get('local_fingerprint') != coverage.fingerprint(item) or row.get('binding') != current:
            return dict(state='stale', checked_at=stamp)
        if row['state'] not in STATES or row['unit'] not in ('chapter', 'volume'):
            raise ValueError
        summary = {k: row[k] for k in ('state', 'unit', 'latest', 'available', 'missing', 'since_last',
                                       'code', 'uncertain', 'source_title') if k in row}
        return dict(**summary, checked_at=stamp, note=describe(row)[2])
    except INVALID:
        warnings.append('updates/' + item['title'])
        return {'state': 'stale'}


def _queue(reading, warnings):
    path = reading / 'state.json'
    saved = _optional(path, warnings)
    pending = []
    for kind, finished in [('want', FINISHED_WANTS), ('finished', {'removed', 'superseded'})]:
        try:
            for item in saved.get(kind, []):
                if item['status'] not in finished:
                    pending.append(dict(kind=kind, title=str(item['title']), status=str(item['status']),
                                        local_only=item.get('delivery') == 'local_only'))
        except INVALID:
            warnings.append(str(path))
    return pending


def _tasks(root, store, warnings, matches):
    pending, pages = [], defaultdict(list)
    for plan in sorted((root / 'reading/jobs').glob('*/task-plan.json')):
        job = plan.parent
        if job.is_symlink() or job.is_junction():
            continue
        try:
            data = snapshot(job)
            title = data.get('title') or job.name
            key = coverage.identity(title)
            if not matches(key):
                continue
            if not isinstance(data.get('state'), str) or not isinstance(data.get('next_action') or {}, dict):
                raise ValueError
            if data['state'] != 'completed':
                record = dict(title=title, job=str(job), state=data['state'], stage=data.get('stage'),
                              done=data.get('done'), total=data.get('total'), unit=data.get('unit'),
                              code=(data.get('error') or {}).get('code'), next_action=data.get('next_action'))
                report = job / 'progress.html'
                if report.is_file() and not report.is_symlink():
                    record['report'] = str(report)
                pending.append(record)
            if 'pdf' not in data['receipts']:
                continue
            if coverage.job_directory(data['job'], job.parent) != job.resolve() or not Path(data['pipeline_job']).is_absolute():
                raise ValueError
            # Keep legacy jobs unmodified and regenerate links only from checked receipts.
            path = store / 'chapters' / (job.name + '.html')
            write_reading_page(data, path, root=root)
            pages[key].append(dict(title=title, job=str(job), path=str(path)))
        except (Problem, *INVALID):
            warnings.append(str(job))
    return pending, pages


def _row(item, selected, pages, update, warnings):
    files, size, books = [], 0, []
    for path in sorted(selected, key=lambda p: [natural_key(part) for part in p.parts]):
        try:
            if path.suffix.lower() not in {'.mobi', '.pdf', '.epub'}:
                raise ValueError
            size += path.stat().st_size
            files.append(str(path))
            if path in item['packed_titles']:
                books.append(dict(file=str(path), title=item['packed_titles'][path],
                                  number=item['packed_numbers'][path], document=path in item['documents']))
        except (ValueError, OSError):
            warnings.append(str(path))
    ends = {unit: max(points, key=Decimal) for unit, points in item['units'].items() if points}
    complete = selected == item['files']
    return dict(title=item['title'], local=ends if complete else {},
                inferred=sorted(item['inferred']) if complete else [],
                files=files, books=books, bytes=size, reading_pages=pages if complete else [], update=update)


def build(root, store, title=None, refreshed=None):
    """An offline snapshot describes local files. It is not a delivery receipt."""
    keyword = coverage.identity(title) if title is not None else ''
    if title is not None and not keyword:
        raise Problem('INVALID_OPTIONS', '请指定有效的系列名。')
    local, warnings = coverage.collect(root)
    catalogue = None
    if not title and not warnings:
        from .index import shelf_link
        catalogue = shelf_link(root, (local, warnings))
    reading = root / 'reading'
    source = reading / 'updates'
    reports = updates.latest_rows(source)
    try:
        bindings = updates.load_bindings(source)
    except Problem:
        bindings, reports = {}, {}
        warnings.append(str(source / 'bindings.json'))
    selection = coverage.matching_files(local, title) if title else None
    book_keys = {title_key(name) for item in local.values() for path, name in item['packed_titles'].items()
                 if selection is None or path in selection}
    exact = keyword in local or keyword in book_keys

    def matches(key):
        return keyword == key if exact else keyword in key

    tasks, pages = _tasks(root, store, warnings, matches)
    queue = []
    for q in _queue(reading, warnings):
        packed = title_key(q['title']) in book_keys
        if matches(coverage.identity(q['title'])) or packed:
            if packed and q['kind'] == 'want' and q['status'] == 'waiting_for_source':
                q['local_candidate'] = True
            queue.append(q)
    series = []
    for key, item in local.items():
        selected = item['files'] if selection is None else item['files'] & selection
        if not selected:
            continue
        update = (_update(item, bindings.get(key, {}), reports.get(key), warnings)
                  if selected - item['documents'] else {'state': 'document'})
        row = _row(item, selected, pages.get(key, []), update, warnings)
        if row['files']:
            series.append(row)
    series.sort(key=lambda row: (not row['reading_pages'], row['update']['state'] not in ('updates', 'gaps'),
                                 row['title']))
    files = [Path(path) for row in series for path in row['files']]
    counts = dict(series=len(series), files=len(files), bytes=sum(row['bytes'] for row in series),
                  pdf=sum(p.suffix.lower() == '.pdf' for p in files),
                  native=sum(p.suffix.lower() == '.mobi' for p in files),
                  epub=sum(p.suffix.lower() == '.epub' for p in files),
                  reading_pages=sum(len(row['reading_pages']) for row in series),
                  updates=dict(Counter(row['update']['state'] for row in series)),
                  pending_tasks=len(tasks), queue=len(queue))
    code = (refreshed or {}).get('exit_code', 0) or (2 if warnings else 0)
    prefix = 'filtered' if keyword else 'index'
    return dict(schema_version=1, state='partial' if code else 'completed', exit_code=code, counts=counts,
                generated_at=datetime.now().astimezone().isoformat(timespec='seconds'), title=title,
                **({'catalogue': catalogue} if catalogue else {}),
                refreshed=refreshed is not None, tasks=tasks, queue=queue, series=series,
                warnings=sorted(set(warnings)), report=str(store / (prefix + '.html')),
                manifest=str(store / (prefix + '.json')))


def overview(root, title=None, refresh=False, progress=None):
    from kindletool.library.shelf_view import render
    from kindletool.tasks.view import write_html
    store = root / 'reading/overview'
    store.mkdir(parents=True, exist_ok=True)
    with exclusive(store / '.overview.lock'):
        live = updates.refresh(root, title, progress=progress) if refresh else None
        data = build(root, store, title, live)
        write_html(Path(data['report']), render(data))
        write_json(Path(data['manifest']), data)
    return data


def condensed(data):
    """Small agent response with paths to the full snapshot and actionable deltas."""
    return {**{k: v for k, v in data.items() if k != 'series'},
            'to_add': [dict(title=row['title'], **row['update']) for row in data['series']
                       if row['update']['state'] in ('updates', 'gaps')]}


def main(argv):
    from kindletool.library.shelf_view import display
    parser = updates.Parser(prog='kindle.py library overview', description='汇总本机分册、任务、阅读队列和查新记录。',
                            allow_abbrev=False)
    parser.add_argument('--title', help='按系列名、单册原题或文件名筛选')
    parser.add_argument('--details', action='store_true', help='在 JSON 中列出每套书与文件')
    parser.add_argument('--refresh', action='store_true', help='先主动联网查一次目录')
    parser.add_argument('--open', action='store_true', help='用默认浏览器打开离线报告')
    output = parser.add_mutually_exclusive_group()
    output.add_argument('--json', action='store_true')
    output.add_argument('--text', action='store_true')
    args = None
    try:
        args = parser.parse_args(argv)
        def progress(row, done, total):
            print(f'[{done}/{total}] {row["title"]}', file=sys.stderr, flush=True)
        data = overview(ROOT, args.title, args.refresh, progress if args.text else None)
        if args.open:
            try:
                os.startfile(data['report'])
            except OSError:
                data['warnings'].append('请手动打开 ' + data['report'])
                data.update(state='partial', exit_code=data['exit_code'] or 2)
    except (Exception, KeyboardInterrupt) as exc:
        problem = classify(exc, 'overview')
        data = dict(schema_version=1, **problem.outcome())
        if problem.code == 'BOOK_NOT_FOUND':
            data['next_action'] = dict(owner='agent', action='check_local_title', message='请先离线核对本机系列名。')
        elif problem.code == 'INVALID_OPTIONS':
            data['next_action'] = dict(owner='agent', action='correct_options', message='请查看 library overview --help。')
        elif problem.code == 'TASK_BUSY':
            data['next_action'] = dict(owner='agent', action='wait', message='等当前查新或书架刷新结束。')
    if data.get('error'):
        data = enrich(data, stage='overview')
    elif 'counts' in data:
        n = data['counts']
        data['reply'] = f"书架已整理 {n['series']} 套、{n['files']} 册，未完成任务 {n['pending_tasks']} 个。"
        candidates = sum(bool(q.get('local_candidate')) for q in data['queue'])
        if candidates:
            data['reply'] += f'想读队列中有 {candidates} 项已有同名 EPUB，请先核对版本。'
        if data['state'] == 'partial':
            notices = [w for w in data['warnings'] if not w.startswith('请手动打开 ')]
            data.update(updates.partial_feedback(n['updates'] if data['refreshed'] else {}, notices,
                                                 data['reply'], open_failed=len(notices) != len(data['warnings'])))
    if args and args.text:
        display(data, args.details or args.title)
    else:
        result = condensed(data) if 'series' in data and not (args.details or args.title) else data
        print(json.dumps(result, ensure_ascii=False))
    return data['exit_code']
