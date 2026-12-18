"""Cloud retirement must preserve unrelated titles and reject incomplete replacements."""

from contextlib import nullcontext
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import kindletool.library.bundle_account as account


class CleanupAccount:
    def __init__(self, titles):
        self.titles = {row['asin']: row for row in titles}
        self.deleted = []

    def snapshot(self):
        return {'failures': {}, 'items': list(self.titles.values())}

    def collections(self):
        return []

    def remove_personal_document_labels(self, identifier, labels):
        if labels:
            raise AssertionError('This fixture has no existing collections.')

    def delete_personal_documents(self, identifiers):
        self.deleted.append(list(identifiers))
        for identifier in identifiers:
            del self.titles[identifier]


class BundleCleanupTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.job = Path(self.temp.name)
        self.targets = [{'asin': f'PDOC{i:04d}', 'title': f'Volume {i}',
                         'kind': 'KindlePDoc', 'collections': []} for i in range(35)]
        self.paths = [f'documents/Downloads/volume-{i}.azw3' for i in range(35)]
        self.write('install-complete.json', {'source_files': 35, 'books': 7})
        self.write('tags-complete.json', {'books': 7})
        self.write('build-results.json', [{'id': f'new-{i}', 'verified': True} for i in range(7)])
        self.write('authorization.json', {'permanent_cloud_deletion': True, 'approved_count': 35,
            'scope_hash': sha256('\n'.join(sorted(r['asin'] for r in self.targets)).encode()).hexdigest()})
        self.write('cloud-review.json', [{'series': 'Fixture', 'files': [
            {'amazon_id': row['asin'], 'path': path, 'cloud': row}
            for path, row in zip(self.paths, self.targets)]}])
        self.write('device-results.json', [{'removed_sources': self.paths}])
        self.write('local-tag-plan.json', {'groups': {}})

    def write(self, name, value):
        (self.job / name).write_text(json.dumps(value), encoding='utf-8')

    def test_missing_authorization_never_opens_the_account(self):
        (self.job / 'authorization.json').unlink()
        with patch.object(account, 'session') as connect:
            with self.assertRaisesRegex(ValueError, 'authorization'):
                account.clean_cloud(self.job, False, True)
        connect.assert_not_called()

    def test_changed_authorized_scope_never_opens_the_account(self):
        self.write('authorization.json', {'permanent_cloud_deletion':True,
                   'approved_count':35, 'scope_hash':'another-scope'})
        with patch.object(account, 'session') as connect:
            with self.assertRaisesRegex(ValueError, 'authorization'):
                account.clean_cloud(self.job, False, True)
        connect.assert_not_called()

    def test_resuming_a_partial_deletion_preserves_unrelated_titles(self):
        retained = [{'asin': 'PURCHASED', 'kind': 'KindleEBook', 'title': 'Purchased book'},
                    {'asin': 'OTHERPDOC', 'kind': 'KindlePDoc', 'title': 'Other document'}]
        client = CleanupAccount(self.targets[3:] + retained)
        with patch.object(account, 'session', return_value=nullcontext((client, 'login'))), patch('builtins.print'):
            account.clean_cloud(self.job, False, True)
        self.assertEqual(set(client.titles), {'PURCHASED', 'OTHERPDOC'})
        self.assertEqual({item for batch in client.deleted for item in batch},
                         {row['asin'] for row in self.targets[3:]})
        self.assertTrue(all(0 < len(batch) <= 20 for batch in client.deleted))
        receipt = json.loads((self.job / 'cloud-removal.json').read_text(encoding='utf-8'))
        self.assertEqual(receipt['state'], 'verified_empty')
        self.assertEqual(receipt['account_remaining'], 2)

    def test_duplicate_replacement_coverage_never_opens_the_account(self):
        self.write('device-results.json', [{'removed_sources': self.paths + [self.paths[0]]}])
        with patch.object(account, 'session') as session:
            with self.assertRaisesRegex(ValueError, 'replacement coverage'):
                account.clean_cloud(self.job, False, True)
            session.assert_not_called()

    def test_delayed_deletion_and_shifted_pages_are_rechecked(self):
        retained = [{'asin': 'ONE', 'kind': 'Ebook', 'title': 'One'},
                    {'asin': 'TWO', 'kind': 'Ebook', 'title': 'Two'}]
        stale_rows = self.targets[-3:] + retained[:1]

        class DelayedCleanupAccount(CleanupAccount):
            after_reads = 0

            def snapshot(self):
                if self.deleted:
                    self.after_reads += 1
                    if self.after_reads <= 2:
                        return {'failures': {}, 'items': stale_rows}
                return super().snapshot()

        client = DelayedCleanupAccount(self.targets + retained)
        with patch.object(account, 'session', return_value=nullcontext((client, 'login'))), \
                patch.object(account, 'sleep'), patch('builtins.print'):
            account.clean_cloud(self.job, False, True)
        self.assertEqual(client.after_reads, 3)
        self.assertEqual(set(client.titles), {'ONE', 'TWO'})
        receipt = json.loads((self.job / 'cloud-removal.json').read_text(encoding='utf-8'))
        self.assertEqual(receipt['state'], 'verified_empty')

    def test_changed_cloud_title_prevents_every_deletion(self):
        client = CleanupAccount([{**self.targets[0], 'title': 'Different title'}, *self.targets[1:]])
        with patch.object(account, 'session', return_value=nullcontext((client, 'login'))):
            with self.assertRaisesRegex(ValueError, 'title changed'):
                account.clean_cloud(self.job, False, True)
        self.assertEqual(client.deleted, [])
