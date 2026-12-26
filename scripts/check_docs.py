"""Check local Markdown, HTML links and section anchors from a checkout or its ZIP."""

from html import unescape
from html.parser import HTMLParser
from pathlib import Path, PureWindowsPath
import posixpath
import re
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SWITCHES = {'README.md': 'README.en.md', 'README.en.md': 'README.md'}
TOP_LEVEL = (*SWITCHES, 'CONTRIBUTING.md', 'CHANGELOG.md', 'AGENTS.md', 'THIRD_PARTY_NOTICES.md')
LINK = re.compile(r'(?:\]\(\s*|^ {0,3}\[[^\]]+\]:\s*)(?:<([^>]+)>|((?:[^\s()]|\([^()]*\))+))')
FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})')
CODE = re.compile(r'(`+).*?\1')


class Document(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.links = []
        self.anchors = set()
        fence = None
        for number, line in enumerate(text.splitlines(), 1):
            mark = FENCE.match(line)
            if mark:
                if not fence:
                    fence = mark[1]
                elif mark[1].startswith(fence) and not line[mark.end():].strip():
                    fence = None
                self.feed('\n')
                continue
            if fence or (line.startswith('    ') and not self.rawdata):
                self.feed('\n')
                continue
            heading = re.match(r'^ {0,3}#{1,6}\s+(.+)', line)
            if heading:
                content = re.sub(r'<[^>]+>|\s+#+$', '', heading[1].strip())
                content = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', content)
                slug = re.sub(r'[^\w -]', '', unescape(content).lower()).replace(' ', '-')
                anchor = slug
                n = 1
                while anchor in self.anchors:
                    anchor = f'{slug}-{n}'
                    n += 1
                self.anchors.add(anchor)
            clean = CODE.sub('', line)
            for match in LINK.finditer(clean):
                self.links.append((number, unescape(match[1] or match[2])))
            self.feed(clean + '\n')
        self.close()

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if not value:
                continue
            if key == 'id' or (tag == 'a' and key == 'name'):
                self.anchors.add(value)
            if (tag, key) in {('a', 'href'), ('img', 'src')}:
                self.links.append((self.getpos()[0], value))


def check(root):
    root = root.resolve()
    files = [root / name for name in TOP_LEVEL]
    files.extend(path for folder in ('docs', 'skills') for path in (root / folder).rglob('*.md'))
    docs = {path.relative_to(root).as_posix(): Document(path.read_text(encoding='utf-8-sig'))
            for path in files if path.is_file()}
    errors = [f'{name}: missing document' for name in TOP_LEVEL if name not in docs]
    for name, doc in docs.items():
        targets = set()
        for line, url in doc.links:
            default = f'{name}:{line}: {url}'
            try:
                parts = urlsplit(url)
            except ValueError:
                errors.append(f'{default} (malformed URL)')
                continue
            if parts.scheme in ('https', 'http', 'mailto'):
                continue
            path = unquote(parts.path)
            if parts.scheme or parts.netloc or PureWindowsPath(path).anchor or '\\' in path:
                errors.append(f'{default} (use a relative path with forward slashes)')
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(name), path)) if path else name
            file = root / target
            if not file.resolve().is_relative_to(root) or not file.exists():
                errors.append(f'{default} (missing or outside repository)')
                continue
            # Windows may resolve a path whose case will break on GitHub.
            current = root
            for component in Path(target).parts:
                if component not in {entry.name for entry in current.iterdir()}:
                    errors.append(f'{default} (incorrect path case)')
                    break
                current /= component
            targets.add(target)
            if (parts.fragment and target.endswith('.md')
                    and (target not in docs or unquote(parts.fragment) not in docs[target].anchors)):
                errors.append(f'{default} (missing heading or anchor)')
        if name in SWITCHES and SWITCHES[name] not in targets:
            errors.append(f'{name}: missing language link to {SWITCHES[name]}')
    return errors


if __name__ == '__main__':
    issues = check(ROOT)
    if issues:
        print('\n'.join(issues), file=sys.stderr)
        sys.exit(1)
    print('Local documentation links, anchors and README language switches passed.')
