"""Compare full build, warm reuse and single-book additions with generated local books."""
import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from urllib.parse import urljoin
import re

CLI = Path(__file__).resolve().parents[1] / 'skills/kindle-scribe/scripts/kindle.py'


def measure(root, count, additions):
    config = root / 'settings.json'
    config.write_text(json.dumps(dict(data_root=str(root), runtime_python=sys.executable)), encoding='utf-8')
    env = {k: v for k, v in os.environ.items() if not k.startswith(('KINDLETOOL_', 'CALIBRE_'))}
    env.update(KINDLETOOL_CONFIG=str(config), PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    books = set()
    snapshots = {}

    def add(i):
        series = f'样本 {i // 8:04d}'
        path = root / 'ready' / series / f'{series} - {i % 8 + 1:02d} #正文.txt'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'Generated sample {i}.', encoding='utf-8')
        books.add(path.as_uri())

    def index():
        t = perf_counter()
        proc = subprocess.run([sys.executable, CLI, 'library', 'index', '--apply'],
                              env=env, cwd=root, capture_output=True, encoding='utf-8', timeout=600)
        elapsed = round(perf_counter() - t, 3)
        result = json.loads(proc.stdout)
        if proc.returncode or result['state'] != 'completed':
            raise RuntimeError(result['error']['code'])
        page = Path(result['report'])
        links = re.findall(r'<a\s[^>]*href="([^"]+)"', page.read_text(encoding='utf-8'))
        if len(links) != len(books) or {urljoin(page.as_uri(), ref) for ref in links} != books:
            raise ValueError('Catalogue does not match the expected edition set')
        db = Path(result['library']) / 'metadata.db'
        if (db in snapshots) != result['reused']:
            raise ValueError('Unexpected reuse')
        with db.open('rb') as stream:
            snapshots.setdefault(db, file_digest(stream, 'sha256').hexdigest())
        return elapsed, result.get('reused_records', 0)

    for i in range(count):
        add(i)
    first, _ = index()
    reused, _ = index()
    times, carried = [], []
    for i in range(count, count + additions):
        add(i)
        elapsed, previous = index()
        times.append(elapsed)
        carried.append(previous)
    for db, digest in snapshots.items():
        with db.open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != digest:
                raise ValueError('Older catalogue changed during refresh')
    if len(snapshots) != additions + 1:
        raise ValueError('Wrong snapshot count')
    return dict(initial_files=count, initial_s=first, unchanged_s=reused, add_s=times,
                median_add_s=statistics.median(times), reused_records=carried, verified_links=len(books),
                snapshots_checked=len(snapshots), device_accessed=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--books', type=int, default=240)
    parser.add_argument('--additions', type=int, default=3)
    args = parser.parse_args()
    if min(args.books, args.additions) < 1:
        parser.error('Counts must be positive')
    with TemporaryDirectory(prefix='') as td:
        print(json.dumps(measure(Path(td).resolve(), args.books, args.additions)))
