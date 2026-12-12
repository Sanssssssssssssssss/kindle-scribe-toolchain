"""Account collection reads can lag behind successful writes for several requests."""

from contextlib import nullcontext
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import kindle_bundle_account as account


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
            (job / 'workflow.json').write_text(json.dumps({'operation': 'add'}))
            (job / 'build-results.json').write_text(json.dumps([{'id': 'one','verified':True}, {'id': 'two','verified':True}]))
            (job / 'install-complete.json').write_text(json.dumps({'source_files': 0, 'books': 2}))
            (job / 'collections-before.json').write_text(json.dumps([{'collectionId': 'c', 'size': 16}]))
            client = DelayedAccount()
            books = [{'id': 'native-one'}, {'id': 'native-two'}]
            values = ({'c': ['native-one', 'native-two']}, books, {'c': {'name': 'Comic'}})
            with patch.object(account, 'ROOT', root), patch.object(account, 'local_books', return_value=books), \
                    patch.object(account, 'assignments', return_value=values), \
                    patch.object(account, 'session', return_value=nullcontext((client, 'login'))), \
                    patch.object(account, 'sleep'), patch('builtins.print'):
                account.apply_tags(job, False)
            self.assertEqual(client.added, [['native-one', 'native-two']])
            receipt = json.loads((job / 'tags-complete.json').read_text(encoding='utf-8'))
            self.assertEqual(receipt['books'], 2)
            self.assertFalse(receipt['device_verified'])
