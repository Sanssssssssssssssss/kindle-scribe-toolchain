"""Rebuild series collections whose deleted documents leave stale memberships."""

import argparse
from html import unescape
import json
from pathlib import Path
from time import sleep

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from kindletool.library.amazon import session
from kindletool.comics.bundles import ROOT, read_json, write_json
from kindletool.library.tags import create_account_collection
from kindletool.library.registry import merge as merge_registry
from kindletool.paths import SITE


def wait_count(client, collection_id, expected, attempts=30):
    for attempt in range(attempts):
        content = client.collection_content(collection_id)
        if content['member_count'] == expected:
            return content
        sleep(1)
    raise ValueError(f'Collection {collection_id} did not settle at {expected} members; '
                     f'last readback was {content["member_count"]}.')


def replace_registry(job, old_id, new_id, name, document_ids):
    plan = read_json(job / 'local-tag-plan.json')
    if old_id in plan['groups']:
        if set(plan['groups'][old_id]) != set(document_ids):
            raise ValueError('The replacement collection scope changed.')
        plan['groups'][new_id] = plan['groups'].pop(old_id)
        for book in plan['books']:
            book['collection_ids'] = sorted({new_id if value == old_id else value
                                             for value in book['collection_ids']})
        write_json(job / 'local-tag-plan.json', plan)
    rows = read_json(job / 'tag-results.json')
    for row in rows:
        if row['collection_id'] in (old_id, new_id):
            row.update(collection_id=new_id, name=name, account_member_count=len(document_ids),
                       account_associations_verified=True, device_verified=False,
                       retired_collection_id=old_id)
    write_json(job / 'tag-results.json', rows)
    merge_registry(ROOT / 'catalog' / '本地合订本标签.json', plan['books'],
                   state='account_associations_verified', device_verified=False)


def publication_plan(job):
    path = job / 'label-publication-plan.json'
    if path.exists():
        return read_json(path)['groups']
    checks = read_json(job / 'tags-after-cleanup.json')
    plan = read_json(job / 'local-tag-plan.json')
    built_ids = {row['id'] for row in read_json(job / 'build-results.json')}
    groups = [row for row in checks if set(plan['groups'].get(row['collection_id'], []))
              and set(plan['groups'][row['collection_id']]) <= built_ids
              and row['expected_member_count'] == len(set(plan['groups'][row['collection_id']]))]
    write_json(path, {'groups': groups, 'books': len(built_ids),
                     'reason': 'Publish after local books are indexed; mixed device tag test passed.'})
    return groups


def repair(job, limit=0, refresh_all=False):
    cloud_review = job / 'cloud-review.json'
    has_cloud_sources = cloud_review.exists() and bool(read_json(cloud_review))
    if has_cloud_sources and read_json(job / 'cloud-removal.json')['state'] != 'verified_empty':
        raise ValueError('Verify the approved cloud originals are deleted before rebuilding labels.')
    if read_json(job / 'device-audit.json')['state'] != 'verified':
        raise ValueError('Verify the replacement files first.')
    checks = read_json(job / 'tags-after-cleanup.json')
    plan = read_json(job / 'local-tag-plan.json')
    journal_file = job / 'label-rebuild.json'
    journal = read_json(journal_file) if journal_file.exists() else {}
    candidates = publication_plan(job) if refresh_all else [row for row in checks if not row['verified']]
    for old_id, row in journal.items():
        if row['state'] != 'done' and old_id not in {item['collection_id'] for item in candidates}:
            candidates.append({'collection_id': old_id, 'verified': False,
                               'expected_member_count': len(row['document_ids'])})
    handled = 0
    with session(SITE) as (client, login):
        collections = {row['collectionId']: row for row in client.collections()}
        for check in candidates:
            old_id = check['collection_id']
            saved = journal.get(old_id)
            if saved and saved['state'] == 'done':
                continue
            documents = saved['document_ids'] if saved else list(dict.fromkeys(plan['groups'][old_id]))
            if check['expected_member_count'] != len(documents):
                raise ValueError('A shared collection contains unrelated members; keep it for review.')
            if saved is None:
                original = collections[old_id]
                content = client.collection_content(old_id)
                if content['items']:
                    raise ValueError('The old label still contains owned documents; preserve it for review.')
                saved = {'state': 'planned', 'name': unescape(original['name']),
                         'locale': original.get('locale', 'en_GB'), 'document_ids': documents,
                         'original': original, 'original_content': content,
                         'temporary_name': unescape(original['name']) + '（合订整理）'}
                journal[old_id] = saved
                write_json(journal_file, journal)
            if not saved.get('new_id'):
                saved['new_id'] = create_account_collection(client, saved['temporary_name'])
                saved['state'] = 'created'
                write_json(journal_file, journal)
            new_id = saved['new_id']
            if saved['state'] in ('created', 'planned'):
                if client.collection_content(new_id)['items']:
                    raise ValueError('The new collection unexpectedly contains owned documents.')
                for attempt in range(3):
                    client.add_local_books(new_id, documents)
                    try:
                        wait_count(client, new_id, len(documents), attempts=10)
                        break
                    except ValueError:
                        if attempt == 2:
                            raise
                        print(json.dumps({'label_retry': saved['name'], 'attempt': attempt + 2},
                                         ensure_ascii=False), flush=True)
                saved['state'] = 'new_verified'
                write_json(journal_file, journal)
            replace_registry(job, old_id, new_id, saved['name'], documents)
            if saved['state'] == 'new_verified':
                result = client.call('DeleteCollections', {'collectionList': [{'collectionId': old_id}]},
                                     collection=True)
                if result.get('deleteCollectionsItem', {}).get('DeleteCollectionsStatus') != 'DELETE_SUCCEEDED':
                    raise ValueError('The old collection was not deleted.')
                saved['state'] = 'old_deleted'
                write_json(journal_file, journal)
            if saved['state'] == 'old_deleted':
                for attempt in range(15):
                    if old_id not in {row['collectionId'] for row in client.collections()}:
                        break
                    sleep(1)
                else:
                    raise ValueError('The old collection remains listed after deletion.')
                result = client.call('EditCollection', {'collectionId': new_id,
                                     'newCollectionName': saved['name'], 'locale': saved['locale']}, collection=True)
                if result.get('editCollectionItem', {}).get('RenameCollectionStatus') != 'RENAME_SUCCEEDED':
                    raise ValueError('The verified new collection needs its final name.')
                saved['state'] = 'renamed'
                write_json(journal_file, journal)
            wait_count(client, new_id, len(documents))
            current = {row['collectionId']: row for row in client.collections()}
            if old_id in current or unescape(current[new_id]['name']) != saved['name']:
                raise ValueError('The replacement label name or retirement did not pass account readback.')
            saved['state'] = 'done'
            write_json(journal_file, journal)
            cloud = read_json(job / 'cloud-removal.json') if (job / 'cloud-removal.json').exists() else {}
            cloud['retired_series_collections'] = sorted({key for key, value in journal.items()
                                                         if value['state'] == 'done'})
            write_json(job / 'cloud-removal.json', cloud)
            handled += 1
            print(json.dumps({'rebuilt': handled, 'name': saved['name'], 'books': len(documents)},
                             ensure_ascii=False), flush=True)
            if limit and handled >= limit:
                break
    if refresh_all and all(journal.get(row['collection_id'], {}).get('state') == 'done' for row in candidates):
        write_json(job / 'label-publication-complete.json', {'collections': len(candidates),
                    'books': len({identifier for row in candidates
                                  for identifier in journal[row['collection_id']]['document_ids']}),
                    'state': 'account_published_pending_device_sync'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--limit', type=int, default=0)
    parser.add_argument('--refresh-all', action='store_true')
    parser.add_argument('--plan-only', action='store_true')
    args = parser.parse_args()
    job = args.job.resolve(strict=True)
    if args.plan_only:
        print(json.dumps({'publication_groups': len(publication_plan(job))}))
    else:
        repair(job, args.limit, args.refresh_all)


if __name__ == '__main__':
    main()
