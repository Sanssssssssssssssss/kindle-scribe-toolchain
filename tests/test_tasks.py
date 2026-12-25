"""Behavioral checks at the task boundary. No devices, real accounts or real libraries."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kindletool.comics.bundles import read_json, write_json
from kindletool.comics import workflow
from kindletool.tasks import cli, runner, delivery
from kindletool.tasks.errors import Problem
from kindletool.tasks.progress import Reporter, snapshot, stream_events


class Tasks(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name).resolve()
        self.job = self.home / 'task'
        self.work = self.home / 'old job'
        for module in (runner, delivery):
            self.enterContext(patch.object(module, 'ROOT', self.home))
        self.device = 'S1'
        self.free = 500_000_000
        self.old = 'documents/Old - 01.mobi'
        self.keep = 'documents/Keep.mobi'
        self.store = {self.old: 88, self.keep: 48}
        self.operations = []
        self.backups = {}
        self.fail_backup = False
        self.enterContext(patch.object(delivery, 'reading_device', side_effect=self.usb))
        self.archive = dict(remove=[self.old], archive_only=True, device_id='S1')

    def usb(self, op, *args):
        self.operations.append(op)
        if op == 'inventory':
            return dict(device_id=self.device, book_count=len(self.store), free_bytes=self.free,
                        books=[dict(path=p, bytes=b, sidecar_bytes=0, area='documents',
                                    can_archive_remove=True) for p, b in self.store.items()])
        path = args[0]
        self.assertEqual(args[args.index('--device-id')+1], self.device)
        key = args[args.index('--backup-id')+1]
        if op == 'archive':
            if self.fail_backup:
                raise OSError('archive interrupted')
            self.backups[key] = path
        else:
            self.assertEqual(op, 'remove')
            self.assertIn('--apply', args)
            self.assertEqual(self.backups[key], path)
            del self.store[path]
        return dict(removed=op == 'remove', backup=str(self.home / 'recovery' / key))

    def command(self, *args):
        out = StringIO()
        with redirect_stdout(out):
            code = cli.main([*args, '--job', str(self.job), '--progress', 'off'])
        data = json.loads(out.getvalue())
        self.assertEqual(data['exit_code'], code)
        return data

    def test_absent_job_and_conflicting_options_fail_without_side_effects(self):
        for args, code in [(('status',), 'TASK_MISSING'), (('run', '--install'), 'INVALID_OPTIONS'),
                           (('run', '--no-upscale', '--engine', 'realcugan'), 'INVALID_OPTIONS'),
                           (('run', '--archive-only', '--remove', 'Old'), 'INVALID_OPTIONS')]:
            row = self.command(*args)
            self.assertNotEqual(row['exit_code'], 0)
            self.assertEqual(row['error']['code'], code)
        self.assertFalse(self.job.exists())
        self.assertFalse(self.operations)

    def test_device_failures_require_different_actions(self):
        for error, expected in [('Windows 检测到 0 台 USB Kindle，请连接一台并选择文件传输。', 'DEVICE_MISSING'),
                                ('Windows 检测到 2 台 USB Kindle，请连接一台并选择文件传输。', 'DEVICE_MULTIPLE')]:
            with patch.object(delivery, 'reading_device', side_effect=ValueError(error)):
                row = runner.execute(self.job, 'resume' if self.job.exists() else 'run',
                                     {} if self.job.exists() else self.archive, 'off')
            self.assertEqual(row['error']['code'], expected)
            self.assertEqual(row['exit_code'], 3)
        self.device = 'S2'
        self.assertEqual(self.command('resume')['error']['code'], 'DEVICE_CHANGED')
        self.assertNotIn('remove', self.operations)

    def test_missing_selection_is_not_a_success(self):
        self.archive['remove'] = ['documents/unknown.mobi']
        row = runner.execute(self.job, 'run', self.archive, 'off')
        self.assertEqual(row['error']['code'], 'BOOK_NOT_FOUND')
        self.assertEqual(row['next_action']['action'], 'select_exact_book')
        self.assertEqual(self.operations, ['inventory'])

    def test_scoped_archive_retry_and_replay_preserve_other_queue_items(self):
        self.fail_backup = True
        queued = dict(title='Other', status='waiting_for_device', books=[])
        write_json(self.home / 'reading/state.json', dict(finished=[queued], want=[]))
        row = runner.execute(self.job, 'run', self.archive, 'off')
        self.assertEqual(row['error']['code'], 'ARCHIVE_FAILED')
        self.assertIn(self.old, self.store)
        self.assertNotIn('remove', self.operations)
        self.fail_backup = False
        row = self.command('resume')
        self.assertEqual(row['state'], 'completed')
        self.assertTrue(row['usb_released'])
        self.assertEqual(self.store, {self.keep: 48})
        calls = self.operations.copy()
        self.assertEqual(self.command('resume')['state'], 'completed')
        self.assertEqual(calls, self.operations)
        self.assertEqual(read_json(self.home / 'reading/state.json')['finished'][0], queued)

    def test_tamper_does_not_expand_planned_scope(self):
        runner.execute(self.job, 'plan', self.archive, 'off')
        plan = read_json(self.job / 'task-plan.json')
        plan['options']['remove'].append(self.keep)
        write_json(self.job / 'task-plan.json', plan)
        self.assertEqual(self.command('resume')['error']['code'], 'PLAN_CONFLICT')
        self.assertFalse(self.operations)

    def test_parallel_completion_and_interrupted_status(self):
        self.job.mkdir()
        data = dict(state='running', task_id='mock', receipts={}, stage='native',
                    total=4, unit='章', done=0, usb_released=False)
        with Reporter(self.job, data, 'off') as report:
            finished = set()
            for number in (4, 1, 4, 3):
                stream_events(report, {'converted_chapter': number}, finished)
        self.assertEqual(data['done'], 3)
        self.assertEqual(snapshot(self.job)['error']['code'], 'INTERRUPTED')

    def test_swap_recovery_uses_receipts_and_does_not_repeat_usb_after_tag_failure(self):
        profile = dict(operation='add', series='New', chapters=[{}] * 9, upscale=False, crop=0)
        profile['source_hash'] = runner.checksum(profile)
        write_json(self.work / 'workflow.json', profile)
        books = [dict(series='New', file=f'{i}.mobi', bytes=30, native_chapters=[str(i)]) for i in range(9)]
        write_json(self.work / 'build-results.json', books)
        options = dict(from_job=str(self.work), format='native', install=True, tags=True,
                       device_id='S1', remove=[self.old])
        writes = []
        stages = []
        receipts = []

        def worker(work, action, report, extra=()):
            stages.append(action)
            if action == 'install':
                for book in books:
                    path = 'documents/KindleTool/New/' + book['file']
                    if path in self.store:
                        continue
                    if len(writes) == 5 and stages.count('install') == 1:
                        raise ValueError('Connect one Scribe in USB file-transfer mode.')
                    writes.append(path)
                    self.store[path] = book['bytes']
                    receipts.append(dict(kindle_path=path, bytes=book['bytes']))
                    report.advance(len(writes))
                write_json(work / 'device-results.json', receipts)
                write_json(work / 'queue-link.json', dict(state='paths_tracked', requests=[]))
            if action == 'tags':
                if stages.count('tags') == 1:
                    raise ValueError('尚未登录 secret_should_not_be_logged')
                write_json(work / 'tag-results.json', [dict(name='New', document_ids=list(range(9)),
                                                           account_member_count=10)])

        def verify(work, target):
            return dict(state='passed', source_hash=profile['source_hash'], pages=9, books=books)

        with patch.object(runner, 'invoke', worker), patch.object(runner, 'verify', verify):
            self.free = 100
            first = runner.execute(self.job, 'run', options, 'off')
            self.assertEqual(first['error']['code'], 'DEVICE_FULL')
            self.assertNotIn('install', stages)
            self.free = 500_000_000
            row = self.command('resume')
            self.assertEqual(row['error']['code'], 'DEVICE_MISSING')
            self.assertEqual(row['done'], 5)
            self.assertIn(self.old, self.store)
            row = self.command('resume')
            self.assertTrue(row['usb_released'])
            self.assertEqual(row['error']['code'], 'ACCOUNT_LOGIN')
            self.assertNotIn('secret_should_not_be_logged', json.dumps(row))
            self.assertNotIn(self.old, self.store)
            history = list(self.operations)
            row = self.command('resume')
            self.assertEqual(row['state'], 'completed')
            self.assertEqual(row['tags'][0]['submitted'], 9)
            self.assertEqual(row['tags'][0]['account_count'], 10)
            self.assertFalse(row['device_ui_verified'])
            self.assertEqual(history, self.operations)
            self.assertEqual(len(writes), 9)
            self.assertEqual(len(set(writes)), 9)
            self.assertEqual(stages.count('build'), 1)

    def test_inventory_drift_blocks_old_book_removal(self):
        with self.assertRaises(Problem) as cm:
            delivery.expect_changes(self.usb('inventory'), {'books': []}, [], [self.old])
        self.assertEqual(cm.exception.code, 'DEVICE_DIFF')

    def test_first_install_and_local_request_are_distinct(self):
        write_json(self.work / 'workflow.json', {'series': 'New'})
        paths = [{'kindle_path': 'documents/New.mobi'}]
        state = self.home / 'reading/state.json'
        with patch.object(workflow, 'ROOT', self.home):
            workflow.link_reading_request(self.work, paths, 'S1')
            self.assertEqual(read_json(state)['active_device_paths']['S1'], ['documents/New.mobi'])
            queue = read_json(state)
            queue['want'].append(dict(title='New', delivery='local_only', status='ready_local'))
            write_json(state, queue)
            workflow.link_reading_request(self.work, paths, 'S1')
            self.assertEqual(read_json(state)['want'][0]['status'], 'ready_local')
            self.assertEqual(read_json(self.work / 'queue-link.json')['state'], 'paths_tracked')

    def test_scoped_cleanup_ignores_unrelated_pending_backups(self):
        from kindletool.library.local_tags import archived_books
        archive = dict(path=self.old, status='removed', backup_id='unrelated')
        write_json(self.home / 'reading/state.json',
                   dict(finished=[dict(device_id='S1', books=[archive])]))
        registry = dict(books=[dict(file='Old - 01.mobi', id='OLD', collection_ids=['C'])])
        self.assertEqual(archived_books(self.home, registry, {'current'}), {})
        with self.assertRaises(FileNotFoundError):
            archived_books(self.home, registry, {'unrelated'})

    def test_status_remains_observable_during_run_and_second_writer_cannot_enter(self):
        from kindletool.tasks.progress import exclusive
        runner.execute(self.job, 'plan', self.archive, 'off')
        data = read_json(self.job / 'status.json')
        data.update(state='running', next_action=None)
        with exclusive(self.job / '.task.lock'):
            write_json(self.job / 'status.json', data)
            self.assertEqual(self.command('status')['state'], 'running')
            self.assertEqual(self.command('resume')['error']['code'], 'TASK_BUSY')
        self.assertFalse(self.operations)
        self.assertEqual(self.command('watch')['error']['code'], 'INTERRUPTED')
