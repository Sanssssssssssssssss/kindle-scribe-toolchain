"""Associate verified local comics with collections and retire approved cloud originals."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import sys
from time import sleep


if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from kindletool.library.amazon import session
from kindletool.comics.bundles import ROOT, read_json, write_json
from kindletool.comics.bundles import selected_sources
from kindletool.library.reading import title_key
from kindletool.library.tags import create_account_collection
from kindletool.library.registry import load as load_registry, merge as merge_registry
from kindletool.paths import SITE


def await_install(job, watch):
    while not (job / 'install-complete.json').exists():
        if not watch:
            raise ValueError('Finish and verify the Kindle replacements first.')
        sleep(20)
    installed = read_json(job / 'install-complete.json')
    workflow = read_json(job / 'workflow.json') if (job / 'workflow.json').exists() else {}
    expected_sources = 0 if workflow.get('operation') == 'add' else len(selected_sources(job))
    built = read_json(job / 'build-results.json')
    if not built or any(row.get('verified') is not True for row in built):
        raise ValueError('The task lacks verified replacement books.')
    expected_books = len(built)
    if installed['source_files'] != expected_sources or installed['books'] != expected_books:
        raise ValueError('The finished installation differs from the task manifest.')
    if workflow.get('operation') == 'add':
        from kindletool.comics.workflow import checked_install
        checked_install(job)


def local_books(job):
    books = read_json(job / 'build-results.json')
    extra = job / 'additional-books.json'
    if extra.exists():
        books.extend(read_json(extra))
    if len({row['id'] for row in books}) != len(books):
        raise ValueError('The task contains duplicate native document identifiers.')
    return books


def assignments(client, job, books):
    review = read_json(job / 'cloud-review.json') if (job / 'cloud-review.json').exists() else []
    collections = client.collections()
    by_id = {item['collectionId']: item for item in collections}
    usage = defaultdict(set)
    counts = defaultdict(Counter)
    tags_by_source = {}
    replacement_file = job / 'label-rebuild.json'
    history = read_json(replacement_file) if replacement_file.exists() else {}
    def replacement(identifier):
        seen = set()
        while identifier in history and history[identifier].get('state') in ('new_verified', 'old_deleted', 'renamed', 'done'):
            if identifier in seen:
                raise ValueError('The collection replacement history contains a cycle.')
            seen.add(identifier)
            identifier = history[identifier]['new_id']
        return identifier
    for group in review:
        for source in group['files']:
            ids = {replacement(value) for value in source['cloud'].get('collections') or []
                   if replacement(value) in by_id}
            tags_by_source[source['path']] = ids
            for collection_id in ids:
                usage[collection_id].add(group['series'])
                counts[group['series']][collection_id] += 1
    primary = {}
    for name in sorted({book['series'] for book in books}):
        specific = [key for key in counts[name] if usage[key] == {name}]
        exact = [key for key, item in by_id.items() if title_key(unescape(item['name'])) == title_key(name)]
        candidates = list(dict.fromkeys(exact + specific))
        if candidates:
            selected = max(candidates, key=lambda key: counts[name][key])
        else:
            selected = create_account_collection(client, name)
            by_id[selected] = {'collectionId': selected, 'name': name}
        primary[name] = selected
    groups = defaultdict(list)
    registry = []
    for book in books:
        ids = {primary[book['series']]}
        for path in book['source_paths']:
            ids.update(key for key in tags_by_source.get(path, set()) if len(usage[key]) > 1)
        for collection_id in ids:
            groups[collection_id].append(book['id'])
        registry.append({'id': book['id'], 'series': book['series'], 'title': book['title'],
                         'file': book['file'], 'sha256': book['sha256'], 'collection_ids': sorted(ids),
                         'active': True, 'archived': False})
    return groups, registry, by_id


def apply_tags(job, watch):
    await_install(job, watch)
    books = local_books(job)
    with session(SITE) as (client, login):
        groups, registry, collection_index = assignments(client, job, books)
        write_json(job / 'local-tag-plan.json', {'books': registry, 'groups': groups})
        known = load_registry(ROOT / 'catalog' / '本地合订本标签.json')['books']
        baseline_path = job / 'tag-baseline.json'
        baseline = read_json(baseline_path) if baseline_path.exists() else {}
        previous_file = job / 'tag-results.json'
        previous = {row['collection_id']: row for row in read_json(previous_file)} if previous_file.exists() else {}
        submitted = []
        for collection_id, documents in groups.items():
            documents = list(dict.fromkeys(documents))
            current_count = client.collection_content(collection_id)['member_count']
            registered = {row['id'] for row in known if collection_id in row.get('collection_ids', [])}
            if current_count < len(registered):
                raise ValueError('The account has fewer members than the local label registry.')
            missing = [key for key in documents if key not in registered]
            cached = previous.get(collection_id)
            if cached and set(cached['document_ids']) == set(documents) and current_count == cached['account_member_count']:
                expected_count = current_count
            else:
                if collection_id not in baseline:
                    baseline[collection_id] = {'expected_member_count': current_count + len(missing),
                                               'document_ids': documents}
                    write_json(baseline_path, baseline)
                if set(baseline[collection_id]['document_ids']) != set(documents):
                    raise ValueError('The native tag scope changed after submission began.')
                expected_count = baseline[collection_id]['expected_member_count']
            if current_count != expected_count:
                if not missing or current_count > expected_count:
                    raise ValueError('Collection membership changed outside this job. Check the existing label.')
                client.add_local_books(collection_id, missing)
                for attempt in range(30):
                    sleep(1)
                    current_count = client.collection_content(collection_id)['member_count']
                    if current_count == expected_count:
                        break
                    if attempt == 14:
                        client.add_local_books(collection_id, missing)
                if current_count != expected_count:
                    raise ValueError(f'Collection {collection_id} expected {expected_count} members, '
                                     f'but account readback returned {current_count}.')
            submitted.append({'collection_id': collection_id,
                              'name': unescape(collection_index[collection_id]['name']),
                              'document_ids': documents,
                              'account_member_count': current_count,
                              'account_associations_verified': True,
                              'device_verified': False})
            write_json(job / 'tag-results.json', submitted)
            print(json.dumps({'tagged_collections': len(submitted), 'total': len(groups),
                              'last': submitted[-1]['name']}, ensure_ascii=False), flush=True)
    merge_registry(ROOT / 'catalog' / '本地合订本标签.json', registry,
                   state='account_associations_verified', device_verified=False)
    write_json(job / 'tags-after-cleanup.json', [
        {'collection_id': row['collection_id'], 'name': row['name'],
         'local_documents': len(row['document_ids']), 'account_member_count': row['account_member_count'],
         'expected_member_count': row['account_member_count'], 'verified': True, 'device_verified': False}
        for row in submitted])
    write_json(job / 'tags-complete.json', {'books': len(registry), 'collections': len(groups),
                                           'state': 'account_associations_verified',
                                           'device_verified': False})


def clean_cloud(job, watch, apply):
    if not apply:
        raise ValueError('Use --apply for the approved permanent deletion of cloud originals.')
    await_install(job, watch)
    while not (job / 'tags-complete.json').exists():
        if not watch:
            raise ValueError('Submit the replacement collection associations first.')
        sleep(20)
    review = read_json(job / 'cloud-review.json')
    targets = {source['amazon_id']: source['cloud'] for group in review for source in group['files']}
    files = [source for group in review for source in group['files']]
    if len(files) != len(targets) or len({source['path'] for source in files}) != len(files):
        raise ValueError('The cloud review contains duplicate identifiers or source paths.')
    if not targets or any(row['kind'] != 'KindlePDoc' for row in targets.values()):
        raise ValueError('Cloud retirement requires an explicit personal-document scope.')
    scope_hash = sha256('\n'.join(sorted(targets)).encode('utf-8')).hexdigest()
    if not (job / 'authorization.json').exists():
        raise ValueError('Record the explicitly approved cloud scope in authorization.json first.')
    authorization = read_json(job / 'authorization.json')
    if (authorization.get('scope_hash') != scope_hash
            or authorization.get('approved_count', authorization.get('count')) != len(targets)
            or authorization.get('permanent_cloud_deletion') is not True):
        raise ValueError('A matching explicit permanent-deletion authorization is required.')
    source_paths = [path for book in read_json(job / 'device-results.json') for path in book['removed_sources']]
    approved_paths = {source['path'] for group in review for source in group['files']}
    if len(source_paths) != len(set(source_paths)) or set(source_paths) != approved_paths:
        raise ValueError('The original downloads do not have complete verified replacement coverage.')
    result_path = job / 'cloud-removal.json'
    result = read_json(result_path) if result_path.exists() else {'scope_hash': scope_hash, 'submitted': []}
    if result['scope_hash'] != scope_hash:
        raise ValueError('The approved cloud deletion scope has changed.')
    with session(SITE) as (client, login):
        before = client.snapshot()
        if before['failures']:
            raise ValueError('The account inventory is incomplete.')
        current = {item['asin']: item for item in before['items']}
        collection_ids = {item['collectionId'] for item in client.collections()}
        for identifier, original in targets.items():
            if identifier in current and (current[identifier]['kind'] != original['kind']
                                          or current[identifier]['title'] != original['title']):
                raise ValueError('An approved cloud title changed after the library inventory.')
        pending = [identifier for identifier in targets if identifier in current]
        for start in range(0, len(pending), 20):
            batch = pending[start:start + 20]
            for identifier in batch:
                labels = [value for value in targets[identifier].get('collections') or [] if value in collection_ids]
                client.remove_personal_document_labels(identifier, labels)
            client.delete_personal_documents(batch)
            result['submitted'] = sorted(set(result['submitted']) | set(batch))
            result['state'] = 'deletion_submitted'
            write_json(result_path, result)
            print(json.dumps({'cloud_deletion_submitted': len(result['submitted']), 'scope': len(targets)}), flush=True)
        expected_others = {row['asin'] for row in before['items'] if row['asin'] not in targets}
        original_account = job / 'account-before.json'
        if original_account.exists():
            expected_others.update(row['asin'] for row in read_json(original_account)['items']
                                   if row['asin'] not in targets)
        for attempt in range(10):
            after = client.snapshot()
            if after['failures']:
                raise ValueError('The final account inventory is incomplete.')
            remaining = [row for row in after['items'] if row['asin'] in targets]
            actual_others = {row['asin'] for row in after['items'] if row['asin'] not in targets}
            if not remaining and expected_others == actual_others:
                break
            sleep(2)
        write_json(job / 'account-after.json', after)
        if remaining:
            result.update(state='needs_retry', remaining=[row['asin'] for row in remaining])
            write_json(result_path, result)
            raise ValueError('Some approved cloud originals remain. Resume this command to retry them.')
        if expected_others != actual_others:
            raise ValueError('The unrelated account inventory changed during cleanup.')
        result.update(state='verified_empty', remaining=[], approved_count=len(targets),
                      account_remaining=len(after['items']))
        write_json(result_path, result)
        tag_plan = read_json(job / 'local-tag-plan.json')
        protected_collections = set(tag_plan['groups'])
        old_collections = {value for row in targets.values() for value in row.get('collections') or []
                           if value in collection_ids}
        removed_labels = []
        for collection_id in sorted(old_collections - protected_collections):
            content = client.collection_content(collection_id)
            if content['member_count'] == 0:
                client.call('DeleteCollections', {'collectionList': [{'collectionId': collection_id}]}, collection=True)
                removed_labels.append(collection_id)
        result['empty_old_collections_removed'] = removed_labels
        write_json(result_path, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('tags', 'cloud-cleanup'))
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--watch', action='store_true')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    job = args.job.resolve(strict=True)
    if args.action == 'tags':
        apply_tags(job, args.watch)
    else:
        clean_cloud(job, args.watch, args.apply)


if __name__ == '__main__':
    main()
