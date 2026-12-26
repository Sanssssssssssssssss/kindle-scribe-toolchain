"""Compare public task responses, persisted progress and live notifications."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kindletool.tasks import cli
from kindletool.tasks.errors import Problem
from kindletool.tasks.progress import Reporter


class TaskReplies(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.job = root / 'example'
        self.job.mkdir()
        (self.job / 'task-plan.json').write_text('{}')
        self.status = self.job / 'status.json'
        self.enterContext(patch('kindletool.library.storage.check', return_value=None))

    def run_cli(self, *args):
        out = StringIO()
        with redirect_stdout(out):
            code = cli.main(list(args))
        if '--text' in args:
            return out.getvalue()
        result = json.loads(out.getvalue())
        self.assertEqual(code, result['exit_code'])
        return result

    def test_one_failed_transfer_across_channels_and_recovery(self):
        diagnostic = 'PRIVATE_TRACE <script>unsafe()</script>'
        data = dict(task_id='task', job=str(self.job), state='running', exit_code=0, receipts={})
        events = StringIO()
        with redirect_stderr(events), Reporter(self.job, data, 'events') as report:
            report.stage('usb', 3, '册')
            report.advance(1)
            report.emit(**Problem('DEVICE_IO', diagnostic).outcome())
        event = json.loads(events.getvalue().splitlines()[-1])
        record = self.run_cli('status', '--job', str(self.job))
        terminal = self.run_cli('status', '--job', str(self.job), '--text')
        page = (self.job / 'progress.html').read_text(encoding='utf-8')
        self.assertEqual((event['done'], event['total'], event['error']['stage']), (1, 3, 'usb'))
        self.assertEqual(event['reply'], record['reply'])
        self.assertEqual(event['next_action']['owner'], 'user')
        self.assertEqual(event['next_action']['retry'], 'after_fix')
        for view in (terminal, page, event['reply']):
            self.assertIn(record['error']['message'], view)
            self.assertEqual(view.count(record['next_action']['message']), 1)
        self.assertNotIn('PRIVATE_TRACE', page + terminal + events.getvalue())
        with Reporter(self.job, data, 'off') as report:
            report.stage('done', state='completed', exit_code=0, next_action=None, error=None)
        restored = self.run_cli('status', '--job', str(self.job))
        self.assertNotIn(record['error']['message'], restored['reply'])
        self.assertNotIn('DEVICE_IO', (self.job / 'progress.html').read_text(encoding='utf-8'))

    def test_interrupted_legacy_job_and_broken_neighbor(self):
        original = json.dumps(dict(state='running', stage='pdf', seq=5, job=str(self.job),
                                   title='星港', receipts={}, reply='still working'))
        self.status.write_text(original)
        bad = self.job.parent / 'broken'
        bad.mkdir()
        (bad / 'task-plan.json').write_text('{}')
        (bad / 'status.json').write_text('{"state":')
        result = self.run_cli('list', '--root', str(self.job.parent))
        jobs = {row['error']['code']: row for row in result['tasks']}
        self.assertEqual(set(jobs), {'INTERRUPTED', 'TASK_RECORD_INVALID'})
        interrupted = self.run_cli('watch', '--job', str(self.job), '--progress', 'off')
        self.assertEqual(interrupted['reply'], jobs['INTERRUPTED']['reply'])
        self.assertNotIn('still working', interrupted['reply'])
        self.assertEqual(interrupted['next_action']['retry'], 'resume')
        self.assertEqual(self.status.read_text(), original)
