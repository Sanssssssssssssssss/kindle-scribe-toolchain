"""Run the bundled CLI or the versioned installation selected by bootstrap."""

import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    configuration = Path(os.environ.get('KINDLETOOL_CONFIG',
        str(Path(os.environ.get('LOCALAPPDATA', Path.home() / '.config')) / 'KindleTool' / 'settings.json')))
    bundled = Path(__file__).resolve().parents[3]
    try:
        settings = json.loads(configuration.read_text(encoding='utf-8-sig')) if configuration.exists() else {}
        if not isinstance(settings, dict) or any(not isinstance(settings[k], str)
                                                for k in ('code_root', 'runtime_python') if k in settings):
            raise ValueError('Invalid settings')
    except (OSError, ValueError):
        if not sys.stdout.isatty():
            sys.stdout.reconfigure(encoding='utf-8')
        if (bundled / 'kindletool/library/storage.py').is_file():
            sys.path.insert(0, str(bundled))
            from kindletool.library import storage
            return storage.emit(storage.problem('invalid_config'), sys.argv[1:])
        # A standalone skill cannot locate its installation from damaged settings.
        message = '无法读取工具配置。请检查 settings.json 的权限和格式，必要时从备份恢复。'
        if sys.argv[1:2] == ['task'] and '--text' in sys.argv:
            print(message)
        else:
            print(json.dumps(dict(schema_version=1, state='blocked', exit_code=5, reply=message,
                                  error=dict(code='LIBRARY_CONFIG', message=message, detail=message, retryable=False,
                                             stage='storage', category='storage', context=dict(reason='invalid_config')),
                                  next_action=dict(owner='user', action='check_library', retry='after_fix', message=message))))
        return 5
    code = Path(os.environ.get('KINDLETOOL_CODE_ROOT') or
                (bundled if (bundled / 'kindle.py').is_file() else settings.get('code_root', bundled)))
    entry = code / 'kindle.py'
    if not entry.is_file():
        raise SystemExit('Install the code repository and run scripts/bootstrap.py; see references/setup.md.')
    runtime = Path(settings.get('runtime_python', sys.executable))
    if not runtime.is_file():
        runtime = Path(sys.executable)
    return subprocess.call([str(runtime), str(entry), *sys.argv[1:]],
                           env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})


if __name__ == '__main__':
    raise SystemExit(main())
