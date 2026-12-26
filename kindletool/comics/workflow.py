"""Create resumable comic jobs from downloaded chapters or personal files."""

import argparse
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import struct
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from uuid import uuid4

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from kindletool.comics.bundles import build, prepare_source, read_json, write_json
from kindletool.tasks.errors import PipelineError, classify, enrich
from kindletool.library.catalog import natural_key
from kindletool.paths import CODE_ROOT, ROOT, TOOLS, library_path, relocate
from kindletool.library.reading import ebook_name
from kindletool.comics.upscale import ENGINES

IMAGES = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.tiff'}
PACKAGES = {'.epub', '.cbz', '.zip', '.cbr', '.cb7', '.pdf'}


def digest(path):
    with Path(path).open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def read_profile(job):
    profile = read_json(job / 'workflow.json', raw=True)
    if not isinstance(profile, dict):
        raise ValueError('The job plan must be a JSON object.')
    fields = {key: value for key, value in profile.items() if key != 'source_hash'}
    if (not profile.get('chapters') or profile.get('operation') != 'add' or
            sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest() != profile.get('source_hash')):
        raise ValueError('The planned inputs or conversion options changed. Use a new job directory.')
    return relocate(profile)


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


def source_files(source):
    """Scan the resolved root once. Never descend into linked directories."""
    pending = [source]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_symlink() or entry.is_junction():
                    raise ValueError('A source link may escape the selected comic directory: ' + entry.name)
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    yield Path(entry.path)


def source_chapters(source, *, download_hashes=None, legacy_orders=None):
    from kindletool.comics.source import CHAPTER, GROUP
    source = source.resolve(strict=True)
    if source.is_file():
        if source.suffix.casefold() not in PACKAGES:
            raise ValueError('Use an image directory, CBZ, EPUB, CBR, CB7, or PDF.')
        return [(source.stem, [source])]
    grouped = {}
    downloads = {}
    groups = {}
    for path in source_files(source):
        if path.name in (CHAPTER, GROUP):
            receipt = read_json(path)
            if receipt.get('state') != 'complete':
                raise ValueError('Incomplete download. Resume without --max-images before planning: ' + str(path.parent))
            if path.name == CHAPTER:
                downloads[path.parent] = receipt
            else:
                groups[path.parent] = receipt
        elif path.suffix.casefold() in PACKAGES:
            grouped[path] = [path]
        elif path.suffix.casefold() in IMAGES:
            grouped.setdefault(path.parent, []).append(path)
    parent_group = source.parent / GROUP
    if parent_group.is_file():
        group = read_json(parent_group)
        if (group.get('state') != 'complete' or source not in downloads
                or group['chapters'].get(source.name) != downloads[source]['uuid']):
            raise ValueError('Incomplete or mismatched chapter in the selected source group.')
    for directory, group in groups.items():
        chapters = {d.name: row['uuid'] for d, row in downloads.items() if d.parent == directory}
        if chapters != group['chapters'] or any(d.is_relative_to(directory) and
                (d.parent != directory or d not in downloads) for d in grouped):
            raise ValueError('The source group has missing or unrelated chapters. Check the download selection.')
    if len(groups) > 1:
        raise ValueError('Select one downloaded chapter group at a time to avoid mixing editions.')
    for folder, row in downloads.items():
        if not row.get('order_sha256'):
            if legacy_orders is None:
                raise ValueError('Unverified page order from an earlier download. Use a new destination.')
            legacy_orders.add(folder)
        files = grouped.get(folder, [])
        if len(files) != row['pages'] or {p.name for p in files} != row['files'].keys():
            raise ValueError('The downloaded page list changed: ' + str(folder))
        if download_hashes is not None:
            download_hashes.update({p: row['files'][p.name] for p in files})
    if not grouped:
        raise ValueError('No comic pages or packages were found.')
    for files in grouped.values():
        names = [path.stem.casefold() for path in files]
        if len(names) != len(set(names)):
            raise ValueError('Multiple source formats occupy the same page number; select one source version.')
    chapters = []
    for key in sorted(grouped, key=lambda path: natural_key(str(path.relative_to(source)))):
        label = key.stem if key.is_file() else key.name
        if key in downloads:
            # The source prefixes folder names with a sorting index, separate from the title.
            prefix, _, title = label.partition(' ')
            if prefix.isdecimal() and title:
                label = title
        chapters.append((label, sorted(grouped[key], key=lambda path: natural_key(path.name))))
    return chapters


def selected_chapters(source, selection=None, *, download_hashes=None, legacy_orders=None):
    """An explicit edition may join chosen whole chapters or non-overlapping page ranges."""
    if selection is None:
        return source_chapters(source, download_hashes=download_hashes, legacy_orders=legacy_orders)
    if not source.is_dir() or not isinstance(selection, list) or not selection:
        raise ValueError('A selection requires a source directory and a nonempty JSON array.')
    from kindletool.comics.source import GROUP
    result, seen, labels = [], set(), set()
    for row in selection:
        if (not isinstance(row, dict) or set(row) - {'folder', 'label', 'first', 'last'}
                or not isinstance(row.get('folder'), str) or not isinstance(row.get('label'), str)):
            raise ValueError('Each selection needs a folder and a label.')
        label = row['label'].strip()
        relative = Path(row['folder'])
        if (not label or ebook_name(label) != label or label.casefold() in labels
                or relative.anchor or '..' in relative.parts):
            raise ValueError('Invalid or duplicate selection label or path.')
        folder = source
        for part in relative.parts:
            folder = folder / part
            if folder.is_symlink() or folder.is_junction():
                raise ValueError('Do not select linked directories.')
            group = folder.parent / GROUP
            if group.is_file() and read_json(group).get('state') != 'complete':
                raise ValueError('Complete the source group before selecting chapters.')
        chapters = source_chapters(folder, download_hashes=download_hashes, legacy_orders=legacy_orders)
        if len(chapters) != 1 or not folder.is_dir():
            raise ValueError('Select a single chapter directory for each row.')
        files = chapters[0][1]
        first, last = row.get('first', 1), row.get('last', len(files))
        if (type(first) is not int or type(last) is not int or not 1 <= first <= last <= len(files)
                or any(p.suffix.lower() not in IMAGES for p in files)):
            raise PipelineError('SELECTION_INVALID', 'Invalid inclusive image range for ' + label,
                                chapter=label, available_pages=len(files))
        chosen = files[first-1:last]
        if seen.intersection(chosen):
            raise ValueError('Selection repeats an input page: ' + label)
        seen.update(chosen)
        labels.add(label.casefold())
        result.append((label, chosen))
    return result


def plan(args):
    job = args.job.resolve()
    source = args.input.resolve(strict=True)
    if source.is_dir() and job.is_relative_to(source):
        raise ValueError('Keep the job directory outside the source tree.')
    if not args.title.strip() or any(not author.strip() for author in args.author):
        raise ValueError('The series and each author must have a name.')
    if args.max_pages < 1 or args.max_mib < 1:
        raise ValueError('Page and size budgets must be positive.')
    chapters = []
    known = {}
    try:
        selection = read_json(args.selection) if getattr(args, 'selection', None) else None
    except (ValueError, UnicodeError) as exc:
        raise PipelineError('SELECTION_INVALID', 'Invalid chapter selection JSON.', reason='invalid_json') from exc
    if getattr(args, 'selection', None) and not isinstance(selection, list):
        raise ValueError('Expected a JSON array of chapter selections.')
    for index, (label, files) in enumerate(selected_chapters(source, selection, download_hashes=known), 1):
        entries = []
        for path in files:
            checksum = digest(path)
            if path in known and known[path] != checksum:
                raise ValueError('A downloaded page failed checksum verification: ' + str(path))
            entries.append({'file': str(path), 'sha256': checksum, 'bytes': path.stat().st_size})
        chapters.append({'number': index, 'label': label, 'files': entries})
    profile = {'schema_version': 1, 'operation': 'add', 'series': ebook_name(args.title),
               'authors': args.author, 'profile': args.profile, 'direction': args.direction,
               'crop': args.crop, 'upscale': args.upscale, 'max_pages': args.max_pages,
               'max_bytes': args.max_mib * 1024**2, 'chapters': chapters}
    if selection is not None:
        profile['selection'] = selection
    if getattr(args, 'engine', None):
        profile.update(upscale=True, engine=args.engine)
    previous = job / 'workflow.json'
    saved = read_profile(job) if previous.exists() else None
    if not saved or 'input' in saved:
        profile['input'] = str(source)
    if saved:
        # Its original digest binds the downstream receipts. Compare every live field
        # with the already verified, relocated plan before reusing that digest.
        profile['source_hash'] = saved['source_hash']
        if saved != profile:
            raise ValueError('The task configuration or source files changed. Use a new job directory.')
    else:
        profile['source_hash'] = sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
        allowed = {'.pipeline.lock'}
        if getattr(args, 'action', None) == 'fetch':
            allowed.update({'fetch.json', 'downloads'})
        if job.exists() and any(item.name not in allowed for item in job.iterdir()):
            raise ValueError('Use an empty directory for a new comic job.')
        write_json(previous, profile)
    print(json.dumps({'state': 'planned', 'chapters': len(chapters), 'job': str(job)}, ensure_ascii=False), flush=True)


def check_inputs(profile, *, legacy_readback=False):
    legacy_orders = set() if legacy_readback else None
    known = {}
    if 'input' in profile:
        live = [(label, [str(path) for path in files])
                for label, files in selected_chapters(Path(profile['input']), profile.get('selection'),
                                                       download_hashes=known, legacy_orders=legacy_orders)]
        expected = [(c['label'], [row['file'] for row in c['files']]) for c in profile['chapters']]
        if live != expected:
            raise ValueError('The chapter list or page order changed. Use a new job directory.')
    else:
        # Early plans recorded absolute pages but did not include the source directory.
        from kindletool.comics.source import CHAPTER, GROUP
        folders = {Path(r['file']).parent for c in profile['chapters'] for r in c['files']}
        for folder in folders:
            if (folder / CHAPTER).exists() or (folder.parent / GROUP).exists():
                source_chapters(folder, download_hashes=known, legacy_orders=legacy_orders)
    for chapter in profile['chapters']:
        for row in chapter['files']:
            if (known.get(Path(row['file']), row['sha256']) != row['sha256']
                    or digest(row['file']) != row['sha256']):
                raise ValueError('A source file changed after the job was planned: ' + row['file'])
    return bool(legacy_orders)


def convert_chapter(job, profile, chapter, render=None):
    stage = job / 'chapters' / f'{chapter["number"]:05d}'
    package = stage / 'output' / 'chapter.epub'
    proof = stage / 'conversion.json'
    if proof.exists():
        saved = read_json(proof)
        if (saved['inputs'] != chapter['files'] or digest(package) != saved['sha256'] or
                saved.get('source_hash', profile.get('source_hash')) != profile.get('source_hash')):
            raise ValueError('The cached chapter differs from its input or output receipt.')
        return package
    stage.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=stage, prefix='.work-') as scratch:
        fresh = render_chapter(Path(scratch), stage / 'conversion.log', profile, chapter, render)
        package.parent.mkdir(exist_ok=True)
        if package.exists():
            # A crash between the previous conversion and its receipt left an untrusted file.
            package.rename(package.with_name('unverified-' + uuid4().hex + '.epub'))
        fresh.rename(package)
    write_json(proof, {'inputs': chapter['files'], 'sha256': digest(package),
                       'source_hash': profile.get('source_hash')})
    return package


def render_chapter(stage, log_path, profile, chapter, render):
    input_dir = stage / 'input'
    input_dir.mkdir()
    first = Path(chapter['files'][0]['file'])
    if len(chapter['files']) == 1 and first.suffix.casefold() in PACKAGES:
        copied = input_dir / ('source' + first.suffix)
        shutil.copyfile(first, copied)
        if digest(copied) != chapter['files'][0]['sha256']:
            raise ValueError('The source package changed while staging.')
        source = copied
    else:
        from PIL import Image
        for index, row in enumerate(chapter['files'], 1):
            original = Path(row['file'])
            copied = input_dir / f'{index:06d}{original.suffix.lower()}'
            shutil.copyfile(original, copied)
            if digest(copied) != row['sha256']:
                raise ValueError('A source page changed while staging.')
            with Image.open(copied) as image:
                image.load()
                if getattr(image, 'n_frames', 1) != 1:
                    raise ValueError('Animated source pages require an explicit frame selection.')
        source = input_dir
    environment = {**os.environ, 'PYTHONIOENCODING': 'utf-8', 'TEMP':str(stage), 'TMP':str(stage)}
    if (TOOLS / '7zip' / '7z.exe').exists():
        environment['PATH'] = str(TOOLS / '7zip') + os.pathsep + environment.get('PATH', '')
    kcc = kcc_command()
    if profile['upscale']:
        from kindletool.comics.upscale import upscale_pages
        source = upscale_pages(ROOT, source, stage / 'upscale', kcc, environment, profile['profile'],
                               staged_images=source.is_dir(), engine=profile.get('engine', 'waifu2x'))
    output = stage / 'output'
    output.mkdir(exist_ok=True)
    options = ['--profile', profile['profile'], '--format', 'EPUB', '--nokepub', '--tempdir',
               '--cropping', str(profile['crop']), '--splitter', '1', '--title', chapter['label'],
               '--author', ' & '.join(profile['authors']), '--language', 'zh',
               '--output', str(output), '--filename', 'chapter', str(source)]
    with log_path.open('w', encoding='utf-8') as log:
        if render is None:
            subprocess.run([*kcc, *options], check=True, env=environment, stdout=log, stderr=subprocess.STDOUT)
        else:
            render(options, log)
    package = output / 'chapter.epub'
    if list(output.glob('*.epub')) != [package]:
        raise ValueError('KCC did not produce exactly one chapter EPUB. See ' + str(log_path))
    return package


def checked_build(job, profile=None, *, verify_files=False):
    """Bind the complete ordered build to the plan before reuse or a device write."""
    profile = profile or read_profile(job)
    finish = job / 'build-complete.json'
    if not finish.is_file():
        raise ValueError('Complete the build before installing books.')
    receipt = read_json(finish)
    results = job / 'build-results.json'
    payload = results.read_bytes()
    if 'results_sha256' in receipt and (receipt['source_hash'] != profile['source_hash']
            or sha256(payload).hexdigest() != receipt['results_sha256']):
        raise ValueError('The build receipt no longer matches the plan or the book list.')
    # Parse exactly the bytes that were checked, then expose their current locations.
    books = relocate(json.loads(payload.decode('utf-8-sig')))
    expected = [f'local/{c["number"]:05d}/{c["label"]}' for c in profile['chapters']]
    paths = [source['path'] for book in books for source in book['source_books']]
    if (not books or len(books) != receipt['books'] or len(expected) != receipt['source_files']
            or len({row['id'] for row in books}) != len(books) or paths != expected):
        raise ValueError('The build does not match the planned chapters and volumes.')
    for number, book in enumerate(books, 1):
        if (book['number'] != number or book['series'] != profile['series'] or not book.get('verified')
                or any(row['area'] != 'local' for row in book['source_books'])
                or book['source_paths'] != [row['path'] for row in book['source_books']]):
            raise ValueError('Refusing to use an incomplete or unrelated comic volume.')
        if verify_files:
            if digest(book['file']) != book['sha256']:
                raise ValueError('A compiled bundle differs from its verification receipt.')
            if 'cover_sha256' in book and digest(book['cover']) != book['cover_sha256']:
                raise PipelineError('VERIFY_FAILED', 'The compiled cover differs from its verification receipt.', reason='cover')
            for row in book['source_books']:
                if digest(row['local_file']) != row['sha256']:
                    raise ValueError('The cached chapter differs from its verification receipt.')
    return books


def build_job(job, workers=2):
    from kindletool.comics.kcc import batch_images
    started = perf_counter()
    profile = read_profile(job)
    check_inputs(profile)
    if (job / 'build-complete.json').exists() and 'results_sha256' in read_json(job / 'build-complete.json'):
        books = checked_build(job, profile, verify_files=True)
        summary = {'chapters': len(profile['chapters']), 'converted': 0, 'reused': len(profile['chapters']),
                   'image_workers': 0, 'verified_books': len(books), 'seconds': round(perf_counter() - started, 3)}
        write_json(job / 'build-metrics.json', summary)
        print(json.dumps(summary), flush=True)
        return
    pending = [c for c in profile['chapters']
               if not (job / 'chapters' / f'{c["number"]:05d}' / 'conversion.json').is_file()]
    images = [c['number'] for c in pending if Path(c['files'][0]['file']).suffix.lower() in IMAGES]
    # Reserve the GPU for just one Waifu2x process at a time.
    processes = batch_images(job, images, kcc_command(), 1 if profile['upscale'] else workers) if images else 0
    sources = []
    prepared_chapters = []
    for chapter in profile['chapters']:
        package = convert_chapter(job, profile, chapter)
        identity = {'files': [row['sha256'] for row in chapter['files']], 'label':chapter['label'],
                    'authors':profile['authors'], 'profile':profile['profile'],
                    'direction':profile['direction'], 'crop':profile['crop'], 'upscale':profile['upscale']}
        if profile.get('engine', 'waifu2x') != 'waifu2x':
            identity['engine'] = profile['engine']
        row = {'path': f'local/{chapter["number"]:05d}/{chapter["label"]}', 'area': 'local',
               'series': profile['series'], 'local_file': str(package), 'sha256': digest(package),
               'bytes': package.stat().st_size, 'encryption': 0, 'authors': profile['authors'],
               'identity_sha256':sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()}
        prepared = prepare_source(job, row)
        if (Path(chapter['files'][0]['file']).suffix.lower() in IMAGES
                and prepared['pages'] != len(chapter['files'])):
            raise ValueError('The converted page count differs from the input: ' + chapter['label'])
        prepared.update(label=chapter['label'], authors=profile['authors'], source=row)
        if prepared['pages'] > profile['max_pages'] or prepared['resource_bytes'] > profile['max_bytes']:
            raise PipelineError('CHAPTER_TOO_LARGE', 'A chapter exceeds the stability budget; split this source into smaller chapters.',
                                chapter=chapter['label'], pages=prepared['pages'], max_pages=profile['max_pages'],
                                max_bytes=profile['max_bytes'],
                                limit='pages' if prepared['pages'] > profile['max_pages'] else 'bytes')
        write_json(job / 'unpacked' / row['sha256'][:16] / 'source.json', prepared)
        sources.append(row)
        prepared_chapters.append(prepared)
    write_json(job / 'source-review.json', [{'series': profile['series'], 'files': sources}])
    (job / 'backup-index.jsonl').write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in sources), encoding='utf-8')
    write_json(job / 'backup-progress.json', {'state': 'all_books_archived', 'operation': 'add',
                                            'source_files_removed': 0})
    build(job, False, workers, workflow_sources=prepared_chapters)
    books = checked_build(job, profile)
    summary = {'chapters': len(sources), 'converted': len(pending), 'reused': len(sources) - len(pending),
               'image_workers': processes, 'verified_books': len(books), 'seconds': round(perf_counter() - started, 3)}
    write_json(job / 'build-metrics.json', summary)
    print(json.dumps(summary), flush=True)


def verify_inventory(books, installed, inventory, device_id, *, partial=False):
    expected = {row['id']: row for row in books}
    actual = {row['id'] for row in installed}
    if (len(actual) != len(installed) or not actual <= expected.keys() or
            (not partial and actual != expected.keys()) or inventory['device_id'] != device_id):
        raise ValueError('The installed volumes or device differ from the build.')
    sizes = {row['path']: row['bytes'] for row in inventory['books']}
    for row in installed:
        book = expected[row['id']]
        path = 'documents/KindleTool/' + book['series'] + '/' + Path(book['file']).name
        if (row['kindle_path'] != path or sizes.get(path) != book['bytes'] or row['bytes'] != book['bytes']
                or not row.get('cover_verified') or row['sha256'] != book['sha256']):
            raise PipelineError('VERIFY_FAILED', 'The independent device inventory or USB receipt differs from ' + book['title'],
                                reason='readback')


def checked_install(job):
    books = checked_build(job)
    audit = read_json(job / 'device-audit.json')
    complete = read_json(job / 'install-complete.json')
    if (audit['state'] != 'verified' or audit['device_id'] != complete['device_id']
            or complete['books'] != len(books) or complete['source_files'] != 0):
        raise ValueError('The USB installation lacks an independent device check.')
    installed = read_json(job / 'device-results.json')
    verify_inventory(books, installed, read_json(job / 'device-after.json'), complete['device_id'])
    return installed, complete['device_id']


def delivery_books(job):
    """Require the same source, receipt and native checks before a live operation."""
    from kindletool.comics.verification import native_books
    profile = read_profile(job)
    check_inputs(profile)
    return native_books(job, profile)


def install_job(job):
    from kindle import calibre, reading_device
    books = delivery_books(job)
    before = reading_device('inventory', '--limit', '0')
    if os.environ.get('KINDLETOOL_EXPECT_DEVICE', before['device_id']) != before['device_id']:
        raise ValueError('This job is already bound to a different device.')
    if os.environ.get('KINDLETOOL_EXPECT_DEVICE') and (job / 'build-results-before-repack.json').exists():
        raise ValueError('An earlier repack would change the approved removal scope.')
    expected = job / 'device-before.json'
    if expected.exists() and read_json(expected)['device_id'] != before['device_id']:
        raise ValueError('This job is already bound to a different device.')
    if not expected.exists():
        write_json(expected, before)
    if (job / 'device-results.json').exists():
        prior = read_json(job / 'device-results.json')
        verify_inventory(books, prior, before, before['device_id'], partial=True)
        if len(prior) == len(books) and (job / 'device-audit.json').exists():
            checked_install(job)
            link_reading_request(job, prior, before['device_id'])
            print(json.dumps({'previously_verified': len(prior), 'uploaded': 0}))
            return
    present = {row['path']: row['bytes'] for row in before['books']}
    required = 0
    for book in books:
        target = 'documents/KindleTool/' + book['series'] + '/' + Path(book['file']).name
        if target not in present:
            required += book['bytes']
        elif present[target] != book['bytes']:
            raise ValueError('A different file occupies the destination: ' + target)
    if required and before['free_bytes'] < required + 100_000_000:
        raise ValueError('Insufficient Kindle space for all remaining volumes and the free space reserve.')
    subprocess.run([calibre('calibre-debug'), '-e', str(CODE_ROOT / 'kindletool/device/transfer.py'),
                    '--', 'install', str(job)], check=True)
    after = reading_device('inventory', '--limit', '0')
    installed = read_json(job / 'device-results.json')
    verify_inventory(books, installed, after, before['device_id'])
    write_json(job / 'device-after.json', after)
    write_json(job / 'device-audit.json', {'state': 'verified', 'after_books': after['book_count'],
               'free_bytes': after['free_bytes'], 'device_id': after['device_id'], 'added_books': len(installed)})
    link_reading_request(job, *checked_install(job))


def link_reading_request(job, installed, device_id):
    """Complete an unnumbered series request after its bundle files pass USB checks."""
    from datetime import datetime, timezone
    import msvcrt
    from kindletool.library.reading import save_json, title_key, track_device_paths
    state = ROOT / 'reading' / 'state.json'
    state.parent.mkdir(parents=True, exist_ok=True)
    profile = read_json(job / 'workflow.json')
    with (state.parent / '.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            write_json(job / 'queue-link.json', {'state': 'pending_queue_lock'})
            return
        queue = read_json(state) if state.exists() else {'want': [], 'finished': []}
        paths = [row['kindle_path'] for row in installed]
        track_device_paths(queue, device_id, paths)
        linked = []
        for request in queue.get('want', []):
            if (request.get('number') is None and title_key(request['title']) == title_key(profile['series'])
                    and request['status'] != 'finished' and request.get('delivery') != 'local_only'):
                request.update(status='sent', sent_at=datetime.now(timezone.utc).isoformat(),
                    device_id=device_id, device_paths=paths, bundle_job=str(job))
                linked.append(request['id'])
        if linked or paths:
            save_json(state, queue)
        write_json(job / 'queue-link.json', {'state': 'linked' if linked else 'paths_tracked',
                                            'requests': linked, 'tracked_paths': len(paths)})


def plan_options(create, required):
    create.add_argument('--title', required=required)
    create.add_argument('--author', action='append', required=required)
    create.add_argument('--profile', choices=('KS', 'KS3', 'KSCS'), default='KS')
    create.add_argument('--direction', choices=('ltr', 'rtl'), default='ltr')
    create.add_argument('--crop', type=int, choices=(0, 1, 2), default=0)
    create.add_argument('--upscale', action='store_true')
    create.add_argument('--engine', choices=ENGINES, help='Enable selective 2x enhancement with this model')
    create.add_argument('--max-pages', type=int, default=900)
    create.add_argument('--max-mib', type=int, default=350)


def main(arguments=None):
    import msvcrt
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    for name in ('plan', 'prepare'):
        create = actions.add_parser(name, help='Plan local files' if name == 'plan' else 'Prepare a local edition')
        create.add_argument('--input', type=library_path, required=True)
        create.add_argument('--selection', type=library_path, help='Ordered JSON list of folders and inclusive page ranges')
        plan_options(create, True)
        if name == 'prepare':
            create.add_argument('--format', choices=('pdf', 'native'), default='pdf')
    verify = actions.add_parser('verify', help='Check existing artifacts and receipts without live access')
    verify.add_argument('--target', choices=('pdf', 'native', 'usb', 'tags'), required=True)
    fetch = actions.add_parser('fetch', help='Download a selected series and prepare native volumes or PDFs')
    fetch.add_argument('comic', help='Exact source identifier from manga search')
    fetch.add_argument('--group', default='default')
    fetch.add_argument('--limit', type=int, help='Select only the first N whole chapters from the group')
    fetch.add_argument('--image-workers', type=int, default=8)
    fetch.add_argument('--format', choices=('pdf', 'native'), default='native')
    plan_options(fetch, False)
    for action in ('build', 'pdf', 'install', 'tags', 'run', 'status', 'link-reading'):
        actions.add_parser(action)
    for action, command in actions.choices.items():
        if action in ('build', 'run', 'fetch', 'prepare', 'pdf'):
            command.add_argument('--workers', type=int, default=2)
        if action in ('run', 'fetch'):
            command.add_argument('--install', action='store_true')
            command.add_argument('--tags', action='store_true')
        command.add_argument('--job', type=library_path, required=True)
    args = parser.parse_args(arguments)
    job = args.job.resolve()
    if getattr(args, 'workers', 1) < 1 or getattr(args, 'image_workers', 1) < 1:
        parser.error('Worker counts must be positive.')
    if getattr(args, 'limit', None) is not None and args.limit < 1:
        parser.error('--limit must be positive')
    if getattr(args, 'max_pages', 1) < 1 or getattr(args, 'max_mib', 1) < 1:
        parser.error('Page and size budgets must be positive.')
    if (getattr(args, 'tags', False) and not args.install
            and not (job / 'install-complete.json').is_file()):
        parser.error('Use --install --tags together for a new job.')
    if getattr(args, 'format', None) == 'pdf' and (getattr(args, 'install', False) or getattr(args, 'tags', False)):
        parser.error('PDF preparation is local only.')
    if args.action in ('status', 'verify'):
        return execute(args, job)
    if args.action in ('plan', 'prepare', 'fetch'):
        if args.action != 'fetch' and job.is_relative_to(args.input.resolve(strict=True)):
            parser.error('Keep the job outside the input directory.')
        job.mkdir(parents=True, exist_ok=True)
    with (job / '.pipeline.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise ValueError('Another process is working on this job.') from error
        return execute(args, job)


def execute(args, job):
    if args.action == 'verify':
        from kindletool.comics.verification import verify
        try:
            result = verify(job, args.target)
        except (ValueError, OSError, KeyError, TypeError, IndexError, AttributeError, RuntimeError,
                struct.error, OverflowError) as exc:
            stage = 'verify_' + args.target
            failure = enrich(classify(exc, stage).outcome(), stage=stage)
            # Keep the original result shape for scripts consuming the legacy verifier.
            print(json.dumps({'schema_version': 1, 'state': 'failed', 'target': args.target,
                              'error': str(exc) if args.target != 'tags' else failure['error']['message'],
                              'issue': failure['error'], 'next_action': failure['next_action'],
                              'reply': failure['reply']}, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if args.action == 'fetch':
        from kindletool.comics.source import fetch_series
        if fetch_series(args):
            plan(args)
    if args.action in ('plan', 'prepare'):
        plan(args)
        if args.action == 'plan':
            return 0
    if args.action == 'pdf' or getattr(args, 'format', None) == 'pdf':
        from kindletool.comics.desktop import build_pdf
        books = build_pdf(job, args.workers)
        print(json.dumps({'state': 'ready_local', 'format': 'pdf', 'files': [b['file'] for b in books]},
                         ensure_ascii=False))
        return 0
    if args.action in ('build', 'run', 'fetch', 'prepare'):
        build_job(job, args.workers)
        if getattr(args, 'install', False):
            install_job(job)
        if getattr(args, 'tags', False):
            if not args.install:
                delivery_books(job)
            checked_install(job)
            from kindletool.library.bundle_account import apply_tags
            apply_tags(job, False)
    elif args.action == 'install':
        install_job(job)
    elif args.action == 'tags':
        delivery_books(job)
        checked_install(job)
        from kindletool.library.bundle_account import apply_tags
        apply_tags(job, False)
    elif args.action == 'link-reading':
        link_reading_request(job, *checked_install(job))
    else:
        for name in ('fetch.json', 'workflow.json', 'pdf-progress.json', 'desktop.json',
                     'build-progress.json', 'build-complete.json', 'build-metrics.json',
                     'device-progress.json', 'install-complete.json', 'device-audit.json',
                     'queue-link.json', 'tags-complete.json'):
            if (job / name).exists():
                value = read_json(job / name)
                if name == 'workflow.json':
                    value = {key: value[key] for key in ('series', 'direction', 'source_hash')}
                elif name == 'desktop.json':
                    value = {'books': len(value['books']), 'pages': sum(b['pages'] for b in value['books']),
                             'state': 'ready_local', 'source_hash': value['source_hash']}
                print(json.dumps({name: value}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
