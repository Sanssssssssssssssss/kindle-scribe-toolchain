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
        self.assertEqual(err['error']['context']['reason'], 'missing_root')
        check = self.invoke('doctor', '--require', 'storage', code=1)
        self.assertEqual(check['exit_code'], 1)
        self.assertEqual(check['error']['code'], 'LIBRARY_OFFLINE')
        self.assertIn('library_available', check['missing'])
        text = subprocess.run([sys.executable, CLI, 'task', 'list', '--text'], env=self.env, cwd=self.base,
                              capture_output=True, encoding='utf-8', timeout=15)
        self.assertEqual(text.returncode, 5)
        self.assertEqual(text.stdout.strip(), err['reply'])
        self.assertIn('书库', text.stdout)
        self.assertFalse(self.new.exists())
        self.new.mkdir()
        marker = self.new / '.kindle-library-id'
        check = self.invoke('library', 'storage', '--attach', self.new, '--init', code=5)
        self.assertEqual(check['error']['context']['reason'], 'marker_missing')
        self.assertFalse(marker.exists())
        marker.write_bytes(b'\xff')
        check = self.invoke('library', 'storage', '--attach', self.new, '--init', code=5)
        self.assertEqual(check['error']['context']['reason'], 'marker_invalid')
        self.assertEqual(marker.read_bytes(), b'\xff')
        wrong_id = str(uuid4())
        marker.write_text(wrong_id)
        for command in [('task', 'list'), ('library', 'storage', '--attach', self.new, '--init')]:
            err = self.invoke(*command, code=5)
            self.assertEqual(err['error']['code'], 'LIBRARY_MISMATCH')
            self.assertEqual(err['error']['context']['reason'], 'wrong_library')
            self.assertNotIn(wrong_id, json.dumps(err))
            self.assertNotIn(json.loads(config)['library_id'], json.dumps(err))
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

    def test_storage_usage_and_broken_settings_never_replace_the_configuration(self):
        broken = self.invoke('library', 'storage', '--attach', code=2)
        self.assertEqual(broken['error']['context']['reason'], 'invalid_arguments')
        self.new.mkdir()
        self.config.write_bytes(b'{"data_root":')
        for script in (CLI, CODE / 'kindle.py'):
            p = subprocess.run([sys.executable, script, 'library', 'storage', '--attach', self.new, '--init'],
                               env=self.env, cwd=self.base, encoding='utf-8', capture_output=True, timeout=15)
            self.assertEqual(p.returncode, 5)
            self.assertEqual(p.stderr, '')
            self.assertEqual(json.loads(p.stdout)['error']['context']['reason'], 'invalid_config')
        self.assertEqual(self.config.read_bytes(), b'{"data_root":')
        self.assertFalse(list(self.new.iterdir()))
        self.config.write_text('{"data_root":null}')
        broken = self.invoke('library', 'storage', '--attach', self.new, '--init', code=5)
        self.assertEqual(broken['error']['context']['reason'], 'invalid_config')
        self.assertFalse(list(self.new.iterdir()))

    def test_doctor_exposes_fallback_before_a_write_to_the_wrong_library(self):
        self.old.mkdir()
        result = self.invoke('doctor', '--require', 'storage')
        self.assertTrue(result['configuration_loaded'])
        self.assertEqual(result['data_root_source'], 'settings')
        env = dict(self.env, KINDLETOOL_CONFIG=str(self.base / 'missing.json'))
        result = self.invoke('doctor', '--require', 'storage', env=env)
        self.assertFalse(result['configuration_loaded'])
        self.assertEqual(result['data_root_source'], 'project')
        self.assertIn('KINDLETOOL_CONFIG', result['reply'])
        self.assertFalse((self.base / 'missing.json').exists())

    def test_doctor_distinguishes_runtime_from_missing_native_components(self):
        self.old.mkdir()
        bare = subprocess.run([sys.executable, '-S', CODE / 'kindle.py', 'doctor', '--require', 'desktop'],
                              cwd=self.base, env=self.env, encoding='utf-8', capture_output=True, timeout=15)
        self.assertEqual(bare.returncode, 1, bare.stderr)
        result = json.loads(bare.stdout)
        self.assertEqual(result['next_action']['action'], 'check_runtime')
        self.assertIn('pdf_reader', result['error']['context']['missing'])
        self.assertEqual(self.invoke('doctor', '--require', 'desktop')['missing'], [])
        native = self.invoke('doctor', '--require', 'native', code=1)
        self.assertEqual(native['exit_code'], 1)
        self.assertEqual(native['error']['code'], 'DEPENDENCY_MISSING')
        self.assertEqual(native['error']['context']['capability'], 'native')
        self.assertIn('kindlegen', native['missing'])
        self.assertIn('--kindlegen', native['next_action']['message'])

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
