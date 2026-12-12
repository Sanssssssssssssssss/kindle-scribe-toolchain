"""Source integrity, archive paths, ordering, and persistent registry invariants."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from kindle_registry import merge
from kindle_workflow import check_inputs, extract_archive, plan, source_chapters
from kindle_bundles import plan_series


class WorkflowTest(unittest.TestCase):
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
