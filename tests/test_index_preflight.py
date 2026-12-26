"""Preview and apply must agree before any Calibre process or catalogue write."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kindletool.library import index, organize
from kindletool.tasks.errors import Problem


class IndexPreflightTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix=''))).resolve()
        self.enterContext(patch.object(organize.storage, 'check', return_value=None))
        self.enterContext(patch.object(index, 'run_calibre', side_effect=AssertionError('unexpected build')))
        ready = self.root / 'ready'
        ready.mkdir()
        (ready / '星港.txt').write_text('book', encoding='utf-8')
        _, self.fingerprint = index._inventory(self.root, None)
        self.target = self.root / 'catalog/calibre' / self.fingerprint[:16]

    @unittest.skipUnless(os.name == 'nt', 'Windows Calibre path limit')
    def test_path_limit_includes_database_directory_and_precedes_writes(self):
        db = str(self.target / 'db')
        with patch.object(index, 'WINDOWS_DB_LIMIT', len(db)):
            self.assertEqual(index.organize(self.root)['state'], 'planned')
        with patch.object(index, 'WINDOWS_DB_LIMIT', len(db) - 1):
            for apply in (False, True):
                with self.subTest(apply=apply), self.assertRaises(Problem) as error:
                    index.organize(self.root, apply=apply)
                self.assertEqual(error.exception.code, 'CALIBRE_PATH_LIMIT')
                context = error.exception.context
                self.assertEqual(context['path'], db)
                self.assertEqual((context['length'], context['limit']), (len(db), len(db) - 1))
                self.assertEqual(context['root_limit'], len(str(self.root)) - 1)
        self.assertFalse((self.root / 'catalog').exists())

    def test_shelf_preview_and_apply_reject_broken_catalogue_without_replacing_it(self):
        # Keep this check independent of the Windows temp folder's length.
        self.enterContext(patch.object(index, 'WINDOWS_DB_LIMIT', len(str(self.target / 'db'))))
        (self.target / 'db').mkdir(parents=True)
        page = self.target / 'index.html'
        db = self.target / 'db/metadata.db'
        manifest = self.target / 'manifest.json'
        page.write_bytes(b'page')
        db.write_bytes(b'data')
        manifest.write_text(json.dumps(dict(fingerprint=self.fingerprint, unknown_authors=1,
                                            html=sha256(b'page').hexdigest(),
                                            database=sha256(b'data').hexdigest())), encoding='utf-8')
        self.assertEqual(index.shelf_link(self.root)['report'], str(page))
        self.assertTrue(index.organize(self.root, apply=True)['reused'])
        for file, reason, changed in ((db, 'database', b'edit'), (page, 'html', None),
                                      (manifest, 'manifest', b'{')):
            with self.subTest(reason=reason):
                original = file.read_bytes()
                if changed is None:
                    file.unlink()
                else:
                    file.write_bytes(changed)
                self.assertIsNone(index.shelf_link(self.root))
                for apply in (False, True):
                    with self.assertRaises(Problem) as error:
                        index.organize(self.root, apply=apply)
                    self.assertEqual(error.exception.code, 'OUTPUT_CONFLICT')
                    context = error.exception.context
                    self.assertEqual(context['path'], str(self.target))
                    self.assertEqual(context['file'], str(file))
                    self.assertEqual(context['reason'], reason)
                self.assertTrue(self.target.is_dir())
                self.assertEqual(file.read_bytes() if file.exists() else None, changed)
                file.write_bytes(original)
