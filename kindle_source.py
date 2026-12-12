"""Adapt the pinned downloader with validated, atomic and resumable page writes."""

import argparse
from hashlib import sha256
import importlib.util
from io import BytesIO
from pathlib import Path
from uuid import uuid4


def valid_image(path):
    try:
        from PIL import Image
        with Image.open(path) as image:
            image.load()
            return image.width > 0 and image.height > 0
    except (OSError, ValueError, SyntaxError):
        return False


def download_image(backend, url, output_path, skip_existing, *, image_timeout_sec,
                   api_retries, retry_base_sec, retry_jitter_sec, image_interval_sec):
    import time
    from PIL import Image
    variants = [output_path.with_suffix(suffix) for suffix in ('.webp', '.jpg')]
    existing = [path for path in variants if path.is_file()]
    valid = [path for path in existing if valid_image(path)]
    if len(valid) > 1:
        raise ValueError('More than one image format occupies a page number; choose the intended source version.')
    if skip_existing and valid:
        return 'SKIP ' + valid[0].name
    data, extension = backend.fetch_image_bytes(url, timeout=image_timeout_sec, retries=api_retries,
        retry_base_sec=retry_base_sec, retry_jitter_sec=retry_jitter_sec)
    with Image.open(BytesIO(data)) as image:
        image.load()
        if min(image.size) < 1:
            raise ValueError('The source returned an empty image.')
    destination = output_path.with_suffix('.' + extension)
    if valid:
        if sha256(valid[0].read_bytes()).digest() != sha256(data).digest():
            raise ValueError('A source page changed; download the new version into a new directory.')
        return 'UNCHANGED ' + valid[0].name
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + '.' + uuid4().hex + '.partial')
    temporary.write_bytes(data)
    for path in existing:
        path.rename(path.with_name(path.name + '.invalid-' + uuid4().hex))
    temporary.replace(destination)
    if image_interval_sec > 0:
        time.sleep(image_interval_sec)
    return 'OK ' + destination.name


def load_backend(path):
    spec = importlib.util.spec_from_file_location('kindletool_source_backend', path)
    backend = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backend)
    backend.download_one_image = lambda *args, **kwargs: download_image(backend, *args, **kwargs)
    return backend


def main():
    bootstrap = argparse.ArgumentParser(add_help=False)
    bootstrap.add_argument('--backend-file', type=Path,
        default=Path(__file__).resolve().parent / 'vendor/copymanga/copymanga_downloader.py')
    args, remaining = bootstrap.parse_known_args()
    backend = load_backend(args.backend_file.resolve(strict=True))
    options = backend.build_parser().parse_args(remaining)
    return options.func(options)


if __name__ == '__main__':
    raise SystemExit(main())
