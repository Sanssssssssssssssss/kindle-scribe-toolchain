"""Read-only source fakes for library discovery, deltas and update tracking."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kindletool.comics.bundles import read_json, write_json
from kindletool.library.coverage import collect, import_native, labels, compare, fingerprint
from kindletool.library.updates import check, configure, latest_rows, parser, refresh, CatalogError
from kindletool.library.update_view import write_page
from kindletool.tasks.errors import Problem
from kindletool.tasks.progress import exclusive


class Updates(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.store = self.home / 'reading/updates'
        self.file = self.home / 'ready/星港/电脑阅读/01.pdf'
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(b'fixture')
        self.local('第001话', '第002话')
        self.remote = ['第01話', '第02話', '第3话']
        self.calls = []

    def local(self, *entries):
        write_json(self.home / 'reading/jobs/local/desktop/desktop.json',
                   dict(books=[dict(file=str(self.file), toc=[[1, v, i] for i, v in enumerate(entries, 1)])]))

    def query(self, *args):
        self.calls.append(args)
        if args[0] == 'search':
            return [dict(name='星港', path_word='port')]
        self.assertEqual(args[0], 'source')
        if args[1] == 'comic':
            return dict(name='星港', path_word='port', groups=[dict(path_word='default', count=len(self.remote))])
        self.assertEqual(args[1], 'chapters')
        return [dict(name=n) for n in self.remote]

    def run_check(self, query=None, bindings=None, **params):
        return check(self.home, self.store, bindings or {}, query=query or self.query, **params)

    def test_repeated_check_preserves_pending_until_files_catch_up(self):
        first = self.run_check()['rows'][0]
        self.assertEqual(first['available'], ['3'])
        self.assertIsNone(first['since_last'])
        self.remote += ['第3.5话', '第04话试看', '番外07', '第04-06话']
        second = self.run_check()['rows'][0]
        self.assertEqual(second['available'], ['3', '3.5', '4', '5', '6'])
        self.assertEqual(second['since_last'], ['3.5', '4', '5', '6'])
        self.local('第01-03话', '第003.5话', '第04-06话')
        self.assertEqual(self.run_check()['rows'][0]['state'], 'current')
        self.assertEqual(sum(a[0] == 'search' for a in self.calls), 1)
        self.assertEqual(self.file.read_bytes(), b'fixture')

    def test_real_gaps_are_separate_from_merged_split_numbers(self):
        self.local('第01-03话', '第05话')
        self.remote = ['第01话', '第2.5话', '第04话', '第5话', '6卷番外', '第06话']
        row = self.run_check()['rows'][0]
        self.assertEqual((row['available'], row['missing'], row['uncertain']), (['6'], ['4'], ['2.5']))

    def test_no_volume_to_chapter_guess_and_no_preview(self):
        self.remote = ['第15卷', '第99话试看', '第2话番外', '动画纪念']
        row = self.run_check()['rows'][0]
        self.assertEqual(row['code'], 'UNIT_MISMATCH')
        self.assertEqual(row['other_latest'], '15')
        self.assertNotIn('available', row)
        self.assertEqual(labels('第01–03卷'), ('volume', {'1', '2', '3'}))
        self.assertEqual(compare({'18'}, {'8'})['state'], 'behind')

    def test_numbered_ending_and_preview_only_tail(self):
        self.remote = ['第1話', '第2話(完)', '第3话试看', '第4話試讀']
        row = self.run_check()['rows'][0]
        self.assertEqual((row['latest'], row['available'], row['previews']), ('2', [], ['3', '4']))
        self.remote = ['第1話', '最終話']
        row = self.run_check()['rows'][0]
        self.assertTrue(row['unnumbered_ending'])
        self.assertEqual(row['latest'], '1')

    def test_source_failure_preserves_snapshot_and_reports_other_series(self):
        self.run_check()
        old = read_json(self.store / 'seen.json')
        second = self.home / 'ready/灯塔/电脑阅读/02.pdf'
        second.parent.mkdir(parents=True)
        second.write_bytes(b'fixture')
        write_json(self.home / 'reading/jobs/second/desktop/desktop.json',
                   dict(books=[dict(file=str(second), toc=[[1, '第01话', 1]])]))

        def partial(*args):
            if 'port' in args:
                raise CatalogError('TIMEOUT')
            if args[0] == 'search':
                return [dict(name='灯塔', path_word='light')]
            if args[1] == 'comic':
                return dict(name='灯塔', path_word='light', groups=[dict(path_word='default', count=2)])
            return [dict(name='第01话'), dict(name='第02话')]

        failed = self.run_check(query=partial)
        self.assertEqual(failed['state'], 'partial')
        self.assertEqual(failed['exit_code'], 4)
        self.assertEqual(failed['rows'][0]['available'], ['2'])
        self.assertEqual(failed['rows'][1]['code'], 'TIMEOUT')
        self.assertEqual(read_json(self.store / 'seen.json')['星港'], old['星港'])
        self.remote.append('第04话')
        self.assertEqual(self.run_check(title='星港')['rows'][0]['since_last'], ['4'])
        self.assertEqual(read_json(self.store / 'library.json'), failed)

    def test_manual_alias_stays_paused_until_resumed_and_detects_edition_change(self):
        bindings = {}

        def edit(*args):
            cmd = parser().parse_args([*args, '--title', '星港'])
            configure(self.home, self.store, bindings, cmd)

        edit('pause')
        edit('bind', '--source', 'port', '--group', 'default')
        self.assertEqual(self.run_check(bindings=bindings)['checked'], 0)
        self.assertEqual(self.calls, [])
        edit('resume')
        self.run_check(bindings=bindings)

        def renamed(*args):
            response = self.query(*args)
            if args[1] == 'comic':
                response['name'] = '星港外传'
            return response

        row = self.run_check(query=renamed, bindings=bindings)['rows'][0]
        self.assertEqual(row['code'], 'EDITION_CHANGED')
        self.assertNotIn('available', row)

    def test_paused_and_ambiguous_series_do_not_trigger_chapter_queries(self):
        self.assertEqual(self.run_check(bindings={'星港': {'paused': True}})['checked'], 0)
        self.assertEqual(self.calls, [])
        def ambiguous(*args):
            self.assertEqual(args[0], 'search')
            return [dict(name='星港', path_word='a'), dict(name='星港', path_word='b')]
        self.assertEqual(self.run_check(query=ambiguous)['rows'][0]['code'], 'AMBIGUOUS')

    def test_truncated_response_is_not_current(self):
        def truncated(*args):
            response = self.query(*args)
            return response[:-1] if args[:2] == ('source', 'chapters') else response
        self.assertEqual(self.run_check(truncated)['rows'][0]['code'], 'INCOMPLETE')

    def test_duplicate_or_blank_catalog_entry_cannot_replace_last_success(self):
        self.run_check()
        old = read_json(self.store / 'seen.json')
        for replacement, code in [('第002话', 'DUPLICATE_ENTRY'), (' ', 'INVALID_RESPONSE')]:
            self.remote[-1] = replacement
            error = self.run_check()
            self.assertEqual(error['exit_code'], 4)
            self.assertEqual(error['rows'][0]['code'], code)
            self.assertEqual(read_json(self.store / 'seen.json'), old)
        self.remote = ['第1话', '第2话', '第3话', '第4话']
        self.assertEqual(self.run_check()['rows'][0]['since_last'], ['4'])

    def test_filtered_checks_accumulate_failures_and_recover_latest_without_consuming_seen(self):
        first = self.run_check()
        second = self.home / 'ready/星港外传/电脑阅读/01.pdf'
        second.parent.mkdir(parents=True)
        second.write_bytes(b'other')
        write_json(self.home / 'reading/jobs/side/desktop.json',
                   dict(books=[dict(file=str(second), toc=[[1, '第1话', 1]])]))
        latest = self.store / 'latest.json'
        latest.write_text('{', encoding='utf-8')
        self.calls.clear()
        side = self.run_check(title='星港外传')
        records = read_json(latest)
        self.assertEqual(records['星港']['row'], first['rows'][0])
        self.assertEqual(records['星港外传']['row']['code'], 'NO_MATCH')
        self.assertEqual(records['星港外传']['checked_at'], side['checked_at'])
        self.assertEqual(self.calls, [('search', '星港外传')])
        self.calls.clear()
        paused = self.run_check(title='星港', bindings={'星港': {'paused': True}})
        self.assertEqual(paused['paused_titles'], ['星港'])
        self.assertEqual(self.calls, [])
        self.assertEqual(read_json(latest), records)
        self.remote.append('第4话')
        self.run_check(title='星港')
        records = read_json(latest)
        self.assertEqual(records['星港']['row']['since_last'], ['4'])
        self.assertEqual(records['星港外传']['row'], side['rows'][0])
        self.assertEqual(read_json(self.store / 'library.json'), first)
        write_json(latest, {**records, 'bad': dict(checked_at='bad', row=dict(title=123))})
        self.assertEqual(latest_rows(self.store), records)

    def test_damaged_pause_config_blocks_lookups(self):
        self.store.mkdir(parents=True)
        with patch('kindletool.library.updates.catalog', self.query):
            for invalid in ('{"星港":{"paused":"false"}}', '{'):
                (self.store / 'bindings.json').write_text(invalid, encoding='utf-8')
                with self.assertRaises(Problem) as caught:
                    refresh(self.home)
                self.assertEqual(caught.exception.code, 'VERIFY_FAILED')
        self.assertFalse(self.calls)

    def test_refresh_uses_saved_binding_and_lock_and_retries_failed_report(self):
        binding = dict(source='port', group='default', unit='chapter')
        write_json(self.store / 'bindings.json', {'星港': dict(binding, paused=False)})
        with patch('kindletool.library.updates.catalog', self.query):
            with exclusive(self.store / '.check.lock'), self.assertRaises(Problem) as caught:
                refresh(self.home)
            self.assertEqual(caught.exception.code, 'TASK_BUSY')
            self.assertFalse(self.calls)
            original = refresh(self.home)
            row = original['rows'][0]
            self.assertEqual(row['binding'], binding)
            self.assertEqual(row['local_fingerprint'], fingerprint(collect(self.home)[0]['星港']))
            self.assertTrue(Path(original['report']).is_file())
            self.remote.append('第4话')
            with patch('kindletool.library.update_view.write_page', side_effect=OSError), self.assertRaises(Problem):
                refresh(self.home)
            self.local('第01话', '第02话', '第03话')
            current = refresh(self.home)['rows'][0]
            self.assertNotEqual(current['local_fingerprint'], row['local_fingerprint'])
            self.assertEqual(current['since_last'], ['4'])

    def test_malformed_local_records_do_not_drop_valid_siblings_or_inflate_coverage(self):
        write_json(self.store / 'native.json', ['corrupt'])
        write_json(self.home / 'reading/jobs/local/desktop/desktop.json',
                   dict(books=[dict(file=str(self.file), toc=[[1, '第99话', 1], [1, None, 2]]),
                               dict(file=str(self.file), toc=[[1, '第02话', 1]])]))
        data = self.run_check()
        self.assertEqual(data['exit_code'], 2)
        self.assertEqual(len(data['warnings']), 2)
        self.assertEqual(data['rows'][0]['available'], ['3'])
        write_json(self.home / 'reading/jobs/another/desktop.json',
                   dict(books=[dict(file=str(self.file), toc=[[1, '第77话', 1]])]))
        self.assertEqual(self.run_check()['checked'], 0)

    def test_old_receipt_overrides_misleading_filename_and_rejects_damage(self):
        file = self.file.parent / '星港 - 01 卷01至番外.mobi'
        file.write_bytes(b'old')
        receipt = self.home / 'old.json'
        write_json(receipt, [dict(file=str(file), series='星港', verified=True,
                                  native_chapters=['卷01', '卷02', '卷03', '番外'],
                                  sha256=sha256(b'old').hexdigest())])
        self.assertEqual(import_native(self.home, self.store, receipt), 1)
        info, problems = collect(self.home)
        self.assertFalse(problems)
        self.assertEqual(info['星港']['units']['volume'], {'1', '2', '3'})
        file.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            import_native(self.home, self.store, receipt)
        info, warnings = collect(self.home)
        self.assertTrue(warnings)
        self.assertNotIn(file, info['星港']['files'])

    def test_legacy_range_keeps_same_units_but_splits_mixed_units(self):
        for filename in ('星港 - 01 卷01至03.mobi', '星港 - 02 卷04至話017-019.mobi'):
            (self.file.parent / filename).write_bytes(b'old')
        info, warnings = collect(self.home)
        self.assertFalse(warnings)
        self.assertEqual(info['星港']['units']['volume'], {'1', '2', '3', '4'})
        self.assertEqual(info['星港']['units']['chapter'], {'1', '2', '17', '18', '19'})

    def test_deleted_book_and_html_safety(self):
        data = self.run_check()
        data['rows'][0]['title'] = '<script>bad</script>'
        write_page(data)
        self.assertNotIn('<script>', Path(data['report']).read_text(encoding='utf-8'))
        self.file.unlink()
        self.assertEqual(self.run_check()['total'], 0)
