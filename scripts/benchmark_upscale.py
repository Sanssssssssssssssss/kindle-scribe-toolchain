"""Compare 2x engines on the same generated drawings and known high-resolution references."""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from PIL import Image, ImageChops, ImageDraw, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kindletool.comics.upscale import ENGINES, upscale_pages
from kindletool.paths import ROOT


def chart(i):
    im = Image.new('RGB', (1024, 1408), 'white')
    pen = ImageDraw.Draw(im)
    for left in (40, 532):
        for top in (40, 714):
            pen.rectangle((left, top, left + 450, top + 640), outline='black', width=5)
            for x in range(0, 370, 8 + i):
                pen.line((left + 36, top + 48 + x, left + 60 + x, top + 437),
                         fill=(25 + i * 10, 32, 42), width=i % 4 + 1)
            for y in range(top + 470, top + 615, 6 + i):
                for x in range(left + 20, left + 440, 6 + i):
                    pen.ellipse((x, y, x + 2, y + 2), fill='black')
            pen.ellipse((left + 28, top + 28, left + 406, top + 238),
                        fill='white', outline='black', width=3)
            for size in (12, 20, 33):
                pen.text((left + 96, top + size * 5), f'Panel {i + 1}  Aa 01', fill='black', font_size=size)
    return im


def benchmark(engine, references):
    with TemporaryDirectory() as temp:
        path = Path(temp)
        pages = path / 'input'
        pages.mkdir()
        for i, ref in enumerate(references):
            ref.resize((512, 704), Image.Resampling.LANCZOS).save(pages / f'{i:04}.png')
        start = perf_counter()
        upscale_pages(ROOT, pages, path / 'stage', [], os.environ.copy(), 'KS',
                      staged_images=True, engine=engine)
        seconds = perf_counter() - start
        squared = []
        for i, ref in enumerate(references):
            with Image.open(pages / f'{i:04}.png') as out:
                if out.size != ref.size:
                    raise ValueError('Unexpected scaling')
                error = ImageChops.difference(out.convert('L'), ref.convert('L'))
                squared.append(ImageStat.Stat(error).rms[0] ** 2)
        return seconds, 10 * math.log10(255 ** 2 * len(squared) / sum(squared))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--engines', nargs='+', choices=ENGINES, default=list(ENGINES))
    p.add_argument('--runs', type=int, default=3)
    args = p.parse_args()
    if args.runs < 1:
        p.error('Expected at least one run')
    refs = [chart(i) for i in range(6)]
    samples = {model: [] for model in args.engines}
    for i in range(args.runs):
        for model in args.engines[i % len(args.engines):] + args.engines[:i % len(args.engines)]:
            samples[model].append(benchmark(model, refs))
    result = {model: {'seconds': [round(t, 3) for t, _ in rows],
                      'median_seconds': round(median(t for t, _ in rows), 3),
                      'luma_psnr_db': round(median(q for _, q in rows), 2)}
              for model, rows in samples.items()}
    print(json.dumps({'pages': len(refs), 'source': [512, 704], 'references_sha256':
                      sha256(b''.join(im.tobytes() for im in refs)).hexdigest(), 'models': result}))


if __name__ == '__main__':
    main()
