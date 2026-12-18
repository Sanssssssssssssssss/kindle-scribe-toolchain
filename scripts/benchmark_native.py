"""Compare two local engines on identical generated pages, without device or network access."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kindletool.comics.direction import inspect
from kindletool.paths import TOOLS


def generate(source, chapters, pages):
    for c in range(chapters):
        folder = source / f'chapter{c + 1}'
        folder.mkdir(parents=True)
        for p in range(pages):
            image = Image.new('L', (1200, 1600), 255)
            pen = ImageDraw.Draw(image)
            pen.rectangle((40, 50, 1160, 1550), width=12, outline=10)
            for i in range(10):
                start = (c * 173 + p * 23 + i * 7) % 450
                pen.rectangle((100 + start, 80 + i * 140, 760 + start // 2, 130 + i * 140),
                              fill=40 + (i * 43 + p * 5) % 175)
            pen.text((240, 1440), f'Chapter {c + 1} page {p + 1}', fill=0, font_size=48)
            image.save(folder / f'{p + 1}.jpg', quality=90)


def decoded_records(book):
    """Compare decoded pixels rather than container timestamps or random EPUB UUIDs."""
    data = Path(book['file'])
    header = inspect(data)
    offsets = header['record_offsets'] + [data.stat().st_size]
    records = []
    with data.open('rb') as stream:
        for start, end in zip(offsets, offsets[1:]):
            stream.seek(start)
            blob = stream.read(end - start)
            if blob.startswith((b'\xff\xd8', b'\x89PNG', b'GIF8')):
                with Image.open(BytesIO(blob)) as image:
                    records.append((image.size, image.mode, sha256(image.tobytes()).hexdigest()))
    if len(records) != book['decoded_images'] or header['id'] != book['id'] or set(header['directions']) != {'ltr'}:
        raise ValueError('Image records or Kindle metadata failed verification.')
    return (book['id'], book['title'], book['authors'], book['native_chapters'], book['pages'], records)


def measure(code, workspace, args):
    env = {**os.environ, 'KINDLETOOL_HOME': str(workspace / 'data'), 'KINDLETOOL_TOOLS': str(TOOLS),
           'PYTHONIOENCODING': 'utf-8'}
    job = workspace / 'job'

    def invoke(*arguments):
        start = perf_counter()
        subprocess.run([sys.executable, str(code / 'kindle.py'), 'manga', 'pipeline', *arguments,
                        '--job', str(job)], check=True, env=env)
        return round(perf_counter() - start, 3)

    plan = invoke('plan', '--input', str(workspace.parent / 'source'), '--author', 'Art Studio',
                  '--title', 'Benchmark', '--max-pages', str(args.pages * 4))
    build = invoke('build', '--workers', '2')
    results = job / 'build-results.json'
    original = results.read_bytes()
    resumes = []
    for _ in range(3):
        resumes.append(invoke('build', '--workers', '2'))
        if results.read_bytes() != original:
            raise ValueError('A resume changed the verified books.')
    books = json.loads(original)
    if (sum(row['pages'] for row in books) != args.chapters * args.pages
            or not all(row['verified'] and row['authors'] == ['Art Studio'] for row in books)
            or [c for row in books for c in row['native_chapters']] !=
                [f'chapter{i + 1}' for i in range(args.chapters)]):
        raise ValueError('Page count, authors or chapter order changed.')
    return {'plan_s': plan, 'first_build_s': build, 'resume_s': resumes, 'median_resume_s': median(resumes),
            'job_bytes': sum(p.stat().st_size for p in job.rglob('*') if p.is_file()),
            'books': len(books)}, [decoded_records(book) for book in books]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True, help='Trusted local checkout to compare against')
    parser.add_argument('--output', type=Path, required=True, help='New empty benchmark location')
    parser.add_argument('--chapters', type=int, default=12)
    parser.add_argument('--pages', type=int, default=24, help='Generated pages per chapter')
    args = parser.parse_args()
    if min(args.chapters, args.pages) < 1:
        parser.error('Choose positive chapter and page counts.')
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    generate(output / 'source', args.chapters, args.pages)
    previous, expected = measure(args.baseline.resolve(strict=True), output / 'baseline', args)
    current, actual = measure(ROOT, output / 'current', args)
    if actual != expected:
        raise ValueError('The decoded pixels, book identity, title, authors or contents differ.')
    receipt = {'chapters': args.chapters, 'pages': args.chapters * args.pages, 'workers': 2,
               'baseline': previous, 'current': current, 'matched_image_records': sum(len(r[-1]) for r in actual),
               'speedup': round(previous['first_build_s'] / current['first_build_s'], 2), 'device_accessed': False}
    (output / 'benchmark.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(receipt))


if __name__ == '__main__':
    main()
