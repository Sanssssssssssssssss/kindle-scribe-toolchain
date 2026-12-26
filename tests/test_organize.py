"""Exercise book safety boundaries independently of the native Calibre acceptance run."""
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from kindletool.comics.epub import build
from kindletool.library import index, organize
from kindletool.tasks.errors import Problem


class OrganizeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix=''))).resolve()
        self.enterContext(patch.object(organize.storage, 'check', return_value=None))
        self.pages = self.root / 'pages'
        self.pages.mkdir()
        Image.new('L', (40, 80)).save(self.pages / '1.png')
        self.args = Namespace(input=self.pages, title='星港', author='林舟', series='', number=None, direction=None)

    def test_missing_spine_file_or_image_is_rejected_before_metadata_edit(self):
        book = self.root / 'original.epub'
        build(self.pages, book, title='旧书名', author='林舟', series='', number=None)
        with ZipFile(book) as original:
            for missing in ('OEBPS/p1.xhtml', 'OEBPS/i1.png'):
                with self.subTest(missing=missing):
                    self.assertIn(missing, original.namelist())
                    self.args.input = self.root / 'broken.epub'
                    with ZipFile(self.args.input, 'w') as bad:
                        for info in original.infolist():
                            if info.filename != missing:
                                bad.writestr(info.filename, original.read(info))
                    before = self.args.input.read_bytes()
                    with patch.object(organize, 'run_calibre', side_effect=AssertionError('unexpected edit')):
                        with self.assertRaises(Problem) as error:
                            organize.pack(self.root, self.args)
                    self.assertEqual(error.exception.code, 'INVALID_INPUT')
                    self.assertEqual(self.args.input.read_bytes(), before)
                    self.assertFalse((self.root / 'ready').exists())

    def test_broken_markup_and_unlisted_images_cannot_pass_as_readable(self):
        original = self.root / 'source.epub'
        build(self.pages, original, title='书名', author='作者', series='', number=None)
        with ZipFile(original) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        for page in (b'<html><body>', b'<html><body><img src="missing.png"/></body></html>',
                     b'<svg xmlns="http://www.w3.org/2000/svg"><image href="ghost.jpg"/></svg>'):
            with self.subTest(page=page):
                self.args.input = self.root / 'broken.epub'
                with ZipFile(self.args.input, 'w') as bad:
                    for name, contents in files.items():
                        bad.writestr(name, page if name == 'OEBPS/p1.xhtml' else contents)
                with patch.object(organize, 'run_calibre', side_effect=AssertionError('unexpected edit')):
                    with self.assertRaises(Problem) as error:
                        organize.pack(self.root, self.args)
                self.assertEqual(error.exception.context.get('reason'), 'epub_structure')
                self.assertFalse((self.root / 'ready').exists())

    def test_junction_does_not_redirect_temporary_books(self):
        from _winapi import CreateJunction
        alias = self.root / 'catalog'
        CreateJunction(str(self.pages), str(alias))
        self.addCleanup(alias.rmdir)
        with self.assertRaises(Problem) as error:
            organize.pack(self.root, self.args)
        self.assertEqual(error.exception.code, 'UNSAFE_DESTINATION')
        self.assertEqual([p.name for p in self.pages.iterdir()], ['1.png'])

    def test_failed_readback_never_publishes_or_replaces_ready(self):
        with patch.object(organize, 'run_calibre', return_value=''):
            with self.assertRaises(Problem) as error:
                organize.pack(self.root, self.args)
        self.assertEqual(error.exception.code, 'VERIFY_FAILED')
        self.assertFalse((self.root / 'ready').exists())
        self.assertFalse(list((self.root / 'catalog/staging').iterdir()))

    def test_author_entry_is_bound_to_the_approved_file_revision(self):
        import json
        book = self.root / 'ready' / '星港.pdf'
        book.parent.mkdir()
        book.write_bytes(b'original')
        path = self.root / 'catalog/calibre/authors.json'
        path.parent.mkdir(parents=True)
        entry = dict(size=book.stat().st_size, mtime_ns=book.stat().st_mtime_ns, authors=['林舟'])
        path.write_text(json.dumps(dict(schema_version=1, files={book.name: entry})))
        self.assertEqual(index.organize(self.root)['counts']['saved_authors'], 1)
        book.write_bytes(b'different version')
        self.assertEqual(index.organize(self.root)['counts']['saved_authors'], 0)
        path.write_text('{')
        with self.assertRaises(Problem) as error:
            index.organize(self.root, apply=True)
        self.assertEqual(error.exception.code, 'AUTHOR_RECORD_INVALID')
        self.assertFalse(list(self.root.rglob('metadata.db')))

    def test_modified_old_catalogue_is_never_used_for_an_addition(self):
        import json
        from hashlib import sha256
        ready = self.root / 'ready'
        ready.mkdir()
        (ready / 'Old #1.txt').write_text('one')
        audit, fp = index._inventory(self.root, None)
        folder = self.root / 'catalog/calibre' / fp[:16]
        (folder / 'db').mkdir(parents=True)
        db = folder / 'db/metadata.db'
        db.write_bytes(b'user edited database')
        (folder / 'index.html').write_bytes(b'original HTML')
        info = dict(fingerprint=fp, keys=[audit['files'][0]['key']], counts={'files': 1},
                    database=sha256(b'original db').hexdigest(), html=sha256(b'original HTML').hexdigest())
        (folder / 'manifest.json').write_text(json.dumps(info))
        (ready / 'New.txt').write_text('two')
        rows = index._inventory(self.root, None)[0]['files']
        pending, seed = index._seed(folder.parent, rows, self.root)
        self.assertEqual(len(pending), 2)
        self.assertFalse(seed)
        self.assertEqual(db.read_bytes(), b'user edited database')
        self.assertFalse((self.root / 'seed.db').exists())

    def test_file_change_during_index_blocks_publication(self):
        ready = self.root / 'ready'
        ready.mkdir()
        book = ready / '星港 01.mobi'
        book.write_bytes(b'old')
        with patch.object(index, 'run_calibre', side_effect=AssertionError('Called on preview')):
            self.assertEqual(index.organize(self.root)['state'], 'planned')
        self.assertFalse((self.root / 'catalog').exists())

        def build_catalog(profile, tool, *args, **kwargs):
            import json
            if tool == 'calibre-debug':
                db = args[-1]
                db.mkdir()
                (db / 'metadata.db').write_bytes(b'fixture')
                rows = json.loads(args[-2].read_text(encoding='utf-8'))
                self.record = dict(identifiers={'scribe': rows[0]['key']}, series=rows[0]['title'],
                                   title=book.stem, tags=['MOBI'], authors='林舟', formats=[],
                                   comments=f'<a href="{book.as_uri()}">原书</a>')
                return ''
            book.write_bytes(b'new bytes')
            return json.dumps([self.record])

        with patch.object(index, 'run_calibre', side_effect=build_catalog):
            with self.assertRaises(Problem) as error:
                index.organize(self.root, apply=True)
        self.assertEqual(error.exception.code, 'LIBRARY_CHANGED')
        self.assertFalse(list(self.root.rglob('metadata.db')))
        self.assertFalse(list(self.root.rglob('index.html')))
