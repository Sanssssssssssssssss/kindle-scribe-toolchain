"""Exercise a moved library with no access to the original root or a device."""
from argparse import Namespace
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kindletool import paths
from kindletool.comics import workflow
from kindletool.comics.bundles import backup_rows, read_json, write_json
from kindletool.tasks import runner
from kindletool.tasks.errors import Problem
from kindletool.tasks.navigation import locate


class RelocatedJobs(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.old = Path(tmp.name).resolve() / 'former'
        self.home = self.old.parent / '新 书库'
        self.job = self.home / 'reading/jobs/sample'
        self.work = self.job / 'pipeline'
        self.source = self.home / 'inbox/星港'
        self.book = self.home / 'ready/星港/星港.mobi'
        self.enterContext(patch.object(paths, 'ROOT', self.home))
        self.enterContext(patch.object(paths, 'LIBRARY_ROOTS', (self.old,)))
        self.enterContext(patch.object(runner, 'ROOT', self.home))
        # Use a local one-page chapter without any provider, compiler or MTP dependency.
        page = self.source / '1.png'
        self.enterContext(patch.object(workflow, 'selected_chapters',
                                       side_effect=lambda src, *a, **k: [('第1话', [src / '1.png'])]))
        chapter = dict(number=1, label='第1话', files=[self.asset(page)])
        profile = dict(schema_version=1, operation='add', series='星港', authors=['林舟'],
                       profile='KS', direction='ltr', crop=0, upscale=False, max_pages=10,
                       max_bytes=2**20, input=self.prior(self.source), chapters=[chapter])
        self.fingerprint = runner.checksum(profile)
        write_json(self.work / 'workflow.json', dict(profile, source_hash=self.fingerprint))
        plan = dict(schema_version=1, task_id='sample', home=str(self.old), site=runner.SITE,
                    work=self.prior(self.work), options=dict(input=self.prior(self.source), format='native',
                                                             title='星港', author=['林舟']))
        write_json(self.job / 'task-plan.json', plan)
        write_json(self.job / 'status.json', dict(task_id='sample', plan_hash=runner.checksum(plan),
                   job=self.prior(self.job), pipeline_job=self.prior(self.work), source_hash=self.fingerprint,
                   state='planned', attempts=1, receipts={}, usb_released=False))

    def prior(self, path):
        return str(self.old / path.relative_to(self.home))

    def asset(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        data = path.name.encode()
        path.write_bytes(data)
        return dict(file=self.prior(path), sha256=sha256(data).hexdigest(), bytes=len(data))

    def native(self):
        package = self.asset(self.work / 'chapters/00001/output/chapter.epub')
        proof = read_json(self.work / 'workflow.json', raw=True)
        write_json(self.work / 'chapters/00001/conversion.json',
                   dict(inputs=proof['chapters'][0]['files'], source_hash=self.fingerprint,
                        sha256=package['sha256']))
        source = dict(path='local/00001/第1话', local_file=package['file'], area='local', sha256=package['sha256'])
        cover = self.asset(self.work / 'cover.jpg')
        book = dict(**self.asset(self.book), id='ID', series='星港', title='星港', authors=['林舟'],
                    number=1, verified=True, pages=1, cover=cover['file'], cover_sha256=cover['sha256'],
                    native_chapters=['第1话'], source_books=[source], source_paths=[source['path']])
        results = self.work / 'build-results.json'
        write_json(results, [book])
        write_json(self.work / 'build-complete.json', dict(books=1, source_files=1, source_hash=self.fingerprint,
                                                           results_sha256=workflow.digest(results)))
        return results

    def test_resume_reads_moved_assets_and_keeps_original_fingerprints(self):
        results = self.native()
        original = {f: f.read_bytes() for f in (results, self.work / 'workflow.json', self.job / 'task-plan.json')}
        profile = workflow.read_profile(self.work)
        cached = workflow.convert_chapter(self.work, profile, profile['chapters'][0])
        self.assertEqual(cached, self.work / 'chapters/00001/output/chapter.epub')
        with patch('kindletool.comics.verification.inspect', return_value=dict(id='ID', directions=['ltr'])):
            status = runner.execute(self.job, 'resume', {}, 'off')
        self.assertEqual(status['state'], 'completed', status.get('error'))
        self.assertEqual(status['source_hash'], self.fingerprint)
        result = locate(status, '话001', root=self.home)
        self.assertEqual(result['locations']['native']['file'], str(self.book))
        self.assertTrue(all(path.read_bytes() == body for path, body in original.items()))
        self.assertFalse(self.old.exists())

    def test_replay_compares_real_inputs_in_the_new_library(self):
        args = Namespace(input=self.source, job=self.work, title='星港', author=['林舟'], profile='KS',
                         max_pages=10, max_mib=1, direction='ltr', crop=0, upscale=False)
        with redirect_stdout(StringIO()):
            workflow.plan(args)
        (self.source / '1.png').write_bytes(b'other')
        with self.assertRaises(ValueError):
            workflow.plan(args)
        with self.assertRaises(ValueError):
            workflow.check_inputs(workflow.read_profile(self.work))

    def test_alias_equivalent_edits_cannot_hide_tampering(self):
        results = self.native()
        write_json(results, read_json(results))
        with self.assertRaisesRegex(ValueError, 'build receipt'):
            workflow.checked_build(self.work)
        profile = self.work / 'workflow.json'
        write_json(profile, read_json(profile))
        with self.assertRaisesRegex(ValueError, 'planned inputs'):
            workflow.read_profile(self.work)
        plan = self.job / 'task-plan.json'
        write_json(plan, read_json(plan))
        with self.assertRaisesRegex(Problem, 'PLAN_CONFLICT'):
            runner.execute(self.job, 'resume', {}, 'off')

    def test_backup_journal_skips_partial_tail_and_preserves_device_paths(self):
        row = dict(local_file=self.prior(self.book), path='documents/星港.mobi')
        path = self.job / 'backup-index.jsonl'
        path.write_text(json.dumps(row) + '\n{"unfinished":', encoding='utf-8')
        self.assertEqual(backup_rows(self.job), [dict(row, local_file=str(self.book))])
        self.assertEqual(backup_rows(self.job, raw=True), [row])
