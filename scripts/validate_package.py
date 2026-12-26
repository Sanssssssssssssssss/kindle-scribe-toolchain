"""Validate plugin identity, skills, dependency pins, and release file boundaries."""

import argparse
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kindletool.paths import VERSION

FORBIDDEN_DIRS = {'.git', '.tools', '.preview', '.playwright-cli', '__pycache__',
                  'catalog', 'inbox', 'library', 'ready', 'reading', 'recovery'}
FORBIDDEN_SUFFIXES = {'.exe', '.dll', '.epub', '.mobi', '.azw', '.azw3', '.kfx', '.cbz',
                      '.cbr', '.7z', '.zip', '.pdf', '.db', '.sqlite', '.sqlite3', '.pem', '.key', '.pyc'}
SECRET_PATTERNS = [re.compile(r'gh[pousr]_[A-Za-z0-9]{24,}'),
                   re.compile(r'github_pat_[A-Za-z0-9_]{40,}'),
                   re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----')]

# Only the reviewed README illustration may bypass the text and credential checks.
README_ART = 'docs/assets/scribe.webp'
README_ART_SHA256 = '78935de8c7be5be7c405a7a557c4a63e56098c24cf77843365b403c925d86cb4'


def validate_member(name, data):
    path = PurePosixPath(name)
    blocked = {part.casefold() for part in path.parts} & FORBIDDEN_DIRS
    if path.parent == PurePosixPath('kindletool/library') and path.suffix in {'.py', '.js'}:
        blocked.discard('library')
    if (path.is_absolute() or '..' in path.parts or blocked
            or path.parts[0] == 'plugins'
            or path.suffix.lower() in FORBIDDEN_SUFFIXES or len(data) > 2 * 1024**2):
        raise ValueError('Runtime or unsupported file in release: ' + name)
    if name == README_ART:
        if sha256(data).hexdigest() != README_ART_SHA256:
            raise ValueError('Review the new README artwork and update its pinned SHA-256.')
        return
    text = data.decode('utf-8-sig')
    if any(pattern.search(text) for pattern in SECRET_PATTERNS):
        raise ValueError('Potential credential material in release: ' + name)
    if re.search(r'[A-Z]:[\\/]+Users[\\/]+(?!Public\b|Default\b)[^\\/\s"\']+', text, re.I):
        raise ValueError('A personal Windows profile path appears in: ' + name)


def validate(root=ROOT):
    import yaml
    for entry in ('kindle.py', 'kindletool/paths.py', 'kindletool/comics/workflow.py',
                  'kindletool/library/reading.py', 'kindletool/device/transfer.py',
                  'skills/kindle-scribe/scripts/kindle.py', 'scripts/bootstrap.py',
                  'kindletool/tasks/cli.py', 'kindletool/tasks/runner.py', 'kindletool/tasks/errors.py', 'kindletool/tasks/issues.py',
                  'kindletool/tasks/delivery.py', 'kindletool/tasks/progress.py', 'kindletool/tasks/view.py',
                  'kindletool/library/coverage.py', 'kindletool/library/updates.py',
                  'kindletool/comics/epub.py', 'kindletool/library/audit.py', 'kindletool/library/protect.py',
                  'kindletool/library/index.py', 'kindletool/library/calibre_index.py', 'kindletool/library/index_view.py',
                  'kindletool/library/organize.py', 'scripts/smoke_calibre.py', 'scripts/benchmark_library.py',
                  'kindletool/library/update_view.py', 'scripts/check_updates.cmd',
                  'kindletool/library/overview.py', 'kindletool/library/shelf_view.py', 'kindletool/library/storage.py',
                  'kindletool/tasks/editions.py', 'kindletool/tasks/navigation.py', 'scripts/library.cmd', 'scripts/check_docs.py',
                  'docs/guide.md', 'docs/guide.en.md', 'CONTRIBUTING.md',
                  'scripts/accept.py', 'requirements/desktop.txt'):
        if not (root / entry).is_file():
            raise ValueError('Plugin entry or dependency is missing: ' + entry)
    role = tomllib.loads((root / '.codex/agents/kindle-reviewer.toml').read_text(encoding='utf-8'))
    if role.get('name') != 'kindle_reviewer' or not all(
            isinstance(role.get(key), str) and role[key].strip() for key in ('description', 'developer_instructions')):
        raise ValueError('Missing or incomplete Kindle reviewer role.')
    portable = json.loads((root / 'plugin.json').read_text(encoding='utf-8'))
    compatibility = json.loads((root / '.codex-plugin/plugin.json').read_text(encoding='utf-8'))
    if portable.get('$schema') != 'https://agent-plugins.org/schemas/1.0.0/plugin.schema.json':
        raise ValueError('The portable plugin schema is missing.')
    if not all(manifest['name'] == 'kindle-scribe' and manifest['version'] == VERSION
               and manifest.get('description') for manifest in (portable, compatibility)):
        raise ValueError('Code and plugin versions or identities differ.')
    marketplace = json.loads((root / '.agents/plugins/marketplace.json').read_text(encoding='utf-8'))
    matches = [row for row in marketplace['plugins'] if row['name'] == portable['name']]
    if len(matches) != 1 or (root / matches[0]['source']['path']).resolve() != root.resolve():
        raise ValueError('The marketplace must point at the self-contained plugin root.')
    skill = root / 'skills/kindle-scribe/SKILL.md'
    text = skill.read_text(encoding='utf-8')
    header = re.match(r'^---\r?\n(.*?)\r?\n---', text, re.S)
    fields = yaml.safe_load(header[1]) if header else {}
    if fields.get('name') != portable['name'] or not fields.get('description'):
        raise ValueError('Skill frontmatter is incomplete.')
    for target in re.findall(r'\]\((references/[^)#]+)', text):
        if not (skill.parent / target).is_file():
            raise ValueError('A skill reference is missing: ' + target)
    lock = json.loads((root / 'dependencies.lock.json').read_text(encoding='utf-8'))
    if any(not re.fullmatch('[a-f0-9]{40}', row['ref']) for row in lock['repositories']):
        raise ValueError('An upstream repository is not pinned to a commit.')
    if any(not re.fullmatch('[a-f0-9]{64}', row['sha256']) for row in lock['archives']):
        raise ValueError('An archive is missing its pinned digest.')
    if any(not re.fullmatch('[a-f0-9]{64}', row['extractor']['sha256'])
           for row in lock['archives'] if row.get('format') == '7z'):
        raise ValueError('An archive decoder is missing its pinned digest.')
    return {'version': VERSION, 'skill': fields['name'], 'pinned_repositories':len(lock['repositories']),
            'pinned_archives':len(lock['archives']), 'plugin_self_contained':True}


if __name__ == '__main__':
    print(json.dumps(validate(), ensure_ascii=False, indent=2))
