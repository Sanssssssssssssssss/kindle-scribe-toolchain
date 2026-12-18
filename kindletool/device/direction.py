"""Install metadata-only direction changes while retaining each book's reading data."""

import argparse
from datetime import datetime, timezone
import json
import msvcrt
from pathlib import Path
import sys
from uuid import uuid4

CODE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE_ROOT))
from kindletool.paths import ROOT

from kindletool.device.transfer import CoverKindle, send_cover
from kindletool.comics.bundles import read_json, write_json
from kindletool.device.mtp import (WindowsMTP, archive_book, backup_file, checked_parts, device_hash,
                           device_id, inventory, load_backup, send_file, verify_backup)
from kindletool.comics.direction import commit_current_files, digest


def retain_notes(device, storage, backup, entries, book_path):
    prefix = str(Path(book_path).with_suffix('.sdr')).replace('\\', '/') + '/'
    restored = 0
    for index, entry in enumerate(entries[1:], 1):
        if not entry['path'].startswith(prefix):
            raise ValueError('Reading-data backup does not belong to this exact comic.')
        parts = checked_parts(entry['path'])
        if storage.find_path(parts) is not None:
            continue
        parent = storage
        for part in parts[:-1]:
            parent = device.create_folder(parent, part)
        send_file(device, parent, parts[-1], backup_file(backup, index, entry), entry['sha256'])
        restored += 1
    return restored


def install(job):
    prepared = read_json(job / 'direction-prepared.json')
    plan = read_json(job / 'direction-plan.json')
    if prepared['books'] != len(plan['books']):
        raise ValueError('Finish all local direction preparations first.')
    journal_file = job / 'direction-device-results.json'
    journal = read_json(journal_file) if journal_file.exists() else {}
    with (ROOT / '.device.lock').open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        device = CoverKindle(None)
        device.startup()
        try:
            if device.wpd_error:
                raise ValueError(str(device.wpd_error))
            matches = [value for value in device.wpd.enumerate_devices() if 'vid_1949' in value.casefold()]
            if len(matches) != 1:
                raise ValueError('Connect one Scribe in USB file-transfer mode.')
            WindowsMTP.open(device, matches[0], None)
            if device_id(device) != plan['device_id']:
                raise ValueError('The connected Kindle differs from the direction plan.')
            storage = device.filesystem_cache.entries[0]
            before = inventory(device, storage, '', 0)
            write_json(job / 'device-before.json', before)
            for row in plan['books']:
                if digest(row['file']) != row['sha256']:
                    raise ValueError('A prepared direction file differs from its receipt.')
                state = journal.get(row['id'])
                fresh_backup = state is None
                parts = checked_parts(row['kindle_path'])
                if len(parts) < 4 or parts[1] != 'KindleTool':
                    raise ValueError('Only exact managed comic paths can be updated.')
                present = storage.find_path(parts)
                if state and state['state'] == 'done':
                    if present is None or device_hash(device, present) != row['sha256']:
                        raise ValueError('A completed direction update no longer matches the device.')
                    continue
                if state is None:
                    if present is None or present.is_folder or present.is_system or not present.can_delete:
                        raise ValueError('The planned comic cannot be safely updated.')
                    archive_id = f'{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid4().hex[:8]}'
                    archive = archive_book(device, present, row['kindle_path'], archive_id, 'archive')
                    backup = Path(archive['backup'])
                    entries = load_backup(backup, plan['device_id'], row['kindle_path'])
                    verify_backup(backup, entries)
                    if entries[0]['sha256'] not in (row['source_sha256'], row['sha256']):
                        raise ValueError('The device book changed after planning; its backup was retained.')
                    state = {'state': 'backed_up', 'backup': str(backup),
                             'original_sha256': entries[0]['sha256'], 'kindle_path': row['kindle_path']}
                    journal[row['id']] = state
                    write_json(journal_file, journal)
                backup = Path(state['backup'])
                entries = load_backup(backup, plan['device_id'], row['kindle_path'])
                verify_backup(backup, entries)
                parent = storage.find_path(parts[:-1])
                if parent is None:
                    raise ValueError('The original managed book folder is missing.')
                current_digest = entries[0]['sha256'] if fresh_backup else (device_hash(device, present) if present else None)
                if present is not None and current_digest != row['sha256']:
                    if current_digest != state['original_sha256']:
                        raise ValueError('An unexpected file occupies the managed comic path.')
                    device.delete_file_or_folder(present)
                    present = None
                try:
                    send_file(device, parent, parts[-1], Path(row['file']), row['sha256'])
                    send_cover(device, storage, parent, row)
                except Exception:
                    partial = storage.find_path(parts)
                    if partial is not None:
                        device.delete_file_or_folder(partial)
                    send_file(device, parent, parts[-1], backup_file(backup, 0, entries[0]), entries[0]['sha256'])
                    state['state'] = 'rolled_back'
                    write_json(journal_file, journal)
                    raise
                restored = retain_notes(device, storage, backup, entries, row['kindle_path'])
                state.update(state='done', sha256=row['sha256'], notes_retained=True,
                             missing_notes_restored=restored, cover_verified=True)
                write_json(journal_file, journal)
                progress = {'completed': sum(value['state'] == 'done' for value in journal.values()),
                            'total': len(plan['books']), 'last': row['title'], 'direction': plan['direction']}
                write_json(job / 'direction-progress.json', progress)
                print(json.dumps(progress, ensure_ascii=False), flush=True)
            after = inventory(device, storage, '', 0)
            write_json(job / 'device-after.json', after)
            if {row['path'] for row in before['books']} != {row['path'] for row in after['books']}:
                raise ValueError('The book file list changed during direction updates.')
        finally:
            device.shutdown()
    commit_current_files(job, plan)
    write_json(job / 'direction-complete.json', {'books': len(plan['books']), 'direction': plan['direction'],
                'book_files': after['book_count'], 'page_order': 'unchanged', 'reading_data': 'retained_and_archived',
                'device_gesture_verified': False})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('job', type=Path)
    install(parser.parse_args().job.resolve(strict=True))
