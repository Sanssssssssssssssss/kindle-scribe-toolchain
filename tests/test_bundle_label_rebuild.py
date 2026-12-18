"""A label replacement must retain the original until new memberships are verified."""

from contextlib import nullcontext
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import kindletool.library.bundle_labels as labels


class LabelAccount:
    def __init__(self, owned=False, missing=False):
        self.owned = owned
        self.missing = missing
        self.deleted = False
        self.members = set()
        self.new_name = 'Temporary'

    def collections(self):
        result = [] if self.deleted else [{'collectionId': 'old', 'name': 'Comic', 'locale': 'en_GB'}]
        return result + [{'collectionId': 'new', 'name': self.new_name}]

    def collection_content(self, identifier):
        if identifier == 'old':
            return {'member_count': 3, 'items': [{'asin': 'UNRELATED'}] if self.owned else []}
        return {'member_count': 0 if self.missing else len(self.members), 'items': []}

    def add_local_books(self, identifier, documents):
        self.members.update(documents)

    def call(self, activity, parameters, *, collection=False):
        if activity == 'DeleteCollections':
            if self.missing or self.members != {'native-one', 'native-two'}:
                raise AssertionError('Original label deleted before new membership verification.')
            self.deleted = True
            return {'deleteCollectionsItem': {'DeleteCollectionsStatus': 'DELETE_SUCCEEDED'}}
        if activity == 'EditCollection':
            self.new_name = parameters['newCollectionName']
            return {'editCollectionItem': {'RenameCollectionStatus': 'RENAME_SUCCEEDED'}}
        raise AssertionError(activity)


class LabelRebuildTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.job = self.root / 'job'
        self.job.mkdir()
        self.documents = ['native-one', 'native-two']
        self.write('cloud-removal.json', {'state': 'verified_empty'})
        self.write('device-audit.json', {'state': 'verified'})
        self.write('tags-after-cleanup.json', [{'collection_id': 'old', 'verified': False,
                                               'expected_member_count': 2}])
        self.write('local-tag-plan.json', {'groups': {'old': self.documents}, 'books': [
            {'id': identifier, 'collection_ids': ['old']} for identifier in self.documents]})
        self.write('tag-results.json', [{'collection_id': 'old', 'document_ids': self.documents}])

    def write(self, name, value):
        (self.job / name).write_text(json.dumps(value), encoding='utf-8')

    def run_repair(self, client):
        with patch.object(labels, 'ROOT', self.root), \
                patch.object(labels, 'session', return_value=nullcontext((client, 'login'))), \
                patch.object(labels, 'create_account_collection', return_value='new') as create, \
                patch.object(labels, 'sleep'), patch('builtins.print'):
            labels.repair(self.job)
        return create

    def test_new_memberships_are_verified_before_old_label_is_deleted(self):
        client = LabelAccount()
        self.run_repair(client)
        self.assertTrue(client.deleted)
        self.assertEqual(client.new_name, 'Comic')
        plan = json.loads((self.job / 'local-tag-plan.json').read_text(encoding='utf-8'))
        self.assertEqual(plan['groups'], {'new': self.documents})
        self.assertTrue(all(row['collection_ids'] == ['new'] for row in plan['books']))
        journal = json.loads((self.job / 'label-rebuild.json').read_text(encoding='utf-8'))
        self.assertEqual(journal['old']['state'], 'done')

    def test_owned_documents_preserve_the_original_label(self):
        client = LabelAccount(owned=True)
        with self.assertRaisesRegex(ValueError, 'owned documents'):
            self.run_repair(client)
        self.assertFalse(client.deleted)

    def test_failed_new_memberships_preserve_the_original_label(self):
        client = LabelAccount(missing=True)
        with self.assertRaisesRegex(ValueError, 'did not settle'):
            self.run_repair(client)
        self.assertFalse(client.deleted)

    def test_missing_first_write_is_retried_before_replacing_the_label(self):
        class DelayedLabelAccount(LabelAccount):
            writes = 0

            def add_local_books(self, identifier, documents):
                self.writes += 1
                if self.writes > 1:
                    super().add_local_books(identifier, documents)

        client = DelayedLabelAccount()
        self.run_repair(client)
        self.assertEqual(client.writes, 2)
        self.assertTrue(client.deleted)

    def test_shared_collection_is_kept_for_review(self):
        self.write('tags-after-cleanup.json', [{'collection_id': 'old', 'verified': False,
                                               'expected_member_count': 3}])
        client = LabelAccount()
        with self.assertRaisesRegex(ValueError, 'shared collection'):
            self.run_repair(client)
        self.assertFalse(client.deleted)

    def test_publication_only_selects_new_series_and_preserves_shared_and_control_tags(self):
        self.write('build-results.json', [{'id': identifier} for identifier in self.documents])
        self.write('local-tag-plan.json', {'groups': {'old': self.documents, 'shared': self.documents,
                                                     'control': ['already-working']}, 'books': []})
        self.write('tags-after-cleanup.json', [
            {'collection_id': 'old', 'verified': True, 'expected_member_count': 2},
            {'collection_id': 'shared', 'verified': True, 'expected_member_count': 3},
            {'collection_id': 'control', 'verified': True, 'expected_member_count': 1}])
        groups = labels.publication_plan(self.job)
        self.assertEqual([row['collection_id'] for row in groups], ['old'])
