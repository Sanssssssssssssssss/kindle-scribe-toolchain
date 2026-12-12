"""Create resumable comic jobs from downloaded chapters or personal files."""

import argparse
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from uuid import uuid4

from kindle_bundles import build, prepare_source, read_json, write_json
from kindle_catalog import natural_key
from kindle_paths import CODE_ROOT, ROOT, TOOLS
from kindle_reading import ebook_name

IMAGES = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.tiff'}
PACKAGES = {'.epub', '.cbz', '.zip', '.cbr', '.cb7', '.pdf'}


def digest(path):
    with Path(path).open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def extract_archive(source, destination, max_bytes=4 * 1024**3):
    """Extract a personal package after validating every member, before any write."""
    destination = Path(destination).resolve()
    with ZipFile(source) as archive:
        entries = archive.infolist()
        names = set()
        if sum(row.file_size for row in entries) > max_bytes:
            raise ValueError('The archive exceeds the extraction size limit.')
        for row in entries:
            name = PurePosixPath(row.filename.replace('\\', '/'))
            target = destination.joinpath(*name.parts).resolve()
            key = str(target).casefold()
            if (name.is_absolute() or ':' in row.filename or '..' in name.parts
                    or not target.is_relative_to(destination) or key in names
                    or (row.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError('An archive member has an unsafe or duplicate path.')
            names.add(key)
        destination.mkdir(parents=True, exist_ok=True)
        for row in entries:
            target = destination.joinpath(*PurePosixPath(row.filename.replace('\\', '/')).parts)
            if row.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(row) as incoming, target.open('wb') as outgoing:
                    shutil.copyfileobj(incoming, outgoing)


def extract_epub(source, destination):
    extract_archive(source, destination)
    container = ET.parse(destination / 'META-INF' / 'container.xml')
    roots = container.findall('.//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile')
    if len(roots) != 1:
        raise ValueError('An EPUB must identify exactly one package document.')
    package = (destination / roots[0].get('full-path', '')).resolve(strict=True)
    if not package.is_relative_to(destination.resolve()) or package.suffix != '.opf':
        raise ValueError('The EPUB package path is invalid.')
    return package


def kcc_command():
    binary = TOOLS / 'kcc-c2e.exe'
    if binary.is_file():
        return [str(binary)]
    python = TOOLS / 'kcc-env' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    script = TOOLS / 'kcc-13.0.4' / 'kcc-c2e.py'
    if not python.is_file() or not script.is_file():
        raise ValueError('KCC is missing. Run python scripts/bootstrap.py --features comics.')
    return [str(python), str(script)]


def source_chapters(source):
    source = source.resolve(strict=True)
    if source.is_file():
        if source.suffix.casefold() not in PACKAGES:
            raise ValueError('Use an image directory, CBZ, EPUB, CBR, CB7, or PDF.')
        return [(source.stem, [source])]
    grouped = {}
    for path in source.rglob('*'):
        if path.is_file() and path.suffix.casefold() in IMAGES | PACKAGES:
            if not path.resolve().is_relative_to(source):
                raise ValueError('A source link escapes the selected comic directory.')
            if path.suffix.casefold() in PACKAGES:
                grouped[path] = [path]
            else:
                grouped.setdefault(path.parent, []).append(path)
    if not grouped:
        raise ValueError('No comic pages or packages were found.')
    for files in grouped.values():
        names = [path.stem.casefold() for path in files]
        if len(names) != len(set(names)):
            raise ValueError('Multiple source formats occupy the same page number; select one source version.')
    return [(key.stem if key.is_file() else key.name, sorted(files, key=lambda p: natural_key(p.name)))
            for key, files in sorted(grouped.items(), key=lambda row: natural_key(str(row[0].relative_to(source))))]


def plan(args):
    job = args.job.resolve()
    if args.max_pages < 1 or args.max_mib < 1:
        raise ValueError('Page and size budgets must be positive.')
    chapters = []
    for index, (label, files) in enumerate(source_chapters(args.input), 1):
        entries = [{'file': str(path.resolve()), 'sha256': digest(path), 'bytes': path.stat().st_size}
                   for path in files]
        chapters.append({'number': index, 'label': label, 'files': entries})
    profile = {'schema_version': 1, 'operation': 'add', 'series': ebook_name(args.title),
               'authors': args.author, 'profile': args.profile, 'direction': args.direction,
               'crop': args.crop, 'upscale': args.upscale, 'max_pages': args.max_pages,
               'max_bytes': args.max_mib * 1024**2, 'chapters': chapters}
    profile['source_hash'] = sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
    previous = job / 'workflow.json'
    if previous.exists() and read_json(previous) != profile:
        raise ValueError('The task configuration or source files changed. Use a new job directory.')
    write_json(previous, profile)
    print(json.dumps({'state': 'planned', 'chapters': len(chapters), 'job': str(job)}, ensure_ascii=False))


def check_inputs(profile):
    for chapter in profile['chapters']:
        for row in chapter['files']:
            if digest(row['file']) != row['sha256']:
                raise ValueError('A source file changed after the job was planned: ' + row['file'])


def convert_chapter(job, profile, chapter):
    stage = job / 'chapters' / f'{chapter["number"]:05d}'
    package = stage / 'output' / 'chapter.epub'
    proof = stage / 'conversion.json'
    if proof.exists():
        saved = read_json(proof)
        if saved['inputs'] != chapter['files'] or digest(package) != saved['sha256']:
            raise ValueError('The cached chapter differs from its input or output receipt.')
        return package
    stage.mkdir(parents=True, exist_ok=True)
    input_dir = stage / 'input'
    input_dir.mkdir(exist_ok=True)
    first = Path(chapter['files'][0]['file'])
    if len(chapter['files']) == 1 and first.suffix.casefold() in PACKAGES:
        copied = input_dir / ('source' + first.suffix)
        shutil.copyfile(first, copied)
        source = copied
    else:
        from PIL import Image
        for index, row in enumerate(chapter['files'], 1):
            original = Path(row['file'])
            with Image.open(original) as image:
                image.load()
                if getattr(image, 'n_frames', 1) != 1:
                    raise ValueError('Animated source pages require an explicit frame selection.')
            shutil.copyfile(original, input_dir / f'{index:06d}{original.suffix.lower()}')
        source = input_dir
    environment = {**os.environ, 'PYTHONIOENCODING': 'utf-8', 'TEMP':str(stage), 'TMP':str(stage)}
    if (TOOLS / '7zip' / '7z.exe').exists():
        environment['PATH'] = str(TOOLS / '7zip') + os.pathsep + environment.get('PATH', '')
    kcc = kcc_command()
    if profile['upscale']:
        from kindle_upscale import upscale_pages
        source = upscale_pages(ROOT, source, stage / 'upscale' / uuid4().hex, kcc, environment, profile['profile'])
    output = stage / 'output'
    output.mkdir(exist_ok=True)
    command = [*kcc, '--profile', profile['profile'], '--format', 'EPUB', '--nokepub', '--tempdir',
               '--cropping', str(profile['crop']), '--splitter', '1', '--title', chapter['label'],
               '--author', ' & '.join(profile['authors']), '--language', 'zh',
               '--output', str(output), '--filename', 'chapter', str(source)]
    with (stage / 'conversion.log').open('w', encoding='utf-8') as log:
        subprocess.run(command, check=True, env=environment, stdout=log, stderr=subprocess.STDOUT)
    if not package.is_file():
        raise ValueError('KCC did not produce the expected chapter EPUB. See conversion.log.')
    write_json(proof, {'inputs': chapter['files'], 'sha256': digest(package)})
    return package


def build_job(job, workers=2):
    profile = read_json(job / 'workflow.json')
    check_inputs(profile)
    sources = []
    for chapter in profile['chapters']:
        package = convert_chapter(job, profile, chapter)
        identity = {'files': [row['sha256'] for row in chapter['files']], 'label':chapter['label'],
                    'authors':profile['authors'], 'profile':profile['profile'],
                    'direction':profile['direction'], 'crop':profile['crop'], 'upscale':profile['upscale']}
        row = {'path': f'local/{chapter["number"]:05d}/{chapter["label"]}', 'area': 'local',
               'series': profile['series'], 'local_file': str(package), 'sha256': digest(package),
               'bytes': package.stat().st_size, 'encryption': 0, 'authors': profile['authors'],
               'identity_sha256':sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()}
        prepared = prepare_source(job, row)
        prepared.update(label=chapter['label'], authors=profile['authors'], source=row)
        if prepared['pages'] > profile['max_pages'] or prepared['resource_bytes'] > profile['max_bytes']:
            raise ValueError('A chapter exceeds the stability budget; split this source into smaller chapters.')
        write_json(job / 'unpacked' / row['sha256'][:16] / 'source.json', prepared)
        sources.append(row)
    write_json(job / 'source-review.json', [{'series': profile['series'], 'files': sources}])
    (job / 'backup-index.jsonl').write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in sources), encoding='utf-8')
    write_json(job / 'backup-progress.json', {'state': 'all_books_archived', 'operation': 'add',
                                            'source_files_removed': 0})
    build(job, False, workers)


def install_job(job):
    from kindle import calibre, reading_device
    before = reading_device('inventory', '--limit', '0')
    expected = job / 'device-before.json'
    if expected.exists() and read_json(expected)['device_id'] != before['device_id']:
        raise ValueError('This job is already bound to a different device.')
    if not expected.exists():
        write_json(expected, before)
    subprocess.run([calibre('calibre-debug'), '-e', str(CODE_ROOT / 'kindle_bundle_device.py'),
                    '--', 'install', str(job)], check=True)
    after = reading_device('inventory', '--limit', '0')
    installed = read_json(job / 'device-results.json')
    if (after['device_id'] != before['device_id'] or
            not {row['kindle_path'] for row in installed} <= {row['path'] for row in after['books']}):
        raise ValueError('The independent device inventory does not contain the installed books.')
    write_json(job / 'device-after.json', after)
    write_json(job / 'device-audit.json', {'state': 'verified', 'after_books': after['book_count'],
               'free_bytes': after['free_bytes'], 'device_id': after['device_id'], 'added_books': len(installed)})
    link_reading_request(job, installed, after['device_id'])


def link_reading_request(job, installed, device_id):
    """Complete an unnumbered series request after its bundle files pass USB checks."""
    from datetime import datetime, timezone
    import msvcrt
    from kindle_reading import save_json, title_key
    state = ROOT / 'reading' / 'state.json'
    if not state.exists():
        return
    profile = read_json(job / 'workflow.json')
    with (state.parent / '.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            write_json(job / 'queue-link.json', {'state': 'pending_queue_lock'})
            return
        queue = read_json(state)
        linked = []
        for request in queue.get('want', []):
            if (request.get('number') is None and title_key(request['title']) == title_key(profile['series'])
                    and request['status'] != 'finished'):
                request.update(status='sent', sent_at=datetime.now(timezone.utc).isoformat(),
                    device_id=device_id, device_paths=[row['kindle_path'] for row in installed], bundle_job=str(job))
                linked.append(request['id'])
        if linked:
            save_json(state, queue)
        write_json(job / 'queue-link.json', {'state': 'linked', 'requests': linked})


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    create = actions.add_parser('plan', help='Plan local comic files without altering the device')
    create.add_argument('--input', type=Path, required=True)
    create.add_argument('--title', required=True)
    create.add_argument('--author', action='append', required=True)
    create.add_argument('--profile', choices=('KS', 'KS3', 'KSCS'), default='KS')
    create.add_argument('--direction', choices=('ltr', 'rtl'), default='ltr')
    create.add_argument('--crop', type=int, choices=(0, 1, 2), default=0)
    create.add_argument('--upscale', action='store_true')
    create.add_argument('--max-pages', type=int, default=900)
    create.add_argument('--max-mib', type=int, default=350)
    for action in ('build', 'install', 'tags', 'run', 'status', 'link-reading'):
        command = actions.add_parser(action)
        if action in ('build', 'run'):
            command.add_argument('--workers', type=int, default=2)
        if action == 'run':
            command.add_argument('--install', action='store_true')
            command.add_argument('--tags', action='store_true')
    for command in actions.choices.values():
        command.add_argument('--job', type=Path, required=True)
    args = parser.parse_args(arguments)
    job = args.job.resolve()
    if args.action == 'plan':
        plan(args)
    elif args.action in ('build', 'run'):
        if args.workers < 1:
            parser.error('--workers must be positive')
        build_job(job, args.workers)
        if args.action == 'run' and args.install:
            install_job(job)
        if args.action == 'run' and args.tags:
            from kindle_bundle_account import apply_tags
            apply_tags(job, False)
    elif args.action == 'install':
        install_job(job)
    elif args.action == 'tags':
        from kindle_bundle_account import apply_tags
        apply_tags(job, False)
    elif args.action == 'link-reading':
        installed = read_json(job / 'install-complete.json')
        link_reading_request(job, read_json(job / 'device-results.json'), installed['device_id'])
    else:
        for name in ('workflow.json', 'build-progress.json', 'build-complete.json',
                     'install-complete.json', 'device-audit.json', 'tags-complete.json'):
            if (job / name).exists():
                value = read_json(job / name)
                if name == 'workflow.json':
                    value = {key: value[key] for key in ('series', 'direction', 'source_hash')}
                print(json.dumps({name: value}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
