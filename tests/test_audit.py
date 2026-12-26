"""Check shelf coverage and file identity with an isolated local library."""
from contextlib import redirect_stdout
from hashlib import file_digest, sha256
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kindletool import paths
from kindletool.comics.bundles import write_json
from kindletool.library import audit, coverage
from kindletool.library.overview import overview


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.ready = self.root / 'ready'

    def book(self, name, data=b'sample'):
        path = self.ready / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_multiple_formats_unlisted_edition_and_natural_volume_order(self):
        pdf = self.book('星港（中文连载版）/电脑阅读/星港 - 02.pdf')
        self.book('星港（中文连载版）/电脑阅读/星港 - 10.pdf')
        self.book('星港/四册版/星港 - 01 第001-010话.AZW3')
        self.book('星港/四册版/星港 - 01.epub')
        self.book('星港/阅读目录.html')
        self.book('星港续作/第一卷.cbz')
        receipt = self.root / 'reading/jobs/example/desktop/desktop.json'
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({'books': [dict(file=str(pdf), toc=[[1, '第10话', 1]])]}))
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob('*')}
        output = StringIO()
        with patch.object(audit, 'ROOT', self.root), redirect_stdout(output):
            code = audit.main(['--title', '星港'])
        self.assertEqual(code, 0)
        result = json.loads(output.getvalue())
        counts = result['counts']
        self.assertEqual((counts['series'], counts['editions'], counts['files']), (1, 2, 4))
        self.assertEqual((counts['indexed'], counts['unindexed']), (1, 3))
        self.assertEqual([Path(f['path']) for f in result['files'] if f['indexed']], [pdf])
        self.assertEqual([f['volume'] for f in result['files'] if f['format'] == 'pdf'], [2, 10])
        self.assertEqual(counts['formats'], {'epub': 1, 'azw3': 1, 'pdf': 2})
        self.assertEqual(audit.collect(self.root)['counts']['formats']['cbz'], 1)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.root.rglob('*')})

    def test_same_size_is_not_proof_of_duplication_and_hardlinks_count_once(self):
        p = self.book('星港/01.mobi', b'one')
        os.link(p, self.ready / '星港/02.mobi')
        self.book('星港/03.epub', b'one')
        self.book('星港/04.mobi', b'two')
        with patch.object(audit, 'file_digest', side_effect=AssertionError('unexpected file read')):
            fast = audit.collect(self.root)
        self.assertIsNone(fast['counts']['duplicate_bytes'])
        self.assertEqual(fast['counts']['hardlinks'], 1)
        self.assertEqual((fast['counts']['bytes'], fast['counts']['unique_bytes']), (12, 9))
        result = audit.collect(self.root, hashes=True)
        self.assertEqual(result['counts']['duplicate_groups'], 1)
        self.assertEqual(result['counts']['duplicate_bytes'], 3)
        rows = result['files']
        self.assertEqual(rows[1]['hardlink_of'], str(p))
        self.assertEqual(rows[1]['sha256'], sha256(b'one').hexdigest())
        self.assertEqual(rows[2]['duplicate_of'], str(p))
        self.assertNotIn('duplicate_of', rows[3])

    def test_series_order_comes_from_receipt_without_implying_manga_coverage(self):
        def packed(name, series='', number=None, bookmarks=None):
            path = self.book(name)
            receipt = dict(filename=path.name, title=path.stem, state='verified', series=series,
                           number=number, bytes=path.stat().st_size, mtime_ns=path.stat().st_mtime_ns)
            if bookmarks:
                receipt['bookmarks'] = bookmarks
            write_json(path.parent / 'book.json', receipt)

        packed('1984/EPUB/1984.epub')
        packed('年鉴/EPUB - 2026 历史/2026 历史.epub', '年鉴')
        packed('群星/EPUB 2/夜航.epub', '群星', 3.5, [['第4话', 1]])
        packed('群星/EPUB 8/作者访谈.epub', '群星', 8)
        audit_result = audit.collect(self.root)
        self.assertEqual(audit_result['counts']['indexed'], 4)
        numbers = {Path(row['path']).stem: row['volume'] for row in audit_result['files']}
        self.assertEqual(numbers, {'1984': None, '2026 历史': None, '夜航': 3.5, '作者访谈': 8})
        series, warnings = coverage.collect(self.root)
        self.assertFalse(warnings)
        self.assertEqual({k for k, row in series.items() if row['document_only']}, {'1984', '年鉴'})
        self.assertEqual(series['群星']['units'], {'chapter': {'4'}})

    def test_moved_library_resolves_legacy_paths_without_losing_links(self):
        old = self.root / 'former_location'
        pdf = self.book('星港/电脑阅读/星港 - 01 #1.pdf')
        second = self.book('星港/02.pdf')
        native = self.book('星港/原生/03.mobi')
        job = self.root / 'reading/jobs/old'
        write_json(job / 'desktop.json', dict(books=[
            dict(file=str(old / pdf.relative_to(self.root)), toc=[[1, '第1话', 1]]),
            dict(file=second.relative_to(self.root).as_posix(), toc=[[1, '第2话', 1]])]))
        write_json(job / 'build-results.json', [
            dict(series='星港', file=native.relative_to(self.ready).as_posix(),
                 verified=True, native_chapters=['第3话'])])
        write_json(job / 'build-complete.json', dict(books=1))
        with patch.object(paths, 'ROOT', self.root), patch.object(paths, 'LIBRARY_ROOTS', (old,)):
            data = overview(self.root)
            self.assertEqual(audit.collect(self.root)['counts']['indexed'], 3)
        self.assertEqual(data['exit_code'], 0)
        self.assertEqual(data['counts']['series'], 1)
        self.assertEqual(data['series'][0]['local'], {'chapter': '3'})
        page = Path(data['report']).read_text(encoding='utf-8')
        for file in (pdf, second, native):
            self.assertIn(file.as_uri(), page)
        self.assertNotIn(old.as_uri(), page)

    def test_directory_link_cannot_pull_external_files_into_the_inventory(self):
        from _winapi import CreateJunction
        other = self.root / 'other'
        other.mkdir()
        (other / 'outside.pdf').write_bytes(b'private')
        book = self.book('星港/01.pdf')
        junction = self.ready / 'alias'
        CreateJunction(str(other), str(junction))
        self.addCleanup(junction.rmdir)
        result = audit.collect(self.root, hashes=True)
        self.assertEqual(result['state'], 'partial')
        self.assertTrue(result['warnings'])
        self.assertEqual([f['path'] for f in result['files']], [str(book)])
        self.assertEqual(result['counts']['unknown'], 1)

    def test_changed_file_cannot_obtain_a_valid_digest(self):
        book = self.book('星港/01.pdf')

        def replace_during_read(stream, method):
            checksum = file_digest(stream, method)
            book.write_bytes(b'changed while hashing')
            return checksum

        with patch.object(audit, 'file_digest', side_effect=replace_during_read):
            result = audit.collect(self.root, hashes=True)
        self.assertEqual(result['state'], 'partial')
        self.assertNotIn('sha256', result['files'][0])
        self.assertEqual(result['counts']['duplicate_groups'], 0)
