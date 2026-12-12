"""Run the bundled CLI or the versioned installation selected by bootstrap."""

import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    configuration = Path(os.environ.get('KINDLETOOL_CONFIG',
        str(Path(os.environ.get('LOCALAPPDATA', Path.home() / '.config')) / 'KindleTool' / 'settings.json')))
    settings = json.loads(configuration.read_text(encoding='utf-8-sig')) if configuration.exists() else {}
    bundled = Path(__file__).resolve().parents[3]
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
