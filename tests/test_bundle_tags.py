"""Account collection reads can lag behind successful writes for several requests."""

from contextlib import nullcontext
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import kindletool.library.bundle_account as account


class BundleTagTest(unittest.TestCase):
    def test_series_alias_survives_multiple_collection_replacements(self):
        class Client:
            def collections(self):
                return [{'collectionId': 'latest', 'name': 'Short alias'}]

        with TemporaryDirectory() as directory:
            job = Path(directory)
            (job / 'cloud-review.json').write_text(json.dumps([{'series': 'Comic', 'files': [
                {'path': 'documents/old.mobi', 'cloud': {'collections': ['first']}}]}]))
            (job / 'label-rebuild.json').write_text(json.dumps({
                'first': {'new_id': 'second', 'state': 'done'},
                'second': {'new_id': 'latest', 'state': 'done'}}))
            books = [{'id': 'native', 'series': 'Comic', 'title': 'Comic 01', 'file': 'comic.mobi',
                      'sha256': 'hash', 'source_paths': ['documents/old.mobi']}]
            groups, registry, index = account.assignments(Client(), job, books)
            self.assertEqual(groups, {'latest': ['native']})
            self.assertEqual(registry[0]['collection_ids'], ['latest'])

    def test_delayed_membership_counts_do_not_clear_or_fail_valid_writes(self):
        class DelayedAccount:
            reads = 0
            added = []

            def collection_content(self, identifier):
                self.reads += 1
                return {'member_count': 16 if self.reads <= 10 else 18, 'items': []}

            def add_local_books(self, identifier, documents):
                self.added.append(list(documents))

        with TemporaryDirectory() as directory:
            root = Path(directory)
            job = root / 'job'
            job.mkdir()
            chapters = [{'number': i, 'label': name} for i, name in enumerate(['one','two'], 1)]
            profile = {'operation': 'add', 'series': 'Comic', 'chapters': chapters}
            profile['source_hash'] = sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
            built, installed = [], []
            for i, chapter in enumerate(chapters, 1):
                name = chapter['label']
                source = f'local/{i:05d}/{name}'
                built.append({'number': i, 'id': name, 'verified': True, 'series': 'Comic', 'title': name,
                              'file': name + '.mobi', 'bytes': 8, 'sha256': name,
                              'source_books': [{'path': source, 'area': 'local'}], 'source_paths': [source]})
                installed.append({'id': name, 'sha256': name, 'bytes': 8, 'cover_verified': True,
                                  'kindle_path': 'documents/KindleTool/Comic/' + name + '.mobi'})
            for filename, contents in {
                    'workflow': profile, 'build-results': built, 'build-complete': {'books': 2, 'source_files': 2},
                    'device-results': installed, 'device-audit': {'state': 'verified', 'device_id': 'test'},
                    'device-after': {'device_id': 'test', 'books': [
                        {'path': row['kindle_path'], 'bytes': 8} for row in installed]},
                    'install-complete': {'source_files': 0, 'books': 2, 'device_id': 'test'}}.items():
                (job / (filename + '.json')).write_text(json.dumps(contents))
            (job / 'collections-before.json').write_text(json.dumps([{'collectionId': 'c', 'size': 16}]))
            client = DelayedAccount()
            client.collections = lambda: [{'collectionId': 'c', 'name': 'Comic'}]
            with patch.object(account, 'ROOT', root), \
                    patch.object(account, 'session', return_value=nullcontext((client, 'login'))) as connect, \
                    patch.object(account, 'sleep'), patch('builtins.print'):
                account.apply_tags(job, False)
                account.apply_tags(job, False)
                self.assertEqual(client.reads, 12)
                (job / 'device-results.json').write_text(json.dumps(installed[:1]))
                with self.assertRaisesRegex(ValueError, 'installed volumes'):
                    account.apply_tags(job, False)
                self.assertEqual(connect.call_count, 2)
            self.assertEqual(client.added, [['one', 'two']])
            receipt = json.loads((job / 'tags-complete.json').read_text(encoding='utf-8'))
            self.assertEqual(receipt['books'], 2)
            self.assertFalse(receipt['device_verified'])
