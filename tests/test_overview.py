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
