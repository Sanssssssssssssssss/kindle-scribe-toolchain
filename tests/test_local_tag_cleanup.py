"""Reading archives must be intact and purchased/shared members must survive cleanup."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import kindletool.library.local_tags as tags
from kindletool.comics.workflow import link_reading_request
from kindletool.library.reading import ReadingQueue, add_commands, run_reading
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

    def test_local_request_does_not_remove_protection_for_an_active_copy(self):
        parser = ArgumentParser()
        add_commands(parser.add_subparsers())
        for mode in ('restore', 'pipeline'):
            with self.subTest(mode=mode), TemporaryDirectory() as directory:
                root = Path(directory)
                registry = self.registry(root)
                path = 'documents/Done.mobi'
                archive = root / 'recovery' / 'verified'
                archive.mkdir(parents=True)
                (archive / '0.dat').write_bytes(b'book')
                (archive / 'backup.json').write_text(json.dumps({'device': 'reader', 'files': [
                    {'path': path, 'sha256': sha256(b'book').hexdigest()}]}))
                reading = root / 'reading'
                reading.mkdir()
                original = {'title': 'Done', 'id': 'W', 'status': 'sent', 'device_id': 'reader',
                            'device_paths': [path]}
                state = {'want': [original] if mode == 'restore' else [],
                         'finished': [{'device_id': 'reader', 'books': [
                             {'path': path, 'status': 'removed', 'backup_id': 'verified'}]}]}
                (reading / 'state.json').write_text(json.dumps(state))
                args = parser.parse_args(['reading', 'want', 'Done', '--local-only', '--author', 'New'])
                device = Mock()
                with patch('builtins.print'):
                    run_reading(args, root, device, Mock(), Mock())
                device.assert_not_called()
                if mode == 'pipeline':
                    job = root / 'job'
                    job.mkdir()
                    (job / 'workflow.json').write_text(json.dumps({'series': 'Done'}))
                    with patch('kindletool.comics.workflow.ROOT', root):
                        link_reading_request(job, [{'kindle_path': path}], 'reader')
                self.assertEqual(tags.archived_books(root, registry), {})
                queue = ReadingQueue(root, reading, device, Mock(), Mock())
                self.assertEqual(queue.state['want'][0]['delivery'], 'local_only')
                self.assertNotEqual(queue.state['want'][0]['status'], 'sent')
                queue.inventory = {'books': [{'path': path}]}
                device.return_value = {'removed': True, 'backup': str(archive)}
                queue.finish_book({'path': path, 'status': 'queued', 'backup_id': 'verified',
                                   'can_archive_remove': True}, 'reader')
                queue.save()
                retired = tags.archived_books(root, registry)
                self.assertEqual(set(retired), {'done'})
                self.assertTrue(archive.samefile(retired['done']))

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
