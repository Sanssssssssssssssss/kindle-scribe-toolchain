"""Retire native tag references only after a verified whole-book reading archive."""

from collections import defaultdict
from hashlib import file_digest
from html import unescape
from pathlib import Path, PurePosixPath
from time import sleep

from kindletool.library.amazon import session
from kindletool.comics.bundles import read_json, write_json
from kindletool.library.bundle_labels import wait_count
from kindletool.library.registry import load, merge
from kindletool.library.tags import create_account_collection
from kindletool.paths import SITE


def archived_books(root, registry, backup_ids=None):
    state = root / 'reading' / 'state.json'
    if not state.exists():
        return {}
    # Match the original device identifiers and reader paths. Backups are located
    # by ID under the current recovery root, independently of the old PC paths.
    queue = read_json(state, raw=True)
    active = {(item.get('device_id'), path) for item in queue.get('want', [])
              if item.get('status') in ('sent', 'on_device') for path in item.get('device_paths', [])}
    active.update((device, path) for device, paths in queue.get('active_device_paths', {}).items()
                  for path in paths)
    indexed = defaultdict(list)
    for row in registry['books']:
        if row.get('collection_ids'):
            indexed[Path(row['file']).name].append(row)
    ready = {}
    for task in reversed(queue.get('finished', [])):
        for book in task.get('books', []):
            if backup_ids is not None and book.get('backup_id') not in backup_ids:
                continue
            if book.get('status') != 'removed' or (task['device_id'], book['path']) in active:
                continue
            candidates = indexed[PurePosixPath(book['path']).name]
            if len(candidates) != 1 or candidates[0]['id'] in ready:
                continue
            row = candidates[0]
            backup = (root / 'recovery' / book['backup_id']).resolve()
            if not backup.is_relative_to((root / 'recovery').resolve()):
                raise ValueError('A reading backup path escapes the recovery directory.')
            manifest = read_json(backup / 'backup.json', raw=True)
            entries = manifest['files']
            if (manifest['device'] != task['device_id'] or not entries
                    or entries[0]['path'] != book['path'] or entries[0]['sha256'] != row['sha256']):
                raise ValueError('The reading archive does not match the native document.')
            for index, entry in enumerate(entries):
                filename = entry.get('file', f'{index}.dat')
                if Path(filename).name != filename or '/' in filename or '\\' in filename:
                    raise ValueError('A reading archive contains an invalid backup filename.')
                with (backup / filename).open('rb') as stream:
                    if file_digest(stream, 'sha256').hexdigest() != entry['sha256']:
                        raise ValueError('A reading archive failed checksum verification.')
            ready[row['id']] = str(backup)
    return ready


def cleanup(client, root, ready):
    registry_path = root / 'catalog' / '本地合订本标签.json'
    registry = load(registry_path)
    journal_path = root / 'reading' / 'native-tag-cleanup.json'
    journal = read_json(journal_path) if journal_path.exists() else {}
    collections = {row['collectionId']: row for row in client.collections()}
    snapshot = client.snapshot()
    if snapshot['failures']:
        raise ValueError('Account inventory is incomplete; preserve the existing labels.')
    owned = {row['asin']: row for row in snapshot['items']}
    groups = {cid for book in registry['books'] if book['id'] in ready for cid in book['collection_ids']}
    pending = []
    completed = []
    for cid in sorted(groups):
        known = {row['id'] for row in registry['books'] if cid in row.get('collection_ids', [])}
        retired = known & set(ready)
        remaining = known - retired
        saved = journal.get(cid)
        if saved is None:
            if cid not in collections:
                pending.append({'collection_id': cid, 'reason': 'collection_missing'})
                continue
            content = client.collection_content(cid)
            owned_ids = {row['asin'] for row in content['items']}
            if (not owned_ids <= set(owned) or owned_ids & known
                    or content['member_count'] != len(known) + len(owned_ids)):
                pending.append({'collection_id': cid, 'reason': 'unregistered_members_preserved'})
                continue
            saved = {'state': 'planned', 'name': unescape(collections[cid]['name']),
                     'locale': collections[cid].get('locale', 'en_GB'), 'retired': sorted(retired),
                     'remaining': sorted(remaining), 'owned': sorted(owned_ids),
                     'archive_proofs': {key: ready[key] for key in retired}}
            journal[cid] = saved
            write_json(journal_path, journal)
        if set(saved['retired']) != retired or set(saved['remaining']) != remaining:
            raise ValueError('A pending tag cleanup changed scope; preserve it for review.')
        expected = len(saved['remaining']) + len(saved['owned'])
        if expected and not saved.get('new_id'):
            saved.update(new_id=create_account_collection(client, saved['name'] + '（归档整理）'), state='created')
            write_json(journal_path, journal)
        if expected and saved['state'] == 'created':
            for attempt in range(3):
                for identifier in saved['owned']:
                    client.add_books(saved['new_id'], [owned[identifier]])
                    sleep(2)
                client.add_local_books(saved['new_id'], saved['remaining'])
                try:
                    content = wait_count(client, saved['new_id'], expected, attempts=10)
                    if {row['asin'] for row in content['items']} != set(saved['owned']):
                        raise ValueError('Owned books were not preserved in the replacement label.')
                    break
                except ValueError:
                    if attempt == 2:
                        raise
            saved['state'] = 'new_verified'
            write_json(journal_path, journal)
        if saved['state'] in ('planned', 'new_verified'):
            content = client.collection_content(cid)
            if (content['member_count'] != len(known) + len(saved['owned'])
                    or {row['asin'] for row in content['items']} != set(saved['owned'])):
                raise ValueError('The old label changed while preparing the replacement.')
            result = client.call('DeleteCollections', {'collectionList': [{'collectionId': cid}]}, collection=True)
            if result.get('deleteCollectionsItem', {}).get('DeleteCollectionsStatus') != 'DELETE_SUCCEEDED':
                raise ValueError('The old label was not retired.')
            saved['state'] = 'old_deleted'
            write_json(journal_path, journal)
        if saved['state'] == 'old_deleted':
            for attempt in range(30):
                if cid not in {row['collectionId'] for row in client.collections()}:
                    break
                sleep(1)
            else:
                raise ValueError('The old label remains listed after deletion.')
            if expected:
                result = client.call('EditCollection', {'collectionId': saved['new_id'],
                    'newCollectionName': saved['name'], 'locale': saved['locale']}, collection=True)
                if result.get('editCollectionItem', {}).get('RenameCollectionStatus') != 'RENAME_SUCCEEDED':
                    raise ValueError('The remaining books need the original series label name.')
            saved['state'] = 'renamed'
            write_json(journal_path, journal)
        if expected:
            wait_count(client, saved['new_id'], expected)
        for row in registry['books']:
            if cid in row.get('collection_ids', []):
                row['collection_ids'].remove(cid)
                if row['id'] not in retired and expected:
                    row['collection_ids'].append(saved['new_id'])
                if row['id'] in retired:
                    row.update(archived=True, active=False, archive=ready[row['id']])
        merge(registry_path, registry['books'], device_verified=False)
        saved['state'] = 'done'
        write_json(journal_path, journal)
        completed.append(cid)
    fully_retired = sum(row['id'] in ready and not row.get('collection_ids') for row in registry['books'])
    return {'archived_documents': len(ready), 'retired_documents': fully_retired, 'collections_updated': len(completed),
            'pending': pending, 'cloud_book_records_deleted': 0, 'device_verified': False}


def run(root, action, apply=False, *, backup_ids=None):
    registry = load(root / 'catalog' / '本地合订本标签.json')
    ready = archived_books(root, registry, backup_ids)
    if action == 'status' or not apply:
        return {'registered_books': len(registry['books']), 'archived_ready_for_tag_cleanup': list(ready),
                'applied': False}
    if not ready:
        return {'retired_documents': 0, 'collections_updated': 0, 'pending': []}
    with session(SITE) as (client, login):
        return cleanup(client, root, ready)
