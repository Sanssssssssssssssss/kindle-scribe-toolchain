"""Exercise a real oversize KindleGen output and its original JPEG payloads."""
import argparse
from hashlib import sha256
from pathlib import Path
import json
import os
import random
import subprocess
import sys
from zipfile import ZipFile

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kindletool.paths import TOOLS
from kindletool.comics.direction import inspect


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', required=True, type=Path)
    args = p.parse_args()
    sandbox = args.output.resolve()
    source = sandbox / 'pages' / 'chapter'
    source.mkdir(parents=True)
    rng = random.Random(121)
    for i in range(3):
        Image.frombytes('L', (1445, 2048), rng.randbytes(1445 * 2048)).save(source / f'{i}.png')
    env = dict(os.environ, KINDLETOOL_HOME=str(sandbox / 'data'), KINDLETOOL_TOOLS=str(TOOLS))
    job = sandbox / 'job'
    command = [sys.executable, str(ROOT / 'kindle.py'), 'manga', 'pipeline']
    subprocess.run([*command, 'plan', '--input', str(source.parent), '--title', 'Screen tones',
                    '--author', 'Generated', '--max-mib', '8', '--job', str(job)], env=env, check=True)
    subprocess.run([*command, 'build', '--job', str(job)], env=env, check=True)
    stage, = (job / 'bundles').iterdir()
    stats = json.loads((stage / 'hd-optimization.json').read_text('utf8'))
    if not stats['bytes'] <= 8 * 2**20 < stats['before_bytes']:
        raise ValueError('Expected a real capacity failure before compaction')
    sys.path.insert(0, str(TOOLS / 'kindleunpack'))
    from lib.kindleunpack import unpackBook
    from contextlib import redirect_stdout
    with (sandbox / 'unpack.log').open('w', encoding='utf-8') as stream, redirect_stdout(stream):
        unpackBook(str(stage / 'bundle.mobi'), str(sandbox / 'unpacked'), use_hd=True)
    restored = sandbox / 'unpacked/mobi8/OEBPS'
    from xml.etree import ElementTree as ET
    from posixpath import normpath, join, dirname
    opf = ET.parse(restored / 'content.opf')
    href = {r.get('id'): r.get('href') for r in opf.findall('.//{*}manifest/{*}item')}
    actual = []
    for ref in opf.findall('.//{*}spine/{*}itemref'):
        page = restored / href[ref.get('idref')]
        for im in ET.parse(page).findall('.//{*}img'):
            actual.append(sha256((page.parent / im.get('src')).read_bytes().rstrip(b'\0')).digest())
    expected = []
    with ZipFile(stage / 'bundle.epub') as archive:
        opf = ET.fromstring(archive.read('OEBPS/content.opf'))
        href = {r.get('id'): r.get('href') for r in opf.findall('.//{*}manifest/{*}item')}
        for ref in opf.findall('.//{*}spine/{*}itemref'):
            page = 'OEBPS/' + href[ref.get('idref')]
            for im in ET.fromstring(archive.read(page)).findall('.//{*}img'):
                path = normpath(join(dirname(page), im.get('src')))
                expected.append(sha256(archive.read(path)).digest())
    if not expected or expected != actual or set(inspect(stage / 'bundle.mobi')['directions']) != {'ltr'}:
        raise ValueError('The independent KF8 readback differs from ordered original JPEGs')
    print(json.dumps({**stats, 'matched_ordered_tiles': len(actual)}))


if __name__ == '__main__':
    main()
