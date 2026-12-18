"""Normalize native comic page-turn direction without changing page content."""

import argparse
from copy import deepcopy
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
from uuid import uuid4

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from kindle import calibre
from kindletool.comics.bundles import ROOT, read_json, write_json
from kindletool.paths import CODE_ROOT


def digest(path):
    with Path(path).open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def inspect(path):
    path = Path(path)
    with path.open('rb') as stream:
        stream.seek(76)
        count_data = stream.read(2)
        if len(count_data) != 2:
            raise ValueError('Truncated PalmDB header.')
        count = struct.unpack('>H', count_data)[0]
        offsets = [struct.unpack('>I', stream.read(8)[:4])[0] for _ in range(count)]

        def header(index):
            end = offsets[index + 1] if index + 1 < count else path.stat().st_size
            stream.seek(offsets[index])
            data = stream.read(end - offsets[index])
            if len(data) < 40 or data[16:20] != b'MOBI' or struct.unpack_from('>H', data, 12)[0] != 0:
                raise ValueError('Expected an unencrypted native MOBI header.')
            position = 16 + struct.unpack_from('>I', data, 20)[0]
            if data[position:position + 4] != b'EXTH':
                raise ValueError('Missing native comic metadata.')
            total = struct.unpack_from('>I', data, position + 8)[0]
            position += 12
            fields = {}
            for _ in range(total):
                kind, length = struct.unpack_from('>II', data, position)
                if length < 8 or position + length > len(data):
                    raise ValueError('Invalid native metadata record length.')
                fields.setdefault(kind, []).append({'value': data[position + 8:position + length],
                                                     'offset': offsets[index] + position + 8})
                position += length
            return fields

        first = header(0)
        kf8_index = struct.unpack('>I', first[121][0]['value'])[0] if 121 in first else 0
        headers = [first] if kf8_index == 0 else [first, header(kf8_index)]
    identities = set()
    modes = []
    for fields in headers:
        for key in (113, 501, 525, 527):
            if len(fields.get(key, [])) != 1:
                raise ValueError(f'Expected one native metadata field {key}.')
        if fields[501][0]['value'] != b'PDOC' or fields.get(123, [{}])[0].get('value') != b'comic':
            raise ValueError('Direction changes require a personal fixed-layout comic.')
        identities.add(fields[113][0]['value'].decode('utf-8'))
        mode = fields[525][0]['value'].decode('utf-8')
        direction = fields[527][0]['value'].decode('utf-8')
        if (mode, direction) not in (('horizontal-lr', 'ltr'), ('horizontal-rl', 'rtl')):
            raise ValueError('Unsupported or inconsistent native reading direction.')
        modes.append(direction)
    if len(identities) != 1:
        raise ValueError('The MOBI and KF8 document identities differ.')
    return {'id': identities.pop(), 'directions': modes, 'headers': headers, 'record_offsets': offsets}


def patch(source, destination, direction, expected_sha):
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve() or destination.exists():
        raise ValueError('Use a new output file; preserve the original comic.')
    if digest(source) != expected_sha:
        raise ValueError('The source checksum changed before preparing the direction update.')
    before = inspect(source)
    replacements = {525: b'horizontal-lr' if direction == 'ltr' else b'horizontal-rl',
                    527: direction.encode('ascii')}
    if direction not in ('ltr', 'rtl'):
        raise ValueError('Use ltr or rtl.')
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + '.' + uuid4().hex + '.partial')
    shutil.copyfile(source, temporary)
    ranges = []
    with temporary.open('r+b') as stream:
        for fields in before['headers']:
            for kind, value in replacements.items():
                field = fields[kind][0]
                if len(field['value']) != len(value):
                    raise ValueError('A direction update must keep metadata record lengths unchanged.')
                stream.seek(field['offset'])
                stream.write(value)
                ranges.append((field['offset'], field['offset'] + len(value)))
    after = inspect(temporary)
    if after['id'] != before['id'] or after['record_offsets'] != before['record_offsets']:
        raise ValueError('The direction update changed the book identity or native record offsets.')
    if set(after['directions']) != {direction} or temporary.stat().st_size != source.stat().st_size:
        raise ValueError('The updated direction or file length is incorrect.')
    changed = 0
    position = 0
    with source.open('rb') as original, temporary.open('rb') as updated:
        while True:
            left, right = original.read(1024 * 1024), updated.read(1024 * 1024)
            if not left and not right:
                break
            if len(left) != len(right):
                raise ValueError('The direction update changed native content length.')
            if left != right:
                for index, (old, new) in enumerate(zip(left, right)):
                    if old != new:
                        absolute = position + index
                        if not any(start <= absolute < end for start, end in ranges):
                            raise ValueError('Data outside the direction fields was modified.')
                        changed += 1
            position += len(left)
    temporary.replace(destination)
    return {'id': before['id'], 'source': str(source.resolve()), 'source_sha256': expected_sha,
            'file': str(destination.resolve()), 'sha256': digest(destination),
            'bytes': destination.stat().st_size, 'direction': direction,
            'changed_bytes': changed, 'content_outside_direction_fields_unchanged': True}


def prepare(job, library_job, direction):
    job.mkdir(parents=True, exist_ok=True)
    if (job / 'direction-prepared.json').exists():
        existing = read_json(job / 'direction-plan.json')
        if existing['direction'] != direction or Path(existing['library_job']) != library_job:
            raise ValueError('Use a new task directory for a different direction or library.')
        for row in existing['books']:
            if digest(row['file']) != row['sha256'] or digest(row['source']) not in (row['source_sha256'], row['sha256']):
                raise ValueError('A prepared update or its source changed after verification.')
        print(json.dumps({'reused_prepared_direction_updates': len(existing['books'])}), flush=True)
        return
    snapshot = read_json(library_job / 'device-after.json')
    from kindletool.library.bundle_account import local_books
    rows = local_books(library_job)
    output = []
    result_file = job / 'direction-plan.json'
    previous = read_json(result_file).get('books', []) if result_file.exists() else []
    cached = {row['id']: row for row in previous}
    for row in rows:
        metadata = inspect(row['file'])
        if metadata['id'] != row['id']:
            raise ValueError('A library file has a different document identity.')
        if set(metadata['directions']) == {direction}:
            continue
        matches = [book for book in snapshot['books'] if Path(book['path']).name == Path(row['file']).name
                   and book['path'].startswith('documents/KindleTool/')]
        if len(matches) != 1:
            raise ValueError('A source comic does not have one exact managed device path.')
        if row['id'] in cached:
            result = cached[row['id']]
            if result['source_sha256'] != row['sha256'] or digest(result['file']) != result['sha256']:
                raise ValueError('A prepared direction update changed after verification.')
        else:
            target = job / 'ready' / row['series'] / Path(row['file']).name
            result = patch(row['file'], target, direction, row['sha256'])
            result.update(title=row['title'], series=row['series'], number=row['number'],
                          authors=row['authors'], cover=row['cover'], thumbnail=row['thumbnail'],
                          kindle_path=matches[0]['path'])
        output.append(result)
        write_json(result_file, {'device_id': snapshot['device_id'], 'direction': direction,
                                'library_job': str(library_job), 'books': output})
        print(json.dumps({'prepared_direction': len(output), 'title': row['title']}, ensure_ascii=False), flush=True)
    write_json(job / 'direction-prepared.json', {'books': len(output), 'direction': direction,
               'bytes': sum(row['bytes'] for row in output), 'total_library_comics': len(rows)})


def commit_current_files(job, plan):
    changed = {row['id']: row for row in plan['books']}
    ready = (ROOT / 'ready').resolve()
    snapshots = job / 'state-before'
    snapshots.mkdir(exist_ok=True)
    for row in changed.values():
        target = Path(row['source']).resolve()
        if not target.is_relative_to(ready):
            raise ValueError('Only generated ready files can receive the verified direction update.')
        current_digest = digest(target)
        if current_digest not in (row['source_sha256'], row['sha256']):
            raise ValueError('A local ready file changed during the device update.')
        original = job / 'original-ready' / row['id'] / target.name
        original.parent.mkdir(parents=True, exist_ok=True)
        if not original.exists():
            if current_digest != row['source_sha256']:
                raise ValueError('The original local file must be retained before updating its ready path.')
            try:
                os.link(target, original)
            except OSError:
                temporary_original = original.with_name(original.name + '.' + uuid4().hex + '.partial')
                shutil.copyfile(target, temporary_original)
                temporary_original.replace(original)
        if digest(original) != row['source_sha256']:
            raise ValueError('The retained original file failed its checksum check.')
        row['original_local_file'] = str(original)
        if current_digest != row['sha256']:
            temporary = target.with_name(target.name + '.' + uuid4().hex + '.partial')
            shutil.copyfile(row['file'], temporary)
            temporary.replace(target)
    library_job = Path(plan['library_job'])
    paths = [library_job / 'build-results.json', library_job / 'device-results.json',
             library_job / 'additional-books.json']
    for path in paths:
        if not path.exists():
            continue
        rows = read_json(path)
        backup = snapshots / path.name
        if not backup.exists():
            old_rows = deepcopy(rows)
            for value in old_rows:
                identifier = value.get('id') or value.get('thumbnail', '').removeprefix('thumbnail_').removesuffix('_PDOC_portrait.jpg')
                if identifier in changed and 'file' in value:
                    value['file'] = changed[identifier]['original_local_file']
            write_json(backup, old_rows)
        for value in rows:
            identifier = value.get('id') or value.get('thumbnail', '').removeprefix('thumbnail_').removesuffix('_PDOC_portrait.jpg')
            if identifier in changed:
                row = changed[identifier]
                value.update(sha256=row['sha256'], reading_direction=plan['direction'],
                             direction_update_job=str(job), source_sha256_before_direction=row['source_sha256'])
        write_json(path, rows)
    for identifier, row in changed.items():
        stage = library_job / 'bundles' / identifier
        proof_path = stage / 'verified.json'
        if proof_path.exists():
            proof = read_json(proof_path)
            if not (stage / 'verified-before-ltr.json').exists():
                old_proof = deepcopy(proof)
                old_proof['file'] = row['original_local_file']
                write_json(stage / 'verified-before-ltr.json', old_proof)
            proof.update(sha256=row['sha256'], reading_direction=plan['direction'],
                         direction_update_job=str(job), source_sha256_before_direction=row['source_sha256'])
            write_json(proof_path, proof)
            candidate = stage / 'bundle.mobi'
            if candidate.exists() and digest(candidate) in (row['source_sha256'], row['sha256']):
                temporary = candidate.with_name(candidate.name + '.' + uuid4().hex + '.partial')
                shutil.copyfile(row['file'], temporary)
                temporary.replace(candidate)
    for path in (library_job / 'local-tag-plan.json', ROOT / 'catalog' / '本地合订本标签.json'):
        if not path.exists():
            continue
        data = read_json(path)
        for value in data['books']:
            if value['id'] in changed:
                value.update(sha256=changed[value['id']]['sha256'], reading_direction=plan['direction'])
        write_json(path, data)
    write_json(job / 'direction-plan.json', plan)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'install', 'status'))
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--library-job', type=Path)
    parser.add_argument('--direction', choices=('ltr', 'rtl'), default='ltr')
    args = parser.parse_args()
    job = args.job.resolve()
    if args.action == 'prepare':
        if args.library_job is None:
            parser.error('--library-job is required for prepare')
        prepare(job, args.library_job.resolve(strict=True), args.direction)
    elif args.action == 'install':
        subprocess.run([calibre('calibre-debug'), '-e', str(CODE_ROOT / 'kindletool/device/direction.py'),
                        '--', str(job)], check=True, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    else:
        for name in ('direction-prepared.json', 'direction-progress.json', 'direction-complete.json'):
            if (job / name).exists():
                print(json.dumps({name: read_json(job / name)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
