"""Exercise failures at CLI boundaries without a real library, network or reader."""
import errno
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from kindletool.tasks.errors import Problem, classify, enrich
from kindletool.tasks.runner import invoke

CLI = Path(__file__).resolve().parents[1] / 'skills/kindle-scribe/scripts/kindle.py'


class Feedback(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('KINDLETOOL_')}
        config = self.root / 'settings.json'
        config.write_text(json.dumps(dict(data_root=str(self.root), runtime_python=sys.executable)))
        self.env.update(KINDLETOOL_CONFIG=str(config), PYTHONUTF8='1')
        self.job = self.root / 'reading/jobs/local'
        self.input = self.root / 'inbox/样本'
        self.chapter = self.input / '第7话'
        self.chapter.mkdir(parents=True)

    def call(self, *command):
        proc = subprocess.run([sys.executable, CLI, *command], env=self.env, cwd=self.root,
                              capture_output=True, encoding='utf-8', timeout=60)
        body = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, body['exit_code'])
        return body, [json.loads(line) for line in proc.stderr.splitlines()]

    def create(self, *args):
        return self.call('task', 'run', '--job', self.job, '--input', self.input,
                         '--title', '星港', '--author', '林舟', '--no-upscale',
                         '--progress', 'events', *args)

    def test_pdf_budget_from_worker_to_agent_and_saved_status(self):
        for i in range(3):
            Image.new('L', (120, 200), 10 + i).save(self.chapter / f'{i}.png')
        result, events = self.create('--max-pages', '2')
        self.assertEqual(result['error']['code'], 'CHAPTER_TOO_LARGE')
        self.assertEqual(result['error']['stage'], 'pdf')
        self.assertEqual(result['next_action']['retry'], 'new_task')
        self.assertIn('第7话', result['reply'])
        self.assertIn('3 页', result['reply'])
        self.assertIn('2 页', result['reply'])
        self.assertEqual(events[-1]['reply'], result['reply'])
        self.assertEqual(events[-1]['error']['context']['limit'], 'pages')
        snapshot, _ = self.call('task', 'status', '--job', self.job)
        self.assertEqual(snapshot['reply'], result['reply'])
        self.assertFalse(list(self.root.rglob('*.pdf')))

    def test_bad_source_image_can_be_distinguished_from_missing_engine(self):
        (self.chapter / '1.png').write_bytes(b'broken')
        result, _ = self.create()
        self.assertEqual(result['error']['code'], 'PAGE_UNREADABLE', result)
        self.assertEqual(result['error']['category'], 'input')
        self.assertNotIn('Traceback', result['reply'])
        self.assertFalse(result['receipts'])

    def test_unreadable_selection_and_unknown_code(self):
        selection = self.root / 'selection.json'
        selection.write_text('[')
        result, _ = self.create('--selection', selection)
        self.assertEqual(result['error']['code'], 'SELECTION_INVALID')
        self.assertEqual(result['error']['context']['reason'], 'invalid_json')
        unknown, _ = self.call('task', 'explain', 'NOT_A_CODE')
        self.assertEqual(unknown['error']['code'], 'UNKNOWN_CODE')
        known, _ = self.call('task', 'explain', 'selection_invalid')
        self.assertEqual(known['exit_code'], 0)
        self.assertEqual(known['issue']['action'], result['next_action']['action'])

    def test_conflicting_flags_are_named_without_echoing_untrusted_arguments(self):
        result, _ = self.call('task', 'run', '--job', self.job, '--no-upscale', '--engine', 'realcugan')
        self.assertEqual(result['error']['context']['reason'], 'conflict')
        self.assertIn('--no-upscale', result['reply'])
        self.assertIn('--engine', result['reply'])
        result, _ = self.call('task', 'status', '--job', self.job, '私有目录/样本')
        self.assertNotIn('私有目录', result['reply'])
        self.assertFalse(self.job.exists())

    def test_damaged_last_check_is_blocked_without_contacting_a_source(self):
        report = self.root / 'reading/updates/library.json'
        report.parent.mkdir(parents=True)
        report.write_text('{"rows":[],"exit_code":0}')
        result, _ = self.call('updates', 'last')
        self.assertEqual(result['error']['code'], 'VERIFY_FAILED')
        self.assertEqual(result['next_action']['retry'], 'never')
        self.assertIn('library.json', result['reply'])

    def test_usb_readback_error_wins_over_generic_process_exit(self):
        process = MagicMock()
        process.__enter__.return_value = process
        process.poll.return_value = process.wait.return_value = 1
        process.stdout = ['ValueError: The book cover failed USB readback.',
                          json.dumps({'task_failure': {'code': 'DEVICE_IO'}})]
        with patch('kindletool.tasks.runner.subprocess.Popen', return_value=process):
            with self.assertRaises(Problem) as failure:
                invoke(self.job, 'install', SimpleNamespace(data={'device_id': 'synthetic'}))
        self.assertEqual(failure.exception.code, 'VERIFY_FAILED')
        self.assertEqual(failure.exception.context['reason'], 'readback')

    def test_space_shortfall_and_account_privacy(self):
        issue = Problem('DEVICE_FULL', required_bytes=200000000, free_bytes=270000000,
                        reserve_bytes=100000000)
        result = enrich(issue.outcome(), stage='inventory')
        self.assertEqual(result['error']['context']['shortfall_bytes'], 30000000)
        self.assertIn('28.6 MiB', result['reply'])
        local = classify(OSError(errno.ENOSPC, 'write failed'), 'pdf')
        self.assertEqual(local.code, 'DISK_FULL')
        secret = 'private-id-123'
        for stage in ('tags', 'cleanup', 'verify_tags'):
            problem = classify(TimeoutError('timeout ' + secret), stage)
            outcome = enrich(dict(problem.outcome(), usb_released=True), stage=stage)
            self.assertNotIn(secret, json.dumps(outcome))
            self.assertIn('本任务的 USB 步骤已结束', outcome['reply'])
            self.assertEqual(outcome['next_action']['retry'], 'after_fix')
