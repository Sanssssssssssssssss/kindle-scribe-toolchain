"""Exercise the installed CLI with a moved library, stale commands and a missing drive."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from PIL import Image

CODE = Path(__file__).resolve().parents[1]
CLI = CODE / 'skills/kindle-scribe/scripts/kindle.py'


class ExternalStorage(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.old = self.base / 'origin'
        self.new = self.base / '移动 书库'
        self.config = self.base / 'settings.json'
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('KINDLETOOL_')}
        self.env.update(KINDLETOOL_CONFIG=str(self.config), PYTHONUTF8='1')
        self.config.write_text(json.dumps(dict(data_root=str(self.old), runtime_python=sys.executable,
                                               tools_root=str(self.base / 'tools'))))

    def invoke(self, *args, code=0, env=None):
        proc = subprocess.run([sys.executable, CLI, *args], env=env or self.env, cwd=self.base,
                              capture_output=True, encoding='utf-8', timeout=60)
        self.assertEqual(proc.returncode, code, proc.stderr[-500:] + proc.stdout[-500:])
        return json.loads(proc.stdout)

    def test_offline_wrong_volume_and_bootstrap_override(self):
        self.new.mkdir()
        self.invoke('library', 'storage', '--attach', self.new, '--init')
        config = self.config.read_bytes()
        other = self.base / 'another'
        self.new.rename(other)
        err = self.invoke('library', 'overview', code=5)
        self.assertEqual(err['error']['code'], 'LIBRARY_OFFLINE')
        self.assertFalse(self.new.exists())
        self.new.mkdir()
        marker = self.new / '.kindle-library-id'
        marker.write_text(str(uuid4()))
        for command in [('task', 'list'), ('library', 'storage', '--attach', self.new, '--init')]:
            err = self.invoke(*command, code=5)
            self.assertEqual(err['error']['code'], 'LIBRARY_MISMATCH')
        self.assertEqual(list(self.new.iterdir()), [marker])
        override = dict(self.env, KINDLETOOL_HOME=str(self.base / 'temporary'))
        err = self.invoke('library', 'storage', '--attach', other, code=5, env=override)
        self.assertEqual(err['error']['code'], 'LIBRARY_CONFIG')
        result = subprocess.run([sys.executable, CODE / 'scripts/bootstrap.py', '--features', ''],
                                cwd=self.base, env=override, capture_output=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.base / 'tools').exists())
        self.assertEqual(config, self.config.read_bytes())
        self.invoke('library', 'storage', '--attach', other)
        check = self.invoke('doctor', '--require', 'storage')['storage']
        self.assertTrue(check['protected'])
        self.assertEqual(Path(check['data_root']), other)
        self.assertEqual(Path(check['tools_root']), self.base / 'tools')

    def test_relocate_real_pdf_with_original_inputs_and_resume(self):
        source = self.old / 'inbox/星港'
        folder = source / '第1话'
        folder.mkdir(parents=True)
        Image.new('L', (200, 300), 80).save(folder / '1.png')
        relative = Path('reading/jobs/sample')
        job = self.old / relative
        self.invoke('task', 'run', '--input', source, '--job', job, '--title', '星港',
                    '--author', '林舟', '--no-upscale', '--json')
        plans = {path: (job / path).read_bytes() for path in ('task-plan.json', 'pipeline/workflow.json')}
        self.old.rename(self.new)
        self.invoke('library', 'storage', '--attach', self.new, '--init')
        outcome = self.invoke('task', 'resume', '--job', job)
        self.assertEqual(outcome['state'], 'completed')
        self.assertEqual(Path(outcome['job']), self.new / relative)
        proof = self.invoke('manga', 'pipeline', 'verify', '--target', 'pdf', '--job', job / 'pipeline')
        self.assertEqual(proof['state'], 'passed')
        # A fresh host has no alias history and never has to mount the old drive.
        self.config.write_text(json.dumps(dict(runtime_python=sys.executable)))
        self.invoke('library', 'storage', '--attach', self.new, '--previous-root', self.old)
        result = self.invoke('task', 'locate', '--job', self.new / relative, '--chapter', '第1话')
        file = Path(result['locations']['pdf']['file'])
        self.assertTrue(file.is_relative_to(self.new) and file.is_file())
        shelf = self.invoke('library', 'overview', '--details')
        page = Path(shelf['series'][0]['reading_pages'][0]['path'])
        self.assertIn(file.as_uri() + '#page=1', page.read_text(encoding='utf-8'))
        self.assertFalse(self.old.exists())
        for path, original in plans.items():
            self.assertEqual((self.new / relative / path).read_bytes(), original)
