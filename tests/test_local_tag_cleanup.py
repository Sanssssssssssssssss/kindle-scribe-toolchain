"""Reading archives must be intact and purchased/shared members must survive cleanup."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import kindletool.library.local_tags as tags
from kindletool.library.registry import merge, load


class Account:
    def __init__(self, unknown=False):
        self.unknown = unknown
        self.deleted = False
        self.members = set()
        self.name = 'Temporary'

    def snapshot(self):
        return {'failures': {}, 'items': [{'asin':'PAID', 'kind':'Ebook', 'title':'Purchased'}]}

    def collections(self):
        rows = [] if self.deleted else [{'collectionId':'old', 'name':'Shared'}]
        return rows + [{'collectionId':'new', 'name':self.name}]

    def collection_content(self, cid):
        if cid == 'old':
            return {'member_count':4 if self.unknown else 3, 'items':[{'asin':'PAID'}]}
        return {'member_count':len(self.members), 'items':[{'asin':'PAID'}] if 'PAID' in self.members else []}

    def add_books(self, cid, books):
        self.members.update(row['asin'] for row in books)

    def add_local_books(self, cid, documents):
        self.members.update(documents)

    def call(self, activity, parameters, collection=False):
        if activity == 'DeleteCollections':
            if self.members != {'PAID', 'keep'}:
                raise AssertionError('A shared label was removed before all remaining members were verified.')
            self.deleted = True
            return {'deleteCollectionsItem':{'DeleteCollectionsStatus':'DELETE_SUCCEEDED'}}
        if activity == 'EditCollection':
            self.name = parameters['newCollectionName']
            return {'editCollectionItem':{'RenameCollectionStatus':'RENAME_SUCCEEDED'}}
        raise AssertionError(activity)


class CleanupTest(unittest.TestCase):
    def registry(self, root):
        return merge(root / 'catalog/本地合订本标签.json', [
            {'id':'done','file':'Done.mobi','sha256':sha256(b'book').hexdigest(),'collection_ids':['old']},
            {'id':'keep','file':'Keep.mobi','sha256':'keep','collection_ids':['old']},
            {'id':'other','file':'Other.mobi','sha256':'other','collection_ids':['unrelated']}])

    def test_shared_purchased_book_and_remaining_native_book_survive(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            self.registry(root)
            (root/'reading').mkdir()
            client=Account()
            with patch.object(tags, 'create_account_collection', return_value='new'), patch.object(tags, 'sleep'):
                result=tags.cleanup(client, root, {'done':'verified-backup'})
            self.assertTrue(client.deleted)
            self.assertEqual(client.members, {'PAID','keep'})
            self.assertEqual(result['cloud_book_records_deleted'], 0)
            rows={r['id']:r for r in load(root/'catalog/本地合订本标签.json')['books']}
            self.assertEqual(rows['done']['collection_ids'], [])
            self.assertFalse(rows['done']['active'])
            self.assertEqual(rows['keep']['collection_ids'], ['new'])
            self.assertEqual(rows['other']['collection_ids'], ['unrelated'])

    def test_unknown_members_preserve_the_original_label(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            self.registry(root)
            client=Account(unknown=True)
            result=tags.cleanup(client, root, {'done':'verified-backup'})
            self.assertFalse(client.deleted)
            self.assertEqual(result['pending'][0]['reason'], 'unregistered_members_preserved')

    def test_corrupted_sidecar_prevents_account_cleanup(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            registry=self.registry(root)
            backup=root/'recovery/archive'
            backup.mkdir(parents=True)
            (backup/'book.mobi').write_bytes(b'book')
            (backup/'1.dat').write_bytes(b'corrupted')
            (backup/'backup.json').write_text(json.dumps({'device':'device','files':[
                {'path':'documents/Done.mobi','file':'book.mobi','sha256':sha256(b'book').hexdigest()},
                {'path':'documents/Done.sdr/data','file':'1.dat','sha256':sha256(b'original').hexdigest()}]}))
            (root/'reading').mkdir()
            (root/'reading/state.json').write_text(json.dumps({'finished':[{'device_id':'device','books':[
                {'path':'documents/Done.mobi','status':'removed','backup_id':'archive'}]}]}))
            with self.assertRaisesRegex(ValueError, 'checksum'):
                tags.archived_books(root, registry)

    def test_a_restored_copy_is_not_retired_using_its_older_archive(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            registry = self.registry(root)
            (root / 'reading').mkdir()
            path = 'documents/Done.mobi'
            queue = {'want': [{'status': 'sent', 'device_id': 'device', 'device_paths': [path]}],
                     'finished': [{'device_id': 'device', 'books': [
                         {'path': path, 'status': 'removed', 'backup_id': 'prior-archive'}]}]}
            (root / 'reading/state.json').write_text(json.dumps(queue))
            self.assertEqual(tags.archived_books(root, registry), {})

    def test_resume_after_rename_does_not_delete_or_duplicate_remaining_members(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            self.registry(root)
            (root/'reading').mkdir()
            client=Account()
            with patch.object(tags,'create_account_collection',return_value='new'), patch.object(tags,'sleep'), \
                 patch.object(tags,'merge',side_effect=OSError('simulated local write interruption')):
                with self.assertRaises(OSError):
                    tags.cleanup(client,root,{'done':'verified-backup'})
            self.assertTrue(client.deleted)
            result=tags.cleanup(client,root,{'done':'verified-backup'})
            self.assertEqual(client.members,{'PAID','keep'})
            self.assertEqual(result['retired_documents'],1)

    def test_empty_series_label_is_removed_without_creating_a_replacement(self):
        class EmptyAccount(Account):
            def snapshot(self): return {'failures':{},'items':[]}
            def collection_content(self,cid): return {'member_count':2,'items':[]}
            def call(self,activity,parameters,collection=False):
                if activity!='DeleteCollections': raise AssertionError(activity)
                self.deleted=True
                return {'deleteCollectionsItem':{'DeleteCollectionsStatus':'DELETE_SUCCEEDED'}}
        with TemporaryDirectory() as directory:
            root=Path(directory)
            self.registry(root)
            (root/'reading').mkdir()
            client=EmptyAccount()
            with patch.object(tags,'create_account_collection') as create:
                result=tags.cleanup(client,root,{'done':'backup-1','keep':'backup-2'})
            create.assert_not_called()
            self.assertTrue(client.deleted)
            self.assertEqual(result['retired_documents'],2)


if __name__ == '__main__':
    unittest.main()
