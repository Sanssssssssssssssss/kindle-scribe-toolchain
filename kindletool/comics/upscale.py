"""Enhance small raster pages in KCC's temporary image export."""

from pathlib import Path
from shutil import copyfile
import subprocess
import sys


SCREEN = {'KS': (1860, 2480), 'KS3': (1986, 2648), 'KSCS': (1986, 2648)}
IMAGES = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.jp2', '.avif', '.bmp', '.tiff'}
BATCH_SIZE = 32
ENGINES = {
    'waifu2x': ('models-cunet', '-1', 'scale2.0x_model'),
    'realcugan': ('models-pro', '-1', 'up2x-no-denoise'),
    'realesrgan': ('models', 'realesr-animevideov3', 'realesr-animevideov3-x2'),
}


def engine_command(engine):
    from kindletool.paths import TOOLS
    model, mode, weights = ENGINES[engine]
    binary = next((TOOLS / engine).rglob(engine + '-ncnn-vulkan.exe'), None)
    if not binary or not all((binary.parent / model / (weights + ext)).is_file() for ext in ('.param', '.bin')):
        feature = 'upscale' if engine == 'waifu2x' else engine
        raise ValueError(f'Missing {engine}. Run python scripts/bootstrap.py --features {feature}')
    # The default Real-CUGAN sync-gap pass produced flat pages on the line-art fixture.
    options = ['-c', '0'] if engine == 'realcugan' else []
    return [str(binary), '-m', str(binary.parent / model), '-n', mode, *options,
            '-s', '2', '-t', '256', '-j', '1:1:1', '-f', 'png']


def upscale_pages(root, source, staging, kcc, env, profile, *, staged_images=False, engine='waifu2x'):
    try:
        from PIL import Image, ImageOps
    except ImportError as error:
        raise ValueError('漫画超分需要当前 Python 安装 Pillow。') from error

    if staged_images:
        # Only a disposable copy in the conversion workspace may be edited in place.
        if source.resolve() != (staging.parent / 'input').resolve() or not source.is_dir():
            raise ValueError('Expected isolated images in the chapter workspace.')
        staging.mkdir()
        pages = source
    else:
        decoded = staging / 'decoded'
        decoded.mkdir(parents=True)
        subprocess.run([*kcc, str(source), '--profile', profile, '--format', 'CBZ', '--noprocessing',
                        '--output', str(decoded), '--filename', 'pages'], check=True, env=env, stdout=sys.stderr)
        pages = decoded / 'pages'
        from kindletool.comics.workflow import extract_archive
        extract_archive(decoded / 'pages.cbz', pages)
    images = sorted(page for page in pages.rglob('*') if page.is_file() and page.suffix.lower() in IMAGES)
    if not images:
        raise ValueError('KCC 没有从这本漫画导出可处理的图片。')

    originals = staging / 'small'
    enhanced = staging / 'enhanced'
    originals.mkdir()
    enhanced.mkdir()
    width_limit, height_limit = SCREEN[profile]
    selected = []
    for index, page in enumerate(images):
        with Image.open(page) as original:
            width, height = original.size
            orientation = original.getexif().get(274, 1)
            if orientation in (5, 6, 7, 8):
                width, height = height, width
            # KCC splits wide spreads into two pages during the final conversion.
            effective_width = width / 2 if width > height else width
            scale = min(width_limit / effective_width, height_limit / height)
            if getattr(original, 'n_frames', 1) != 1 or scale <= 1.25:
                continue
            batch = f'{len(selected) // BATCH_SIZE:04d}'
            inputs = originals / batch
            inputs.mkdir(exist_ok=True)
            filename = f'{index:06d}.png'
            transparent = 'A' in original.getbands() or 'transparency' in original.info
            if page.suffix.casefold() == '.webp' and not transparent and orientation == 1:
                copyfile(page, inputs / f'{index:06d}.webp')
            else:
                image = ImageOps.exif_transpose(original).convert('RGBA' if transparent else 'RGB')
                image.save(inputs / filename)
            selected.append((page, enhanced / batch / filename, (width * 2, height * 2)))

    print(f'漫画超分选择了 {len(selected)} / {len(images)} 页，倍率 2×。', file=sys.stderr, flush=True)
    if not selected:
        return pages

    base_command = engine_command(engine)
    for inputs in sorted(originals.iterdir()):
        outputs = enhanced / inputs.name
        outputs.mkdir()
        command = [*base_command, '-i', str(inputs), '-o', str(outputs)]
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                encoding='utf-8', errors='replace')
        failed = next((line for line in result.stdout.splitlines() if ' failed ' in line.lower()), '')
        if result.returncode or failed:
            detail = failed or result.stdout.strip().split('\n')[-1] or f'exit {result.returncode}'
            raise ValueError(f'超分在第 {int(inputs.name) + 1} 批中断 {detail}')

    for page, candidate, expected_size in selected:
        with Image.open(candidate) as result:
            if result.size != expected_size:
                raise ValueError(f'超分结果尺寸不符 {page.name}')
            low, high = result.convert('L').getextrema()
        if high - low < 2:
            with Image.open(page) as original:
                low, high = original.convert('L').getextrema()
            if high - low > 16:
                raise ValueError(f'超分把有内容的页面变成了纯色 {page.name}')
        target = page.with_suffix('.png')
        if target != page and target.exists():
            raise ValueError(f'页面文件名重复 {page.name}')
        candidate.replace(target)
        if page != target:
            page.unlink()
    return pages
