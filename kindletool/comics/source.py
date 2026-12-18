"""Adapt the pinned downloader with validated, atomic and resumable page writes."""

import argparse
from hashlib import sha256
import importlib.util
from io import BytesIO
import os
import json
from pathlib import Path
from time import sleep
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from kindletool.comics.bundles import read_json, write_json
from kindletool.comics.transport import ImageTransport, MAX_WORKERS

CHAPTER = '.kindle-chapter.json'
GROUP = '.kindle-group.json'

# Only credentials and expiry fields may rotate between two requests for the same page.
VOLATILE_QUERY = {'token', 'signature', 'expires', 'x-amz-signature', 'x-amz-date',
                  'x-amz-expires', 'x-amz-credential', 'x-amz-security-token'}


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
    if valid:
        for path in existing:
            if path not in valid:
                path.rename(path.with_name(path.name + '.invalid-' + uuid4().hex))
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


def file_hashes(folder):
    from kindletool.comics.workflow import IMAGES, digest
    return {p.name: digest(p) for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGES}


def ordered_pages(details, chapter):
    """Use the permutation from this response, before truncation or naming."""
    metadata = details.get('chapter') or {}
    contents = metadata.get('contents')
    if (not isinstance(contents, list) or not contents or metadata.get('uuid') != chapter['uuid']
            or not all(isinstance(p, dict) and isinstance(p.get('url'), str) and p['url'].strip()
                       for p in contents)):
        raise ValueError('The source returned a mismatched chapter or missing image URLs.')
    count = len(contents)
    if chapter.get('size') not in (None, count) or metadata.get('size') not in (None, count):
        raise ValueError('Chapter length differs from the catalogue.')
    numbers = metadata.get('words', list(range(count)))
    if (not isinstance(numbers, list) or len(numbers) != count or any(type(n) is not int for n in numbers)
            or sorted(numbers) != list(range(count))):
        raise ValueError('Invalid page permutation. Resume after the source has been corrected.')
    ordered = [page for _, page in sorted(zip(numbers, contents))]
    resources = []
    for page in ordered:
        url = urlsplit(page['url'])
        params = [(key, value) for key, value in parse_qsl(url.query, keep_blank_values=True)
                  if key.casefold() not in VOLATILE_QUERY]
        resources.append((url.netloc.lower(), url.path, params))
    identity = sha256(json.dumps(resources, ensure_ascii=False).encode()).hexdigest()
    return {**details, 'chapter': {**metadata, 'contents': ordered, 'words': list(range(count))}}, identity


def fetch_chapter(backend, args, comic, group, chapter, details=None):
    root = Path(args.output_root).resolve()
    folder = backend.chapter_output_dir(root, comic, group, chapter).resolve()
    if not folder.is_relative_to(root):
        raise ValueError('A chapter path escapes the download directory.')
    identifier = chapter['uuid']
    marker = folder / CHAPTER
    saved = read_json(marker) if marker.is_file() else None
    current = file_hashes(folder) if folder.exists() else {}
    known = saved.get('files', {}) if saved else {}
    if (saved and not saved.get('order_sha256')) or (not saved and current):
        raise ValueError('Unverified page order from an earlier download. Use a new destination.')
    if saved:
        if saved['uuid'] != identifier:
            raise ValueError('A different chapter already occupies this folder. Use a new destination.')
        if chapter.get('size') not in (None, saved['pages']):
            raise ValueError('The chapter length changed. Use a new destination.')
        if saved['state'] == 'complete' and args.skip_existing and current == known and len(known) == saved['pages']:
            print('Reused verified chapter ' + folder.name, flush=True)
            return False
        if ((saved['state'] == 'complete' and current.keys() - known.keys())
                or any(name in known and known[name] != value and valid_image(folder / name)
                       for name, value in current.items())):
            raise ValueError('A source page changed. Keep this version and select another destination.')
    if details is None:
        details = backend.get_chapter(args.comic_path_word, identifier, token=args.token or os.getenv('COPYMANGA_TOKEN'),
                                      api_domain=args.api_domain, request_options=backend.request_options(args))
    details, identity = ordered_pages(details, chapter)
    metadata = details['chapter']
    if metadata.get('group_path_word') not in (None, getattr(args, 'group', metadata.get('group_path_word'))):
        raise ValueError('Chapter belongs to a different group.')
    if saved and identity != saved['order_sha256']:
        raise ValueError('Source page order or identity changed. Use a new destination.')
    jobs = backend.collect_page_jobs(details, None)
    if (metadata.get('uuid', identifier) != identifier or not jobs
            or len(jobs) != len(metadata.get('contents') or [])):
        raise ValueError('The source returned a mismatched chapter or missing image URLs.')
    if saved and saved.get('pages') != len(jobs):
        raise ValueError('The chapter length changed. Use a new destination.')
    receipt = {'uuid': identifier, 'pages': len(jobs), 'state': 'pending', 'order_sha256': identity, 'files': known}
    write_json(marker, receipt)
    # After a hard stop, unrecorded pages must be compared with a fresh response.
    can_skip = args.skip_existing and not (current.keys() - known.keys())
    try:
        backend.download_chapter_to_dir(
            output_root=root, comic_title=comic, group_title=group, chapter=chapter,
            chapter_results=details, image_workers=args.image_workers, skip_existing=can_skip,
            max_images=args.max_images, image_timeout_sec=args.image_timeout_sec, api_retries=args.api_retries,
            retry_base_sec=args.retry_base_sec, retry_jitter_sec=args.retry_jitter_sec,
            image_interval_sec=args.image_interval_sec)
    except (Exception, KeyboardInterrupt):
        # Workers have joined. Only new atomic writes can be added to the previous proof.
        new = {k: v for k, v in file_hashes(folder).items() if k not in current}
        write_json(marker, {**receipt, 'files': {**new, **known}})
        raise
    files = file_hashes(folder)
    if any(files[k] != known[k] for k in files.keys() & known.keys()):
        raise ValueError('Downloaded content differs from the earlier page checksums. Use a new destination.')
    if args.max_images is not None and args.max_images < len(jobs):
        requested = {f'{i:04d}' for _, i in jobs[:args.max_images]}
        partial = {k: v for k, v in files.items() if Path(k).stem in requested}
        write_json(marker, {**receipt, 'files': {**known, **partial}})
        return True
    if (len(files) != len(jobs) or not known.keys() <= files.keys()
            or {Path(name).stem for name in files} != {f'{i:04d}' for _, i in jobs}):
        raise ValueError('The downloaded pages differ from the chapter index.')
    write_json(marker, {**receipt, 'state': 'complete', 'files': files})
    return True


def download(backend, args, info=None):
    if not 1 <= args.image_workers <= MAX_WORKERS:
        raise ValueError(f'--image-workers must be between 1 and {MAX_WORKERS}.')
    options = backend.request_options(args)
    if info is None:
        info = backend.get_comic(args.comic_path_word, args.api_domain, options)
    title = str((info.get('comic') or {}).get('name') or args.comic_path_word)
    if args.command == 'download-chapter':
        details = backend.get_chapter(args.comic_path_word, args.chapter_uuid,
            token=args.token or os.getenv('COPYMANGA_TOKEN'), api_domain=args.api_domain, request_options=options)
        chapter = {'uuid': args.chapter_uuid, **details['chapter']}
        if chapter['uuid'] != args.chapter_uuid:
            raise ValueError('The requested chapter does not match the response.')
        group = backend.choose_group_title(info, chapter.get('group_path_word') or 'default')
        fetch_chapter(backend, args, title, group, chapter, details)
        return backend.chapter_output_dir(Path(args.output_root).resolve(), title, group, chapter)
    group = backend.choose_group_title(info, args.group)
    chapters = backend.get_group_chapters(args.comic_path_word, args.group, args.api_domain, options)
    count = (backend.comic_group_map(info).get(args.group) or {}).get('count')
    if count is not None and int(count) != len(chapters):
        raise ValueError('The source returned an incomplete chapter list. Retry before building.')
    if args.reverse:
        chapters = list(reversed(chapters))
    if args.limit is not None:
        chapters = chapters[:max(0, args.limit)]
    ids = [row.get('uuid') for row in chapters]
    folders = [backend.chapter_folder_name(row) for row in chapters]
    if (not chapters or not all(ids) or len(set(ids)) != len(ids)
            or len(set(name.casefold() for name in folders)) != len(ids)):
        raise ValueError('The chapter list is empty or contains missing or duplicate entries.')
    root = Path(args.output_root).resolve()
    directory = backend.chapter_output_dir(root, title, group, chapters[0]).parent.resolve()
    if not directory.is_relative_to(root):
        raise ValueError('A group path escapes the download directory.')
    manifest = {'series': args.comic_path_word, 'group': args.group, 'chapters': dict(zip(folders, ids))}
    marker = directory / GROUP
    if marker.exists():
        previous = read_json(marker)
        if (any(previous[key] != manifest[key] for key in ('series', 'group')) or
                any(manifest['chapters'].get(folder) != key for folder, key in previous['chapters'].items())):
            raise ValueError('Choose a new destination for a different comic or group.')
        for name in previous['chapters']:
            receipt = directory / name / CHAPTER
            if receipt.exists() and not read_json(receipt).get('order_sha256'):
                raise ValueError('Unverified page order from an earlier download. Use a new destination.')
    write_json(marker, {**manifest, 'state': 'pending'})
    for index, chapter in enumerate(chapters, 1):
        print(f'[{index}/{len(chapters)}] {chapter.get("name")}', flush=True)
        fetched = fetch_chapter(backend, args, title, group, chapter)
        if fetched and index < len(chapters) and args.chapter_interval_sec > 0:
            sleep(args.chapter_interval_sec)
    complete = all(read_json(directory / name / CHAPTER)['state'] == 'complete' for name in folders)
    if complete:
        write_json(marker, {**manifest, 'state': 'complete'})
    print('Chapter folder: ' + str(directory))
    return directory


def load_backend(path):
    spec = importlib.util.spec_from_file_location('kindletool_source_backend', path)
    backend = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backend)
    backend.fetch_image_bytes = ImageTransport(backend)
    backend.download_one_image = lambda *args, **kwargs: download_image(backend, *args, **kwargs)
    return backend


def fetch_series(args):
    """Lock one chosen source and author list, then resume its download in this job."""
    from kindletool.comics.commands import copymanga_api_domain
    from kindletool.paths import CODE_ROOT, TOOLS
    job = args.job.resolve()
    marker = job / 'fetch.json'
    if not 1 <= args.image_workers <= MAX_WORKERS:
        raise ValueError(f'--image-workers must be between 1 and {MAX_WORKERS}.')
    selection = {'comic': args.comic, 'group': args.group, 'limit': args.limit,
                 'title': args.title, 'authors': args.author, 'profile': args.profile,
                 'direction': args.direction, 'crop': args.crop, 'upscale': args.upscale,
                 'max_pages': args.max_pages, 'max_mib': args.max_mib}
    if getattr(args, 'engine', None):
        selection['engine'] = args.engine
    if marker.exists():
        saved = read_json(marker)
        if saved['selection'] != selection:
            raise ValueError('The source selection changed. Use a new job directory.')
        if saved.get('order_schema') != 1:
            raise ValueError('Unverified page order from an earlier download. Use a new destination.')
        if (job / 'workflow.json').is_file():
            return False
    elif any(item.name != '.pipeline.lock' for item in job.iterdir()):
        raise ValueError('Use a new directory for this download.')
    backend = load_backend(CODE_ROOT / 'vendor/copymanga/copymanga_downloader.py')
    domain = copymanga_api_domain(TOOLS / 'manga-loader-skill/config/settings.json')
    command = ['--api-domain', domain, 'download-group', args.comic, '--group', args.group,
               '--output-root', str(job / 'downloads'), '--skip-existing', '--image-workers', str(args.image_workers)]
    if args.limit is not None:
        command += ['--limit', str(args.limit)]
    options = backend.build_parser().parse_args(command)
    try:
        info = backend.get_comic(args.comic, domain, backend.request_options(options))
        comic = info.get('comic') or {}
        if comic.get('path_word', args.comic) != args.comic or args.group not in backend.comic_group_map(info):
            raise ValueError('The selected comic or group could not be confirmed.')
        args.title = args.title or comic.get('name')
        args.author = args.author or [a['name'] for a in comic.get('author') or [] if isinstance(a, dict) and a.get('name')]
        if not args.title or not args.author:
            raise ValueError('Provide the missing --title or --author before downloading.')
        receipt = {'selection': selection, 'title': args.title, 'authors': args.author, 'order_schema': 1}
        if marker.exists() and any(saved[key] != receipt[key] for key in receipt):
            raise ValueError('The comic metadata changed. Use a new job directory.')
        write_json(marker, {**receipt, 'state': 'downloading'})
        args.input = download(backend, options, info)
        write_json(marker, {**receipt, 'state': 'downloaded', 'input': str(args.input)})
        return True
    except backend.ApiRequestError as error:
        raise ValueError('Source request failed: ' + str(error)) from error


def main():
    bootstrap = argparse.ArgumentParser(add_help=False)
    bootstrap.add_argument('--backend-file', type=Path,
        default=Path(__file__).resolve().parents[2] / 'vendor/copymanga/copymanga_downloader.py')
    args, remaining = bootstrap.parse_known_args()
    backend = load_backend(args.backend_file.resolve(strict=True))
    options = backend.build_parser().parse_args(remaining)
    try:
        if options.command in ('download-group', 'download-chapter'):
            download(backend, options)
            return 0
        return options.func(options)
    except (OSError, ValueError, backend.ApiRequestError) as error:
        raise SystemExit(str(error)) from error


if __name__ == '__main__':
    raise SystemExit(main())
