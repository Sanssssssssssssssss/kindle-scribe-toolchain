"""Bounded USB and account operations. No queue-wide sync or cloud deletion."""
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from kindle import reading_device
from kindletool.comics.bundles import read_json, write_json
from kindletool.library.reading import ReadingQueue, described_books
from kindletool.paths import ROOT
from .errors import Problem
from .progress import exclusive, now


def inventory(device_id):
    data = reading_device('inventory', '--limit', '0')
    if device_id and data['device_id'] != device_id:
        raise Problem('DEVICE_CHANGED')
    if len(data['books']) != data['book_count']:
        raise Problem('DEVICE_DIFF', '设备书目不完整。')
    return data


def files(snapshot):
    return {row['path']: row['bytes'] for row in snapshot['books']}


def expect_changes(before, after, installed, removed):
    expected = files(before)
    for row in installed:
        expected[row['kindle_path']] = row['bytes']
    for path in removed:
        expected.pop(path, None)
    actual = files(after)
    if expected != actual:
        raise Problem('DEVICE_DIFF', changed=sorted(k for k in expected.keys() | actual.keys()
                                                   if actual.get(k) != expected.get(k))[:20])


def preflight(report, work, options, current):
    before_file = report.job / 'inventory-before.json'
    if not before_file.exists():
        write_json(before_file, current)
    before = read_json(before_file)
    if before['device_id'] != current['device_id']:
        raise Problem('DEVICE_CHANGED')
    books = [] if options.get('archive_only') else read_json(work / 'build-results.json')
    targets = {'documents/KindleTool/' + row['series'] + '/' + Path(row['file']).name: row['bytes']
               for row in books}
    present = files(current)
    if any(p in present and present[p] != size for p, size in targets.items()):
        raise Problem('OUTPUT_CONFLICT')
    required = sum(size for p, size in targets.items() if p not in present)
    if required and current['free_bytes'] < required + 100_000_000:
        raise Problem('DEVICE_FULL', required_bytes=required, reserve_bytes=100_000_000,
                      free_bytes=current['free_bytes'])
    chosen = options.get('remove', [])
    old = {row['path']: row for row in described_books(before)}
    active = {row['path']: row for row in described_books(current)}
    for path in chosen:
        if path not in old:
            raise Problem('BOOK_NOT_FOUND', path=path)
        if path.casefold() in {p.casefold() for p in targets} or not old[path]['can_archive_remove']:
            raise Problem('BOOK_PROTECTED', path=path)
        if path not in active:
            if path not in report.data.get('backup_ids', {}):
                raise Problem('DEVICE_DIFF', path=path)
        elif not active[path]['can_archive_remove'] or old[path]['bytes'] != active[path]['bytes']:
            raise Problem('DEVICE_DIFF', path=path)
    reclaim = sum(active[p]['bytes'] + active[p]['sidecar_bytes'] for p in chosen if p in active)
    report.emit(device_id=current['device_id'], free_bytes=current['free_bytes'],
                capacity={'upload_bytes': required, 'minimum_free_estimate': current['free_bytes'] - required,
                          'final_free_estimate': current['free_bytes'] - required + reclaim})
    return before, [old[path] for path in chosen], len(books)


def archive_batch(report, entries, before, installed):
    """Pin backup IDs before any delete. MTP rechecks the archived bytes at removal."""
    data = report.data
    device = data['device_id']
    backup_ids = dict(data.get('backup_ids', {}))
    for book in entries:
        backup_ids.setdefault(book['path'], f'{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid4().hex[:8]}')
    report.stage('archive', len(entries), '册', backup_ids=backup_ids)
    directory = ROOT / 'reading'
    directory.mkdir(parents=True, exist_ok=True)
    with exclusive(directory / '.lock'):
        current = inventory(device)
        present = files(current)
        gone = [p for p in backup_ids if p not in present]
        expect_changes(before, current, installed, gone)
        queue = ReadingQueue(ROOT, directory, reading_device, None, None)
        queue.inventory = current
        finished = queue.state['finished']
        for number, book in enumerate(entries, 1):
            path = book['path']
            key = backup_ids[path]
            prior = next((item for item in finished if item.get('task_id') == data['task_id']
                          and item['title'] == path), None)
            if prior:
                if path in present or prior['books'][0]['backup_id'] != key:
                    raise Problem('DEVICE_DIFF', path=path)
            else:
                if path in present and present[path] != book['bytes']:
                    raise Problem('DEVICE_DIFF', path=path)
                # An absent file is accepted only by MTP's verified archive recovery path.
                reading_device('archive', path, '--device-id', device, '--backup-id', key)
                item = {**book, 'backup_id': key, 'status': 'queued'}
                queue.finish_book(item, device)
                if item['status'] != 'removed':
                    raise Problem('ARCHIVE_FAILED', path=path)
                finished.append({'id': 'F-' + uuid4().hex[:8], 'task_id': data['task_id'],
                                 'series': False, 'title': path, 'requested': now(), 'books': [item],
                                 'device_id': device, 'status': 'removed'})
                queue.save()
            backups = {p: str(ROOT / 'recovery' / backup_ids[p]) for p in
                       (row['path'] for row in entries[:number])}
            report.advance(number, archived=number, backups=backups)


def device_steps(report, work, options, invoke, verify_stage):
    data = report.data
    report.stage('inventory')
    current = inventory(data.get('device_id') or options.get('device_id'))
    before, old, count = preflight(report, work, options, current)
    installed = install(report, work, count, invoke, verify_stage) if count else []
    if old:
        archive_batch(report, old, before, installed)
    report.stage('audit')
    final = inventory(data['device_id'])
    expect_changes(before, final, installed, options.get('remove', []))
    write_json(report.job / 'inventory-final.json', final)
    report.emit(usb_released=True, free_bytes=final['free_bytes'], book_count=final['book_count'],
                inventory_file=str(report.job / 'inventory-final.json'))


def install(report, work, count, invoke, verify_stage):
    report.stage('usb', count, '册')
    invoke(work, 'install', report)
    verify_stage(report, work, 'usb')
    installed = read_json(work / 'device-results.json')
    if not (work / 'queue-link.json').exists() or read_json(work / 'queue-link.json')['state'] == 'pending_queue_lock':
        invoke(work, 'link-reading', report)
    link = read_json(work / 'queue-link.json')
    if link['state'] == 'pending_queue_lock':
        raise Problem('DEVICE_BUSY')
    report.emit(queue_link=link)
    return installed


def account_steps(report, work, options, invoke, verify_stage):
    data = report.data
    if options.get('tags'):
        if 'tags' not in data['receipts']:
            report.stage('tags')
            invoke(work, 'tags', report)
        verify_stage(report, work, 'tags')
        rows = read_json(work / 'tag-results.json')
        report.emit(tags=[{'name': row['name'], 'submitted': len(row['document_ids']),
                           'account_count': row['account_member_count'],
                           'individual_members_confirmed': False} for row in rows])
    if options.get('cleanup_tags') and 'cleanup' not in data:
        from kindletool.library.local_tags import run
        report.stage('cleanup')
        result = run(ROOT, 'sync', apply=True, backup_ids=set(data['backup_ids'].values()))
        write_json(report.job / 'cleanup.json', result)
        if result['pending']:
            raise Problem('TAG_INCOMPLETE', pending=len(result['pending']))
        report.emit(cleanup=result)
