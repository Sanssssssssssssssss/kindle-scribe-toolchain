"""Exercise actual KCC/KindleGen with generated pages; never access a Kindle."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from kindletool.paths import TOOLS
    sandbox = args.output.resolve()
    sandbox.mkdir(parents=True, exist_ok=True)
    from PIL import Image, ImageDraw
    source = sandbox / 'source'
    for chapter in (1, 2, 10):
        directory = source / f'chapter{chapter}'
        directory.mkdir(parents=True, exist_ok=True)
        for page in (1, 2):
            target = directory / f'{page}.png'
            if target.exists():
                continue
            image = Image.new('RGB', (600, 800), 'white')
            pen = ImageDraw.Draw(image)
            pen.rectangle((30, 30, 570, 770), outline='black', width=5)
            for y in range(100, 700, 80):
                pen.rectangle((70 + chapter, y, 500, y + 20 + page), fill=(chapter * 10, 40, 90))
            pen.text((100, 50), f'Original test art: chapter {chapter}, page {page}', fill='black')
            image.save(target)
    environment = {**os.environ, 'PYTHONIOENCODING': 'utf-8',
                   'KINDLETOOL_HOME': str(sandbox / 'data'),
                   'KINDLETOOL_TOOLS': str(TOOLS)}
    job = sandbox / 'job'
    base = [sys.executable, str(root / 'kindle.py'), 'manga', 'pipeline']
    subprocess.run([*base, 'plan', '--input', str(source), '--title', 'Synthetic Comic',
                    '--author', 'Test Author', '--max-pages', '4', '--job', str(job)],
                   check=True, env=environment)
    subprocess.run([*base, 'build', '--job', str(job), '--workers', '2'], check=True, env=environment)
    books = json.loads((job / 'build-results.json').read_text(encoding='utf-8'))
    assert len(books) == 2 and sum(row['pages'] for row in books) == 6
    assert [label for row in books for label in row['native_chapters']] == ['chapter1', 'chapter2', 'chapter10']
    assert all(row['authors'] == ['Test Author'] and row['verified'] for row in books)
    sums = {row['id']: row['sha256'] for row in books}
    subprocess.run([*base, 'build', '--job', str(job), '--workers', '2'], check=True, env=environment)
    repeated = json.loads((job / 'build-results.json').read_text(encoding='utf-8'))
    assert {row['id']: row['sha256'] for row in repeated} == sums
    verification = subprocess.run([*base, 'verify', '--target', 'native', '--job', str(job)],
                                  capture_output=True, encoding='utf-8', check=True, env=environment)
    report = json.loads(verification.stdout)
    if (report['state'] != 'passed' or report['pages'] != 6 or report['device_ui_verified']
            or [r['sha256'] for r in report['books']] != [r['sha256'] for r in repeated]):
        raise ValueError('Public native verifier does not agree with the generated fixture')
    sys.path.insert(0, str(root))
    from kindletool.comics.direction import inspect
    for row in repeated:
        assert set(inspect(row['file'])['directions']) == {'ltr'}
        with Path(row['file']).open('rb') as stream:
            assert hashlib.file_digest(stream, 'sha256').hexdigest() == row['sha256']
    receipt = {'state': 'passed', 'generated_source_pages': 6, 'native_books': len(books),
               'chapter_order': ['chapter1', 'chapter2', 'chapter10'], 'authors_verified': True,
               'covers_and_native_toc_verified': True, 'direction': 'ltr',
               'resume_checksums_unchanged': True, 'device_accessed': False}
    (sandbox / 'verification.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(receipt))


if __name__ == '__main__':
    main()
