"""Protect an isolated library across metadata changes, disk swaps and partial scans."""
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from kindletool import paths
from kindletool.library import protect, storage


class ProtectionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(paths, 'ROOT', self.root))
        self.enterContext(patch.object(protect, 'ROOT', self.root))
        self.enterContext(patch.object(paths, 'LIBRARY_ID', str(uuid4())))
        self.marker = self.root / storage.MARKER
        self.marker.write_text(paths.LIBRARY_ID, encoding='ascii')
        self.ready = self.root / 'ready'
        self.ready.mkdir()
        self.book = self.ready / '星港.pdf'
        self.book.write_bytes(b'original')
        self.store = self.root / 'catalog/protection'

    def run_cli(self, *args):
        out = StringIO()
        with redirect_stdout(out):
            status = protect.main(args)
        result = json.loads(out.getvalue())
        self.assertEqual(result['exit_code'], status)
        return result

    def test_append_only_history_and_unchanged_rerun(self):
        self.assertEqual(self.run_cli()['exit_code'], 2)
        self.assertFalse(self.store.parent.exists())
        old = Path(self.run_cli('--create')['manifest'])
        saved = old.read_bytes()
        first = json.loads(saved)['books'][self.book.name]
        self.assertEqual(first['sha256'], sha256(b'original').hexdigest())
        (self.ready / '02.epub').write_bytes(b'new')
        quick = self.run_cli()
        self.assertEqual(quick['changes']['added'], ['02.epub'])
        second = self.run_cli('--create')
        self.assertEqual(second['counts']['added'], 1)
        self.assertTrue(second['created'])
        self.assertEqual(json.loads(Path(second['manifest']).read_bytes())['previous'], old.name)
        self.assertFalse(self.run_cli('--create')['created'])
        self.assertEqual(old.read_bytes(), saved)
        self.assertEqual(len(list(self.store.glob('*.json'))), 2)
        self.assertFalse(list(self.store.glob('*.tmp')))

    def test_detect_content_change_even_with_original_size_and_timestamp(self):
        baseline = Path(self.run_cli('--create')['manifest'])
        old = self.book.stat()
        self.book.write_bytes(b'modified')
        os.utime(self.book, ns=(old.st_atime_ns, old.st_mtime_ns))
        with patch.object(protect.audit, 'file_digest', side_effect=AssertionError('quick check read a book')):
            self.assertEqual(self.run_cli()['exit_code'], 0)
        for mode in ('--deep', '--create'):
            result = self.run_cli(mode)
            self.assertEqual(result['error']['code'], 'LIBRARY_CHANGED')
            self.assertEqual(result['changes']['changed'], [self.book.name])
            self.assertEqual(result['exit_code'], 5)
        self.book.rename(self.ready / 'renamed.pdf')
        result = self.run_cli('--create')
        self.assertEqual(result['changes']['missing'], [self.book.name])
        self.assertEqual(result['changes']['added'], ['renamed.pdf'])
        self.assertEqual(list(self.store.glob('*.json')), [baseline])

    def test_append_reads_only_new_books_and_preserves_original_evidence(self):
        baseline = Path(self.run_cli('--create')['manifest'])
        original = baseline.read_bytes()
        # A fast scan intentionally cannot see this change. A future full pass must.
        info = self.book.stat()
        self.book.write_bytes(b'modified')
        os.utime(self.book, ns=(info.st_atime_ns, info.st_mtime_ns))
        new = self.ready / '下一部' / '02.epub'
        new.parent.mkdir()
        new.write_bytes(b'new')
        opened = []
        real_open = Path.open

        def observe(path, *args, **kwargs):
            if path.is_relative_to(self.ready):
                opened.append(path)
            return real_open(path, *args, **kwargs)

        with patch.object(Path, 'open', observe):
            added = self.run_cli('--append')
            same = self.run_cli('--append')
        self.assertEqual(opened, [new])
        self.assertTrue(added['created'])
        self.assertFalse(added['deep'])
        self.assertEqual(added['counts']['quick_checked'], 1)
        self.assertEqual(added['counts']['hashed'], 1)
        self.assertFalse(same['created'])
        self.assertEqual(same['counts']['hashed'], 0)
        self.assertEqual(same['manifest'], added['manifest'])
        self.assertEqual(baseline.read_bytes(), original)
        latest = json.loads(Path(added['manifest']).read_bytes())
        self.assertEqual(latest['previous'], baseline.name)
        self.assertEqual(latest['books'][self.book.name], json.loads(original)['books'][self.book.name])
        self.assertEqual(latest['books']['下一部/02.epub']['sha256'], sha256(b'new').hexdigest())
        self.assertEqual(self.run_cli('--deep')['changes']['changed'], [self.book.name])

    def test_append_requires_baseline_and_rejects_old_file_changes_before_hashing(self):
        self.assertEqual(self.run_cli('--append')['error']['context']['reason'], 'baseline_missing')
        for other in ('--create', '--deep'):
            self.assertEqual(self.run_cli('--append', other)['error']['code'], 'INVALID_OPTIONS')
        self.assertFalse(self.store.exists())
        baseline = Path(self.run_cli('--create')['manifest'])
        (self.ready / '02.epub').write_bytes(b'new')
        info = self.book.stat()
        with patch.object(protect.audit, 'file_digest', side_effect=AssertionError('read before preflight')):
            os.utime(self.book, ns=(info.st_atime_ns, info.st_mtime_ns + 5000000000))
            self.assertEqual(self.run_cli('--append')['changes']['changed'], [self.book.name])
            self.book.write_bytes(b'changed size')
            os.utime(self.book, ns=(info.st_atime_ns, info.st_mtime_ns))
            self.assertEqual(self.run_cli('--append')['changes']['changed'], [self.book.name])
            self.book.unlink()
            self.assertEqual(self.run_cli('--append')['changes']['missing'], [self.book.name])
        self.assertEqual(list(self.store.glob('*.json')), [baseline])

    def test_append_refuses_new_file_changed_between_inventory_and_hashing(self):
        baseline = Path(self.run_cli('--create')['manifest'])
        new = self.ready / '02.epub'
        new.write_bytes(b'new')
        collect = protect.audit.collect

        def concurrent_write(root, **kwargs):
            data = collect(root, **kwargs)
            new.write_bytes(b'still writing')
            return data

        with patch.object(protect.audit, 'collect', side_effect=concurrent_write):
            result = self.run_cli('--append')
        self.assertEqual(result['error']['context']['reason'], 'scan_changed')
        self.assertEqual(result['counts']['hashed'], 0)
        self.assertEqual(list(self.store.glob('*.json')), [baseline])

    def test_stale_epub_receipt_preserves_file_diffs_and_blocks_publication(self):
        folder = self.ready / '星港' / 'EPUB'
        folder.mkdir(parents=True)
        book = folder / '星港.epub'
        book.write_bytes(b'original')
        receipt = folder / 'book.json'
        receipt.write_text(json.dumps(dict(state='verified', title='星港', series='',
                                           filename=book.name, bytes=book.stat().st_size,
                                           mtime_ns=book.stat().st_mtime_ns)), encoding='utf8')
        baseline = Path(self.run_cli('--create')['manifest'])
        original = book.relative_to(self.ready).as_posix()
        book.write_bytes(b'modified book')
        changed = self.run_cli('--deep')
        self.assertEqual(changed['error']['code'], 'LIBRARY_CHANGED')
        self.assertEqual(changed['changes']['changed'], [original])
        self.assertIn(str(receipt), changed['warnings'])
        book.rename(self.ready / 'new.epub')
        for args in ((), ('--create',)):
            result = self.run_cli(*args)
            self.assertEqual(result['changes']['missing'], [original])
            self.assertEqual(result['changes']['added'], ['new.epub'])
            self.assertIn(str(receipt), result['warnings'])
        # Even with only added files, unverified shelf records prevent a new baseline.
        book.write_bytes(b'original')
        stamp = json.loads(receipt.read_text(encoding='utf8'))['mtime_ns']
        os.utime(book, ns=(stamp, stamp))
        receipt.write_text('{}', encoding='utf8')
        for mode in ('--create', '--append'):
            partial = self.run_cli(mode)
            self.assertEqual(partial['error']['context']['reason'], 'incomplete_scan')
            self.assertEqual(partial['changes'], dict(added=['new.epub'], changed=[], missing=[]))
        self.assertEqual(list(self.store.glob('*.json')), [baseline])

    def test_unreadable_tree_or_failed_hash_does_not_imply_books_are_missing(self):
        baseline = Path(self.run_cli('--create')['manifest'])
        with patch.object(protect.audit, '_digest', side_effect=OSError):
            failed = self.run_cli('--create')
        self.ready.rename(self.root / 'offline')
        for result in (failed, self.run_cli()):
            self.assertEqual(result['error']['context']['reason'], 'incomplete_scan')
            self.assertNotIn('changes', result)
            self.assertTrue(result['warnings'])
        self.assertEqual(list(self.store.glob('*.json')), [baseline])

    def test_broken_or_wrongly_typed_manifest_is_not_refreshed(self):
        path = Path(self.run_cli('--create')['manifest'])
        record = json.loads(path.read_bytes())
        path.write_text('invalid')
        self.assertEqual(self.run_cli('--create')['error']['context']['reason'], 'baseline_invalid')
        record['books'][self.book.name] = {'size': True, 'sha256': 3}
        malformed = json.dumps(record).encode('utf8')
        # Exercise the schema check even if a file has a consistent digest.
        path.write_bytes(malformed)
        path.rename(path.with_name(path.name.rsplit('-', 1)[0] + '-' + sha256(malformed).hexdigest() + '.json'))
        result = self.run_cli('--deep')
        self.assertEqual(result['error']['context']['reason'], 'baseline_invalid')
        self.assertEqual(result['exit_code'], 5)

    def test_corruption_in_an_older_manifest_blocks_checks_and_append(self):
        first = Path(self.run_cli('--create')['manifest'])
        (self.ready / '02.epub').write_bytes(b'new')
        second = Path(self.run_cli('--append')['manifest'])
        first.write_bytes(b'damaged')
        result = self.run_cli('--deep')
        self.assertEqual(result['error']['context']['reason'], 'baseline_invalid')
        self.assertIn(first.name, result['warnings'])
        (self.ready / '03.epub').write_bytes(b'next')
        self.assertEqual(self.run_cli('--append')['error']['context']['reason'], 'baseline_invalid')
        self.assertEqual(sorted(self.store.glob('*.json')), [first, second])

    def test_deep_check_rejects_book_replaced_after_its_content_was_read(self):
        alias = self.ready / '星海.pdf'
        alias.hardlink_to(self.book)
        self.run_cli('--create')
        stamp = self.book.stat().st_mtime_ns

        def replace_link(position, total):
            if position == 2:
                # A sync utility replaces one name with a separate, same-size copy.
                self.book.unlink()
                self.book.write_bytes(b'modified')
                os.utime(self.book, ns=(stamp, stamp))

        with patch.object(protect.audit, 'file_digest', wraps=protect.audit.file_digest) as digest:
            result = protect.run(self.root, deep=True, progress=replace_link)
        self.assertEqual(digest.call_count, 1)
        self.assertEqual(result['error']['context']['reason'], 'scan_changed')
        self.assertEqual(self.run_cli('--deep')['changes']['changed'], [self.book.name])

    def test_deep_check_detects_baseline_removed_during_verification(self):
        first = Path(self.run_cli('--create')['manifest'])

        def move_manifest(position, total):
            first.rename(self.root / first.name)

        result = protect.run(self.root, deep=True, progress=move_manifest)
        self.assertEqual(result['error']['context']['reason'], 'baseline_changed')
        self.assertFalse(list(self.store.glob('*.json')))

    def test_relocated_library_keeps_valid_links_and_rejects_conflicting_digests(self):
        first = Path(self.run_cli('--create')['manifest'])
        moved = self.root / '新位置'
        ready = moved / 'ready'
        ready.mkdir(parents=True)
        (moved / storage.MARKER).write_bytes(self.marker.read_bytes())
        store = moved / 'catalog/protection'
        store.mkdir(parents=True)
        (store / first.name).write_bytes(first.read_bytes())
        book = ready / self.book.name
        book.write_bytes(self.book.read_bytes())
        stamp = self.book.stat().st_mtime_ns
        os.utime(book, ns=(stamp, stamp))
        with patch.object(paths, 'ROOT', moved), patch.object(protect, 'ROOT', moved):
            self.assertEqual(self.run_cli('--deep')['exit_code'], 0)
            (ready / '副本.pdf').hardlink_to(book)
            self.assertTrue(self.run_cli('--append')['created'])
            self.assertEqual(self.run_cli('--deep')['exit_code'], 0)
            book.write_bytes(b'modified')
            os.utime(book, ns=(stamp, stamp))
            (ready / '新副本.pdf').hardlink_to(book)
            result = self.run_cli('--append')
            self.assertEqual(result['error']['code'], 'LIBRARY_CHANGED')
            self.assertIn('新副本.pdf', result['warnings'])
            self.assertFalse(result['created'])
            self.assertEqual(len(list(store.glob('*.json'))), 2)

    def test_unexpected_disk_and_changed_tree_do_not_publish(self):
        collect = protect.audit.collect

        def swap(root, **kwargs):
            data = collect(root, **kwargs)
            self.marker.write_text(str(uuid4()), encoding='ascii')
            return data

        with patch.object(protect.audit, 'collect', side_effect=swap):
            self.assertEqual(self.run_cli('--create')['error']['code'], 'LIBRARY_MISMATCH')
        self.assertFalse(self.store.exists())
        self.marker.write_text(paths.LIBRARY_ID, encoding='ascii')

        def changed(root, **kwargs):
            data = collect(root, **kwargs)
            if kwargs.get('hashes'):
                (self.ready / 'more.pdf').write_bytes(b'later')
            return data

        with patch.object(protect.audit, 'collect', side_effect=changed):
            self.assertEqual(self.run_cli('--create')['error']['context']['reason'], 'scan_changed')
        self.assertFalse(self.store.exists())

    def test_empty_books_and_catalog_junction_are_blocked(self):
        from _winapi import CreateJunction
        self.book.write_bytes(b'')
        self.assertEqual(self.run_cli('--create')['error']['context']['reason'], 'incomplete_scan')
        self.book.write_bytes(b'valid')
        target = self.root / 'outside'
        target.mkdir()
        junction = self.root / 'catalog'
        CreateJunction(str(target), str(junction))
        self.addCleanup(junction.rmdir)
        result = self.run_cli('--create')
        self.assertEqual(result['error']['context']['reason'], 'unsafe_manifest_path')
        self.assertFalse(list(target.iterdir()))
