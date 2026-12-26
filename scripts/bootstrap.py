"""Install pinned optional tools in the selected data directory without touching books."""

import argparse
from hashlib import file_digest
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request
from uuid import uuid4
import venv
from zipfile import ZipFile

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
from kindletool.paths import CONFIG, ROOT, TOOLS, settings


def run(command, log, cwd=None):
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('a', encoding='utf-8') as output:
        result = subprocess.run([str(value) for value in command], cwd=cwd, stdout=output,
                                stderr=subprocess.STDOUT,
                                env={**os.environ, 'PIP_CACHE_DIR':str(log.parent.parent/'downloads/pip'),
                                     'GIT_TERMINAL_PROMPT':'0', 'GCM_INTERACTIVE':'never'},
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    if result.returncode:
        raise ValueError('Dependency setup failed; see ' + str(log))


def python_at(directory):
    return directory / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def ensure_python(directory, requirements, logs):
    executable = python_at(directory)
    if not executable.exists():
        venv.EnvBuilder(with_pip=True).create(directory)
    # Check installed distributions before invoking pip, including environments without pip.
    constraints = [line for filename in requirements for line in filename.read_text().splitlines()
                   if line.strip() and not line.startswith('#')]
    check = ('import importlib.metadata as m,json; print(json.dumps({'
             'r.split("==")[0]:m.version(r.split("==")[0]) for r in ' + repr(constraints) + '}))')
    probe = subprocess.run([str(executable), '-c', check], capture_output=True, text=True)
    installed = json.loads(probe.stdout) if probe.returncode == 0 else {}
    if all(installed.get(row.split('==')[0]) == row.split('==')[1] for row in constraints):
        return executable
    run([executable, '-m', 'ensurepip', '--upgrade'], logs / (directory.name + '-pip.log'))
    command = [executable, '-m', 'pip', 'install', '--disable-pip-version-check', '--only-binary=:all:']
    for path in requirements:
        command.extend(('-r', path))
    run(command, logs / (directory.name + '-requirements.log'))
    return executable


def install_repository(row, tools, logs, reuse):
    target = (tools / row['name']).resolve()
    if not target.is_relative_to(tools.resolve()):
        raise ValueError('A dependency path escapes the tool directory.')
    if target.exists():
        if not (target / '.git').is_dir():
            if not reuse:
                raise ValueError('Preserving an existing source directory; use --reuse-existing: ' + str(target))
            return {'name': row['name'], 'state': 'existing_directory_retained', 'expected_ref': row['ref']}
        actual = subprocess.check_output(['git', '-C', str(target), 'rev-parse', 'HEAD'], text=True).strip()
        if actual != row['ref']:
            raise ValueError('Preserving a dependency checkout at another commit: ' + str(target))
    else:
        staging = target.with_name(target.name + '.' + uuid4().hex + '.partial')
        if not staging.resolve().is_relative_to(tools.resolve()):
            raise ValueError('The dependency staging directory escapes the tool directory.')
        run(['git', 'clone', '--no-checkout', '--filter=blob:none', row['repository'], staging], logs / (row['name'] + '.log'))
        run(['git', '-C', staging, 'checkout', '--detach', row['ref']], logs / (row['name'] + '.log'))
        staging.rename(target)
    if row.get('patch'):
        patch = CODE / row['patch']
        check = subprocess.run(['git', '-C', str(target), 'apply', '--check', str(patch)], capture_output=True)
        if check.returncode == 0:
            run(['git', '-C', target, 'apply', patch], logs / (row['name'] + '-patch.log'))
        else:
            reverse = subprocess.run(['git', '-C', str(target), 'apply', '--reverse', '--check', str(patch)], capture_output=True)
            if reverse.returncode:
                raise ValueError('The existing offline-loader patch differs from the pinned patch.')
    return {'name': row['name'], 'state': 'pinned', 'ref': row['ref']}


def download_verified(url, expected, target):
    if not target.exists():
        partial = target.with_suffix('.partial')
        request = urllib.request.Request(url, headers={'User-Agent': 'KindleTool/2.0'})
        with urllib.request.urlopen(request, timeout=60) as source, partial.open('wb') as destination:
            shutil.copyfileobj(source, destination)
        with partial.open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != expected:
                raise ValueError('Downloaded dependency failed its pinned SHA-256 check.')
        partial.replace(target)
    with target.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != expected:
            raise ValueError('A cached dependency differs from the lock file.')


def install_archive(row, tools):
    from kindletool.comics.workflow import extract_archive
    cache = tools / 'downloads'
    cache.mkdir(exist_ok=True)
    archive = cache / (row['name'] + '-' + row['sha256'][:16] + '.' + row.get('format', 'zip'))
    download_verified(row['url'], row['sha256'], archive)
    destination = tools / row['name']
    if not destination.exists():
        if row.get('format') == '7z':
            decoder = cache / ('7zr-' + row['extractor']['sha256'][:16] + '.exe')
            download_verified(row['extractor']['url'], row['extractor']['sha256'], decoder)
            extracted = cache / ('7zip-' + row['sha256'][:16] + '-extracted')
            if not extracted.resolve().is_relative_to(tools.resolve()):
                raise ValueError('The extraction directory escapes the tool directory.')
            run([decoder, 'x', archive, '-o' + str(extracted), '-y'], tools / 'setup-logs/7zip.log')
            destination.mkdir()
            shutil.copyfile(extracted / 'x64/7za.exe', destination / '7z.exe')
            shutil.copyfile(extracted / 'x64/7za.dll', destination / '7za.dll')
            for name in ('License.txt', 'readme.txt'):
                if (extracted / name).is_file():
                    shutil.copyfile(extracted / name, destination / name)
        else:
            extract_archive(archive, destination)
    return {'name': row['name'], 'state': 'verified_archive', 'sha256': row['sha256']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-root', type=Path, default=ROOT)
    parser.add_argument('--tools-root', type=Path)
    parser.add_argument('--features', default='comics,upscale,desktop')
    parser.add_argument('--kindlegen', type=Path, help='An existing, separately installed KindleGen executable')
    parser.add_argument('--site', choices=('uk', 'us', 'jp'))
    parser.add_argument('--reuse-existing', action='store_true')
    parser.add_argument('--install-skill', action='store_true')
    args = parser.parse_args()
    if os.name != 'nt' or sys.version_info < (3, 13):
        parser.error('This release supports Windows and Python 3.13 or later.')
    features = {value.strip() for value in args.features.split(',') if value.strip()}
    if features - {'comics', 'account', 'upscale', 'realcugan', 'realesrgan', 'legacy', 'kc', 'desktop'}:
        parser.error('Unknown dependency feature.')
    data = args.data_root.expanduser().resolve()
    from kindletool.library.storage import check
    def check_config():
        config = settings()
        if config.get('library_id') is not None and (
                data != ROOT or Path(config['data_root']).resolve() != data or check()):
            parser.error('Check the attached library with kindle.py library storage before updating this installation.')
        return config

    check_config()
    override = args.tools_root or os.environ.get('KINDLETOOL_TOOLS')
    tools = Path(override).expanduser().resolve() if override else (TOOLS if data == ROOT else data / '.tools')
    tools.mkdir(parents=True, exist_ok=True)
    logs = tools / 'setup-logs'
    lock = json.loads((CODE / 'dependencies.lock.json').read_text(encoding='utf-8'))
    receipts = []
    print('Preparing the isolated command runtime...', flush=True)
    requirements = [CODE / 'requirements/runtime.txt']
    if 'desktop' in features:
        requirements.append(CODE / 'requirements/desktop.txt')
    if 'account' in features:
        requirements.append(CODE / 'requirements/account.txt')
    runtime = ensure_python(tools / 'runtime', requirements, logs)
    for row in lock['repositories']:
        if row['feature'] in features:
            print('Preparing ' + row['name'] + '...', flush=True)
            receipts.append(install_repository(row, tools, logs, args.reuse_existing))
    if 'comics' in features:
        print('Checking the KCC runtime...', flush=True)
        ensure_python(tools / 'kcc-env', [CODE / 'requirements/comics.txt'], logs)
    if 'legacy' in features:
        ensure_python(tools / 'manga-loader-skill/.runtime/python-venv',
                      [CODE / 'requirements/runtime.txt'], logs)
    for row in lock['archives']:
        if row['feature'] in features:
            print('Checking ' + row['name'] + ' archive...', flush=True)
            receipts.append(install_archive(row, tools))
    configuration = check_config()
    configuration.update(data_root=str(data), tools_root=str(tools), code_root=str(CODE), runtime_python=str(runtime))
    if args.site:
        configuration['amazon_site'] = args.site
    if args.kindlegen:
        configuration['kindlegen'] = str(args.kindlegen.resolve(strict=True))
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    temporary = CONFIG.with_name(CONFIG.name + '.partial')
    temporary.write_text(json.dumps(configuration, indent=2) + '\n', encoding='utf-8')
    temporary.replace(CONFIG)
    preferences = data / 'catalog' / 'reading-preferences.json'
    if not preferences.exists():
        preferences.parent.mkdir(parents=True, exist_ok=True)
        preferences.write_text(json.dumps({'next_page_swipe':'left', 'page_progression':'ltr',
                                           'page_order':'original'}, indent=2) + '\n', encoding='utf-8')
    if args.install_skill:
        destination = Path.home() / '.codex' / 'skills' / 'kindle-scribe'
        if destination.exists():
            backup = tools / 'skill-backups' / uuid4().hex
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(destination, backup)
        shutil.copytree(CODE / 'skills/kindle-scribe', destination, dirs_exist_ok=True)
    (tools / 'setup-receipt.json').write_text(json.dumps({'features':sorted(features), 'dependencies':receipts}, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'state':'installed', 'data_root':str(data), 'features':sorted(features),
                      'skill_installed':args.install_skill, 'books_modified':False}))


if __name__ == '__main__':
    main()
