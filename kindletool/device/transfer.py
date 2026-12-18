"""Inspect comic bundles and install them with Calibre's Windows MTP driver."""

import argparse
from contextlib import redirect_stdout
from datetime import datetime, timezone
from hashlib import file_digest, sha256
from io import BytesIO, StringIO
import json
import msvcrt
from pathlib import Path
import shutil
import struct
import sys
from time import sleep
from types import SimpleNamespace
from uuid import uuid4

from PIL import Image
from calibre.devices.kindle.driver import thumbnail_filename
from calibre.ebooks.mobi.reader.headers import MetadataHeader
from calibre.utils.logging import default_log


CODE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE_ROOT))
from kindletool.paths import ROOT, TOOLS
from kindletool.comics.bundles import read_json, write_json
from kindletool.device.mtp import Kindle, WindowsMTP, archive_book, device_hash, device_id, load_backup, send_file, verify_backup


def exth_fields(stream, offsets, number, file_size):
    ending = offsets[number + 1] if number + 1 < len(offsets) else file_size
    stream.seek(offsets[number])
    header = stream.read(ending - offsets[number])
    if header[16:20] != b'MOBI':
        raise ValueError('A compiled Kindle header is missing.')
    position = 16 + struct.unpack_from('>I', header, 20)[0]
    if header[position:position + 4] != b'EXTH':
        raise ValueError('A compiled Kindle metadata block is missing.')
    count = struct.unpack_from('>I', header, position + 8)[0]
    fields = {}
    position += 12
    for _ in range(count):
        kind, size = struct.unpack_from('>II', header, position)
        if size < 8 or position + size > len(header):
            raise ValueError('The compiled Kindle metadata is truncated.')
        fields[kind] = header[position + 8:position + size]
        position += size
    return fields


def verify(plan_path):
    plan = read_json(plan_path)
    stage = plan_path.parent
    candidate = stage / 'bundle.mobi'
    if candidate.stat().st_size > plan.get('max_output_bytes', float('inf')):
        raise ValueError('The compiled comic exceeds the configured stability budget; use smaller chapter groups.')
    with candidate.open('rb') as stream:
        digest = file_digest(stream, 'sha256').hexdigest()
        stream.seek(0)
        header = MetadataHeader(stream, default_log)
        if header.exth.mi.title != plan['title'] or header.exth.mi.authors != plan['authors']:
            raise ValueError('The compiled title or authors differ from the plan.')
        if header.exth.cdetype != 'PDOC' or header.encryption_type != 0:
            raise ValueError('The new comic is not an unencrypted personal document.')
        stream.seek(76)
        count = struct.unpack('>H', stream.read(2))[0]
        offsets = [struct.unpack('>I', stream.read(8)[:4])[0] for _ in range(count)]
        first = exth_fields(stream, offsets, 0, candidate.stat().st_size)
        kf8_number = struct.unpack('>I', first[121])[0] if 121 in first else 0
        kindle8 = exth_fields(stream, offsets, kf8_number, candidate.stat().st_size)
        expected = plan.get('reading_direction')
        if expected:
            mode = b'horizontal-lr' if expected == 'ltr' else b'horizontal-rl'
            for fields in (first, kindle8):
                if fields.get(525) != mode or fields.get(527) != expected.encode('ascii'):
                    raise ValueError('The compiled comic has the wrong page-turn direction.')
        if kindle8.get(122) != b'true' or kindle8.get(123) != b'comic':
            raise ValueError('The native Kindle comic layout is missing.')
        if kindle8.get(113, b'').decode('utf-8') != plan['id']:
            raise ValueError('The compiled comic has an unexpected document identifier.')
        cover_record = header.first_image_index + header.exth.cover_offset
        stream.seek(offsets[cover_record])
        cover_data = stream.read(offsets[cover_record + 1] - offsets[cover_record])
        with Image.open(BytesIO(cover_data)) as cover:
            cover.load()
            if min(cover.size) < 100:
                raise ValueError('The compiled cover is unexpectedly small.')
        stream.seek(0)
        thumbnail = thumbnail_filename(stream)
        if not thumbnail or not thumbnail.endswith('_PDOC_portrait.jpg'):
            raise ValueError('The Kindle cover thumbnail key is missing.')
        decoded = 0
        maximum = [0, 0]
        for number, offset in enumerate(offsets):
            stream.seek(offset)
            magic = stream.read(8)
            if not (magic.startswith(b'\xff\xd8') or magic.startswith(b'\x89PNG') or magic.startswith(b'GIF8')):
                continue
            ending = offsets[number + 1] if number + 1 < count else candidate.stat().st_size
            stream.seek(offset)
            with Image.open(BytesIO(stream.read(ending - offset))) as image:
                image.load()
                maximum[0] = max(maximum[0], image.width)
                maximum[1] = max(maximum[1], image.height)
                decoded += 1
        if not decoded:
            raise ValueError('The compiled comic contains no readable images.')
    sys.path.insert(0, str(TOOLS / 'kindleunpack'))
    from lib.mobi_sectioner import Sectionizer
    from lib.mobi_header import MobiHeader
    from lib.mobi_ncx import ncxExtract
    with redirect_stdout(StringIO()):
        section = Sectionizer(str(candidate))
        native_header = MobiHeader(section, kf8_number)
        navigation = ncxExtract(native_header, None)
        navigation.parseNCX()
    labels = [row['text'] for row in navigation.indx_data]
    if labels != [source['label'] for source in plan['sources']]:
        raise ValueError('The native Kindle table of contents differs from the source sequence.')
    cover_path = stage / 'cover.bin'
    cover_path.write_bytes(cover_data)
    output = ROOT / 'ready' / plan['series'] / '合订整理' / (plan['title'] + '.mobi')
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        with output.open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != digest:
                raise ValueError('A different comic occupies the local output filename.')
    else:
        temporary = output.with_name('.' + output.name + '.' + uuid4().hex + '.partial')
        shutil.copyfile(candidate, temporary)
        temporary.rename(output)
    result = {key: plan[key] for key in ('id', 'series', 'number', 'title', 'authors', 'pages')}
    result.update(file=str(output), sha256=digest, bytes=output.stat().st_size,
                  source_paths=[source['source']['path'] for source in plan['sources']],
                  source_books=[source['source'] for source in plan['sources']],
                  cover=str(cover_path), cover_sha256=sha256(cover_data).hexdigest(),
                  thumbnail=thumbnail, decoded_images=decoded,
                  maximum_image=maximum, native_chapters=labels, verified=True)
    write_json(stage / 'verified.json', result)
    print(json.dumps({key: result[key] for key in ('title', 'authors', 'pages', 'bytes', 'decoded_images')},
                     ensure_ascii=False))


class CoverKindle(Kindle):
    def is_folder_ignored(self, storage_or_storage_id, path, ignored_folders=None):
        if path and path[0].casefold() == 'system':
            return len(path) > 1 and path[1].casefold() != 'thumbnails'
        if path and path[0].casefold() == 'amazon-cover-bug':
            return False
        return super().is_folder_ignored(storage_or_storage_id, path, ignored_folders)


def send_cover(device, storage, folder, bundle):
    book = Path(bundle['file'])
    with Image.open(bundle['cover']) as source:
        image = source.convert('RGB')
        image.thumbnail((420, 600), Image.Resampling.LANCZOS)
        with BytesIO() as stream:
            image.save(stream, 'JPEG', quality=90, optimize=True)
            data = stream.getvalue()
    with book.open('rb') as content:
        device.upload_kindle_thumbnail(folder, tuple(folder.mtp_relpath) + (book.name.lower(),), storage,
                                       SimpleNamespace(thumbnail=(image.width, image.height, data)), content)
    thumbnail = storage.find_path(('system', 'thumbnails', bundle['thumbnail']))
    if thumbnail is None or thumbnail.size != len(data) or device_hash(device, thumbnail) != sha256(data).hexdigest():
        raise ValueError('The book cover failed USB readback.')


def install_bundle(device, storage, bundle, fingerprint):
    if not bundle['verified']:
        raise ValueError('The bundle has not passed native Kindle verification.')
    for source in bundle['source_books']:
        if source.get('area') == 'local':
            continue
        if source.get('encryption') != 0 or source['area'] != 'downloads':
            raise ValueError('This replacement source is not a verified personal comic download.')
        backup = Path(source['backup'])
        manifest = load_backup(backup, fingerprint, source['path'])
        verify_backup(backup, manifest)
        if manifest[0]['sha256'] != source['sha256']:
            raise ValueError('The archived source checksum differs from the replacement plan.')
        present = storage.find_path(tuple(source['path'].split('/')))
        if present is not None and (present.size != source['bytes'] or not present.can_delete or present.is_system
                                    or device_hash(device, present) != source['sha256']):
            raise ValueError('A source download cannot be safely replaced: ' + source['path'])
    docs = storage.folder_named('documents')
    managed = device.create_folder(docs, 'KindleTool')
    folder = device.create_folder(managed, bundle['series'])
    book = Path(bundle['file'])
    present = folder.file_named(book.name)
    if present is None and device.free_space()[0] < bundle['bytes'] + 100_000_000:
        raise ValueError('The Scribe lacks space to verify this replacement before cleanup.')
    send_file(device, folder, book.name, book, bundle['sha256'])
    send_cover(device, storage, folder, bundle)
    removed = []
    for source in bundle['source_books']:
        if source.get('area') == 'local':
            continue
        present = storage.find_path(tuple(source['path'].split('/')))
        if present is not None:
            device.delete_file_or_folder(present)
        if storage.find_path(tuple(source['path'].split('/'))) is not None:
            raise ValueError('A replaced source download is still present.')
        removed.append(source['path'])
    return {'id': bundle['id'], 'series': bundle['series'], 'number': bundle['number'],
            'title': bundle['title'], 'kindle_path': '/'.join((*folder.full_path[1:], book.name)),
            'sha256': bundle['sha256'], 'bytes': bundle['bytes'], 'pages': bundle['pages'],
            'authors': bundle['authors'], 'cover_verified': True, 'removed_sources': removed}


def retire_previous_bundles(device, storage, job, snapshot, completed):
    previous = job / 'build-results-before-repack.json'
    if not previous.exists():
        return
    current_paths = {row['kindle_path'] for row in completed.values()}
    handled_sources = {path for row in completed.values() for path in row['removed_sources']}
    initial_paths = {row['path'] for row in snapshot['books']}
    retired_file = job / 'retired-results.json'
    retired = read_json(retired_file) if retired_file.exists() else []
    for bundle in read_json(previous):
        path = 'documents/KindleTool/' + bundle['series'] + '/' + Path(bundle['file']).name
        if path in current_paths or not set(bundle['source_paths']).issubset(handled_sources):
            continue
        if path in initial_paths:
            raise ValueError('A previous bundle filename belongs to the initial library.')
        present = storage.find_path(tuple(path.split('/')))
        if present is None:
            continue
        archive_id = f'{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid4().hex[:8]}'
        result = archive_book(device, present, path, archive_id, 'remove')
        retired.append({'path': path, 'backup': result['backup']})
        write_json(retired_file, retired)


def install(job, watch):
    if (job / 'workflow.json').exists():
        from kindletool.comics.workflow import checked_build
        checked_build(job)
    while read_json(job / 'backup-progress.json')['state'] != 'all_books_archived':
        if not watch:
            raise ValueError('Complete the original library archive before replacing books.')
        sleep(20)
    snapshot = read_json(job / 'device-before.json')
    receipt = job / 'device-results.json'
    completed = {row['id']: row for row in read_json(receipt)} if receipt.exists() else {}
    with (ROOT / '.device.lock').open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        device = CoverKindle(None)
        device.startup()
        try:
            if device.wpd_error:
                raise ValueError(str(device.wpd_error))
            connected = [path for path in device.wpd.enumerate_devices() if 'vid_1949' in path.casefold()]
            if len(connected) != 1:
                raise ValueError('Connect one Scribe in USB file-transfer mode.')
            WindowsMTP.open(device, connected[0], None)
            if device_id(device) != snapshot['device_id']:
                raise ValueError('The connected Kindle differs from the archived library.')
            storage = device.filesystem_cache.entries[0]
            while True:
                result_file = job / 'build-results.json'
                bundles = read_json(result_file) if result_file.exists() else []
                for bundle in bundles:
                    if bundle['id'] in completed:
                        continue
                    result = install_bundle(device, storage, bundle, snapshot['device_id'])
                    completed[result['id']] = result
                    write_json(receipt, list(completed.values()))
                    progress = {'installed': len(completed), 'removed_source_files': sum(
                        len(row['removed_sources']) for row in completed.values()),
                        'free_bytes': device.free_space()[0], 'last': result['title']}
                    write_json(job / 'device-progress.json', progress)
                    print(json.dumps(progress, ensure_ascii=False), flush=True)
                finished = job / 'build-complete.json'
                if (finished.exists() and bundles and len(completed) == read_json(finished)['books']
                        and set(completed) == {row['id'] for row in bundles}
                        and all(completed[row['id']]['sha256'] == row['sha256'] for row in bundles)):
                    retire_previous_bundles(device, storage, job, snapshot, completed)
                    write_json(job / 'install-complete.json', {'books': len(completed), 'source_files': sum(
                        len(row['removed_sources']) for row in completed.values()), 'device_id': snapshot['device_id']})
                    break
                if not watch:
                    raise ValueError('The installation does not match the completed build.')
                sleep(20)
        finally:
            device.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('verify', 'install'))
    parser.add_argument('path', type=Path)
    parser.add_argument('--watch', action='store_true')
    args = parser.parse_args()
    if args.action == 'verify':
        verify(args.path.resolve(strict=True))
    else:
        install(args.path.resolve(strict=True), args.watch)


if __name__ == '__main__':
    main()
