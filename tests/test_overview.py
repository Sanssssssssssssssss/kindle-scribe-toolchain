"""Validate offline integration using a private fixture library and a fake catalog."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kindletool.comics.bundles import read_json, write_json
from kindletool.library.overview import condensed, overview
from kindletool.library.updates import CatalogError


class LibraryOverview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.reading = self.root / 'reading'
        self.pdf = self.root / 'ready/星港/电脑阅读/01 #1.pdf'
        self.pdf.parent.mkdir(parents=True)
        self.pdf.write_bytes(b'fixture')
        self.edition('第01话')

    def edition(self, *names):
        write_json(self.reading / 'jobs/old/desktop/desktop.json',
                   {'books': [{'file': str(self.pdf), 'toc': [[1, n, i] for i, n in enumerate(names, 1)]}]})

    def catalog(self, *args):
        if args[0] == 'search':
            return [dict(name='星港', path_word='port')]
        if args[1] == 'comic':
            return dict(name='星港', path_word='port', groups=[dict(path_word='default', count=2)])
        return [dict(name='第1话'), dict(name='第2话')]

    def test_numbered_document_stays_visible_and_is_never_queried_as_a_comic(self):
        book = self.root / 'ready/1984/EPUB/1984.epub'
        book.parent.mkdir(parents=True)
        book.write_bytes(b'fixture')
        write_json(book.parent / 'book.json', dict(title='1984', series='', filename=book.name,
                   state='verified', bytes=book.stat().st_size, mtime_ns=book.stat().st_mtime_ns))
        with patch('kindletool.library.updates.catalog', side_effect=AssertionError('document lookup')):
            result = overview(self.root, '1984', refresh=True)
        self.assertEqual(result['exit_code'], 0)
        self.assertEqual(result['counts']['updates'], {'document': 1})
        self.assertIn('本地文档', Path(result['report']).read_text(encoding='utf-8'))
        from kindletool.library.updates import check
        calls = []
        def query(*args):
            if args[0] == 'search':
                calls.append(args[1])
            return self.catalog(*args)
        data = check(self.root, self.reading / 'updates', {}, query=query)
        self.assertEqual((data['checked'], data['documents_excluded'], data['paused']), (1, 1, 0))
        self.assertEqual(len(calls), 1)
        self.assertNotIn('1984', str(calls))

    def test_standalone_book_does_not_hide_a_series_volume_with_the_same_title(self):
        from types import SimpleNamespace
        from kindletool.library import audit, index
        from kindletool.library.reading import ReadingQueue

        books = []
        for title, series in [('晨风', '月海'), ('晨风', ''), ('晨风续', '')]:
            folder = 'EPUB 1' if series else 'EPUB'
            book = self.root / 'ready' / (series or title) / folder / (title + '.epub')
            book.parent.mkdir(parents=True)
            book.write_bytes(b'fixture')
            write_json(book.parent / 'book.json', dict(
                title=title, series=series, number=1 if series else None, filename=book.name,
                state='verified', bytes=book.stat().st_size, mtime_ns=book.stat().st_mtime_ns))
            books.append(str(book))
        queue = ReadingQueue(self.root, self.reading, None, None, None)
        for query in ('晨风', '晨风.epub', '《晨风》'):
            found = queue.find(SimpleNamespace(title=query, series=False))
            self.assertCountEqual(found['local'], books[:2])
            self.assertEqual(found['local_count'], 2)
            self.assertEqual(found['matched'], 0)
            rows = overview(self.root, query)['series']
            self.assertCountEqual([f for row in rows for f in row['files']], books[:2])
            self.assertCountEqual([r['path'] for r in audit.collect(self.root, title=query)['files']], books[:2])
            self.assertEqual(index._inventory(self.root, query)[0]['counts']['files'], 2)
        self.assertEqual(overview(self.root, '月海')['series'][0]['files'], books[:1])

    def test_matching_books_in_a_mixed_series_preserve_order_and_the_local_hold(self):
        title = '夜航:零/前传'
        state = self.reading / 'state.json'
        write_json(state, {'want': [dict(title=title, status='waiting_for_source', delivery='local_only')]})
        before = state.read_bytes()
        for number in (10, 2, 0):
            name = '夜航 零 前传' + ('续' if number == 10 else '')
            path = self.root / f'ready/星港/EPUB {number}/{name}.epub'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'fixture')
            write_json(path.parent / 'book.json', dict(
                title=title + ('续' if number == 10 else ''), series='星港', number=number,
                filename=path.name, state='verified', bytes=path.stat().st_size, mtime_ns=path.stat().st_mtime_ns))
        full = overview(self.root, '星港')
        self.assertEqual(full['counts']['files'], 4)
        html = Path(full['report']).read_text(encoding='utf-8')
        self.assertRegex(html, r'data-name="[^"]*夜航:零/前传')
        self.assertRegex(html, r'data-modes="[^"]*document')
        self.assertLess(html.index('第 0 册 · ' + title, html.index('<details>')),
                        html.index('第 2 册 · ' + title, html.index('<details>')))
        self.assertIn('本机已有同名 EPUB', html)
        self.assertNotIn('等素材', html)
        with patch('kindletool.library.updates.catalog', side_effect=AssertionError('document lookup')):
            selected = overview(self.root, title, refresh=True)
        self.assertEqual(selected['counts']['updates'], {'document': 1})
        self.assertEqual([b['number'] for b in selected['series'][0]['books']], [0, 2])
        self.assertTrue(selected['queue'][0]['local_candidate'] and selected['queue'][0]['local_only'])
        self.assertEqual(state.read_bytes(), before)
        self.assertEqual(overview(self.root, '夜航 零 前传.epub')['counts']['files'], 2)
        path.write_bytes(b'changed receipt')
        damaged = overview(self.root, title)
        self.assertEqual(damaged['counts']['files'], 1)
        self.assertEqual(damaged['exit_code'], 2)

    def test_refresh_pending_is_reconciled_against_real_local_coverage(self):
        with patch('kindletool.library.updates.catalog', side_effect=self.catalog):
            result = overview(self.root, refresh=True)
        self.assertEqual(condensed(result)['to_add'][0]['available'], ['2'])
        with patch('kindletool.library.updates.catalog', side_effect=AssertionError('unexpected network')):
            self.assertEqual(overview(self.root)['counts']['updates'], {'updates': 1})
            self.edition('第01话', '第02话')
            result = overview(self.root)
            self.assertEqual(result['counts']['updates'], {'stale': 1})
            self.assertEqual(condensed(result)['to_add'], [])
            self.pdf.unlink()
            self.assertEqual(overview(self.root)['counts']['files'], 0)

    def test_manual_binding_and_pause_override_cached_rows(self):
        with patch('kindletool.library.updates.catalog', side_effect=self.catalog):
            overview(self.root, refresh=True)
        path = self.reading / 'updates/bindings.json'
        write_json(path, {'星港': {'source': 'different'}})
        self.assertEqual(overview(self.root)['counts']['updates'], {'stale': 1})
        write_json(path, {'星港': {'paused': True}})
        self.assertEqual(overview(self.root)['counts']['updates'], {'paused': 1})

    def test_partial_refresh_does_not_lose_books_or_publish_previous_success(self):
        with patch('kindletool.library.updates.catalog', side_effect=self.catalog):
            overview(self.root, refresh=True)
        with patch('kindletool.library.updates.catalog', side_effect=CatalogError('TIMEOUT')):
            result = overview(self.root, refresh=True)
        self.assertEqual(result['exit_code'], 4)
        self.assertEqual(result['series'][0]['update']['code'], 'TIMEOUT')
        self.assertEqual(result['counts']['pdf'], 1)
        self.assertFalse(condensed(result)['to_add'])

    def test_local_queue_redaction_links_and_job_recovery(self):
        state = self.reading / 'state.json'
        write_json(state, dict(want=[dict(title='<script>bad</script>', status='waiting_for_source',
                                           delivery='local_only', device_id='private-id', source_url='secret-url'),
                                     dict(title='已处理', status='on_device')], finished=[]))
        before = state.read_bytes()
        job = self.reading / 'jobs/stopped'
        write_json(job / 'task-plan.json', {})
        write_json(job / 'status.json', dict(state='running', title='中断', stage='pdf', receipts={}))
        result = overview(self.root)
        self.assertEqual(result['tasks'][0]['code'], 'INTERRUPTED')
        self.assertEqual(len(result['queue']), 1)
        self.assertTrue(result['queue'][0]['local_only'])
        self.assertEqual(before, state.read_bytes())
        html = Path(result['report']).read_text(encoding='utf-8')
        self.assertNotIn('<script>bad', html)
        self.assertIn(self.pdf.as_uri(), html)
        for tag in ('private-id', 'secret-url'):
            self.assertNotIn(tag, html + json.dumps(result))
        self.assertEqual(read_json(Path(result['manifest'])), result)

    def test_exact_title_does_not_mix_a_sequels_tasks_into_the_selection(self):
        write_json(self.reading / 'state.json', {'want': [dict(title='星港续', status='waiting_for_source')]})
        job = self.reading / 'jobs/sequel'
        write_json(job / 'task-plan.json', {})
        write_json(job / 'status.json', dict(state='planned', title='星港续', receipts={}))
        selected = overview(self.root, title='星港')
        self.assertEqual(selected['counts']['series'], 1)
        self.assertFalse(selected['tasks'] or selected['queue'])
        broader = overview(self.root, title='星')
        self.assertTrue(broader['tasks'] and broader['queue'])

    def test_filtered_snapshot_keeps_whole_library_intact_and_ignores_broken_job(self):
        bad = self.reading / 'jobs/broken'
        write_json(bad / 'task-plan.json', {})
        (bad / 'status.json').write_text('{"title":', encoding='utf-8')
        all_books = overview(self.root)
        self.assertEqual(all_books['exit_code'], 2)
        self.assertEqual(all_books['counts']['series'], 1)
        filtered = overview(self.root, title='不同系列')
        self.assertEqual(filtered['counts']['series'], 0)
        self.assertEqual(read_json(Path(all_books['manifest'])), all_books)
