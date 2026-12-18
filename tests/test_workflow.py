"""Source integrity, archive paths, ordering, and persistent registry invariants."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from kindletool.library.registry import merge
from kindletool.comics.workflow import (check_inputs, convert_chapter, digest, extract_archive, install_job,
                             main, plan, read_profile, source_chapters, verify_inventory)
from kindletool.comics.bundles import plan_series


class WorkflowTest(unittest.TestCase):
    def test_orphaned_output_is_not_used_after_a_crash(self):
        with TemporaryDirectory() as tmp:
            job = Path(tmp)
            orphan = job / 'chapters/00001/output/chapter.epub'
            orphan.parent.mkdir(parents=True)
            orphan.write_bytes(b'partial old file')
            source = job / 'original.cbz'
            source.write_bytes(b'fixture')
            chapter = {'number': 1, 'label': 'one', 'files': [{'file': str(source), 'sha256': digest(source)}]}
            profile = {'profile': 'KS', 'crop': 0, 'authors': ['Tester'], 'upscale': False}

            def render(options, log):
                folder = Path(options[options.index('--output') + 1])
                (folder / 'chapter.epub').write_bytes(b'fresh conversion')

            with patch('kindletool.comics.workflow.kcc_command', return_value=['kcc']):
                output = convert_chapter(job, profile, chapter, render)
                self.assertEqual(output.read_bytes(), b'fresh conversion')
                self.assertEqual(next(output.parent.glob('unverified-*')).read_bytes(), b'partial old file')
                output.write_bytes(b'changed')
                with self.assertRaisesRegex(ValueError, 'cached chapter'):
                    convert_chapter(job, profile, chapter, render)
            self.assertEqual(source.read_bytes(), b'fixture')

    def test_changed_manifest_or_added_page_is_rejected_before_conversion(self):
        with TemporaryDirectory() as tmp:
            job = Path(tmp) / 'job'
            pages = Path(tmp) / 'pages'
            pages.mkdir()
            (pages / '1.jpg').write_bytes(b'one')
            main(['plan', '--input', str(pages), '--title', 'Fixture', '--author', 'Author', '--job', str(job)])
            profile = read_profile(job)
            (pages / '2.jpg').write_bytes(b'two')
            with self.assertRaisesRegex(ValueError, 'page order changed'):
                check_inputs(profile)
            profile['direction'] = 'rtl'
            (job / 'workflow.json').write_text(json.dumps(profile))
            with self.assertRaisesRegex(ValueError, 'conversion options'):
                read_profile(job)

    def test_insufficient_capacity_and_missing_volumes_stop_before_usb_write(self):
        book = {'id': 'one', 'series': 'Comic', 'title': 'First', 'file': 'First.mobi',
                'bytes': 100, 'sha256': 'first'}
        inventory = {'device_id': 'test', 'free_bytes': 100_000_001, 'books': []}
        receipt = {'id': 'one', 'kindle_path': 'documents/KindleTool/Comic/First.mobi', 'bytes': 100,
                   'cover_verified': True, 'sha256': 'first'}
        with TemporaryDirectory() as tmp, patch('kindletool.comics.workflow.delivery_books', return_value=[book]), \
                patch('kindle.reading_device', return_value=inventory), patch('subprocess.run') as send:
            with self.assertRaisesRegex(ValueError, 'Insufficient'):
                install_job(Path(tmp))
            send.assert_not_called()
        with self.assertRaisesRegex(ValueError, 'inventory'):
            verify_inventory([book], [receipt], inventory, 'test')
        inventory['books'] = [{'path': receipt['kindle_path'], 'bytes': 100}]
        with self.assertRaisesRegex(ValueError, 'device'):
            verify_inventory([book], [receipt], inventory, 'other')
        with self.assertRaisesRegex(ValueError, 'inventory'):
            verify_inventory([book], [{**receipt, 'sha256': 'wrong'}], inventory, 'test')

    def test_book_identity_survives_converter_zip_metadata_changes(self):
        source={'label':'卷01','pages':2,'resource_bytes':100,'metadata':{},
                'source':{'sha256':'first-epub-bytes','identity_sha256':'same-original-pages'},
                'authors':['Author'],'language':'zh'}
        first=plan_series('Fixture',[source])[0]['id']
        source['source']['sha256']='rebuilt-epub-bytes'
        self.assertEqual(plan_series('Fixture',[source])[0]['id'],first)
        source['source']['identity_sha256']='new-original-pages'
        self.assertNotEqual(plan_series('Fixture',[source])[0]['id'],first)
    def test_large_series_preserves_every_source_and_page_budget(self):
        sources=[{'label':f'卷{i:05d}', 'pages':100, 'resource_bytes':100_000,
                  'metadata':{'primary-writing-mode':'horizontal-lr'}, 'source':{'sha256':str(i)},
                  'authors':['Author'], 'language':'zh'} for i in range(5000, 0, -1)]
        planned=plan_series('Large fixture',sources)
        identifiers=[s['source']['sha256'] for book in planned for s in book['sources']]
        self.assertEqual(identifiers,[str(i) for i in range(1,5001)])
        self.assertTrue(all(book['pages']<=900 for book in planned))
        self.assertEqual(sum(book['pages'] for book in planned),500_000)
        self.assertEqual(len({book['id'] for book in planned}),len(planned))
    def test_unsafe_archive_is_rejected_before_any_file_is_written(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with ZipFile(root / 'unsafe.epub', 'w') as archive:
                archive.writestr('valid/page.jpg', b'data')
                archive.writestr('../escape.jpg', b'data')
            with self.assertRaises(ValueError):
                extract_archive(root / 'unsafe.epub', root / 'out')
            self.assertFalse((root / 'out').exists())
            self.assertFalse((root / 'escape.jpg').exists())

    def test_chapters_and_pages_use_numeric_order(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('chapter10', 'chapter2', 'chapter1'):
                (root / name).mkdir()
                for page in ('10.jpg', '2.jpg', '1.jpg'):
                    (root / name / page).write_bytes(b'fixture')
            chapters = source_chapters(root)
            self.assertEqual([name for name, files in chapters], ['chapter1', 'chapter2', 'chapter10'])
            self.assertEqual([p.name for p in chapters[0][1]], ['1.jpg', '2.jpg', '10.jpg'])

    def test_changed_input_prevents_reusing_an_existing_plan(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input'
            source.mkdir()
            page = source / 'page.png'
            page.write_bytes(b'original')
            args = argparse.Namespace(job=root / 'job', input=source, title='Fixture', author=['Author'],
                profile='KS', direction='ltr', crop=0, upscale=False, max_pages=900, max_mib=350)
            plan(args)
            original = json.loads((args.job / 'workflow.json').read_text(encoding='utf-8'))
            page.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                check_inputs(original)
            with self.assertRaises(ValueError):
                plan(args)
            self.assertEqual(json.loads((args.job / 'workflow.json').read_text(encoding='utf-8')), original)

    def test_new_job_keeps_prior_book_registrations(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'registry.json'
            merge(path, [{'id': 'prior', 'collection_ids': ['first']}])
            merge(path, [{'id': 'new', 'collection_ids': ['second']}])
            merged = merge(path, [{'id': 'prior', 'collection_ids': ['replacement']}])
            self.assertEqual({r['id']: r['collection_ids'] for r in merged['books']},
                             {'prior': ['replacement'], 'new': ['second']})


if __name__ == '__main__':
    unittest.main()
