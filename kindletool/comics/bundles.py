"""Prepare and combine existing personal comics for Kindle Scribe."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import defaultdict
from hashlib import file_digest
from html import escape
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import sleep
from uuid import NAMESPACE_URL, uuid4, uuid5
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_STORED


if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from kindletool.library.catalog import comic_order_key
from kindle import calibre


from kindletool.paths import CODE_ROOT, ROOT, TOOLS, relocate
NS = {'opf': 'http://www.idpf.org/2007/opf', 'dc': 'http://purl.org/dc/elements/1.1/'}


def read_json(path, *, raw=False):
    """Map library paths in memory. Verify signed or hashed plans in raw form first."""
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    return value if raw else relocate(value)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.partial')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def backup_rows(job, *, raw=False):
    path = job / 'backup-index.jsonl'
    if not path.exists():
        return []
    data = path.read_text(encoding='utf-8')
    lines = data.splitlines()
    if lines and not data.endswith('\n'):
        lines.pop()
    rows = [json.loads(line) for line in lines]
    return rows if raw else relocate(rows)


def selected_sources(job):
    review = read_json(job / ('source-review.json' if (job / 'source-review.json').exists() else 'cloud-review.json'))
    return {book['path']: series['series'] for series in review for book in series['files']}


def resource_path(directory, href):
    filename = directory / unquote(href.split('#', 1)[0])
    resolved = filename.resolve(strict=True)
    if not resolved.is_relative_to(directory.resolve()):
        raise ValueError('A book resource escapes its package folder.')
    return resolved


def prepare_source(job, entry):
    stage = job / 'unpacked' / entry['sha256'][:16]
    proof = stage / 'source.json'
    if proof.exists():
        existing = read_json(proof)
        if existing['source']['sha256'] == entry['sha256']:
            return existing
        raise ValueError('An unpacking folder belongs to another source.')
    if entry.get('encryption') != 0:
        raise ValueError('The source cannot be prepared as an unencrypted personal comic.')
    source = Path(entry['local_file'])
    with source.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != entry['sha256']:
            raise ValueError('The archived source failed checksum verification.')
    stage.mkdir(parents=True, exist_ok=True)
    if source.suffix.casefold() == '.epub':
        from kindletool.comics.workflow import extract_epub
        packages = [extract_epub(source, stage / 'book')]
    else:
        with (stage / 'unpack.log').open('w', encoding='utf-8') as log:
            subprocess.run([sys.executable, str(TOOLS / 'kindleunpack' / 'lib' / 'kindleunpack.py'),
                            str(source), str(stage / 'book')], check=True, stdout=log, stderr=subprocess.STDOUT)
        packages = list((stage / 'book').glob('mobi8/OEBPS/*.opf'))
    if len(packages) != 1:
        raise ValueError('The source did not produce one KF8 package.')
    opf = packages[0]
    package = ET.parse(opf).getroot()
    metadata = {item.get('name'): item.get('content') for item in package.findall('opf:metadata/opf:meta', NS)}
    if metadata.get('fixed-layout') != 'true' or metadata.get('book-type') != 'comic':
        raise ValueError('The source requires a separate fixed-layout conversion.')
    manifest = {item.get('id'): dict(item.attrib) for item in package.findall('opf:manifest/opf:item', NS)}
    spine = [dict(item.attrib) for item in package.findall('opf:spine/opf:itemref', NS)]
    if not spine or any(item['idref'] not in manifest for item in spine):
        raise ValueError('The source reading order is incomplete.')
    resources = {}
    for item_id, item in manifest.items():
        resources[item_id] = str(resource_path(opf.parent, item['href']))
    cover_id = metadata.get('cover')
    if cover_id not in resources:
        raise ValueError('The source does not identify an embedded cover.')
    authors = [value.text for value in package.findall('opf:metadata/dc:creator', NS) if value.text]
    if not authors or authors == ['Unknown']:
        raise ValueError('The source needs its author identified.')
    title = package.findtext('opf:metadata/dc:title', namespaces=NS)
    result = {'source': entry, 'opf': str(opf), 'title': title,
              'label': title.partition(' - ')[2] or title, 'authors': authors,
              'language': package.findtext('opf:metadata/dc:language', default='zh', namespaces=NS),
              'metadata': metadata, 'manifest': manifest, 'spine': spine, 'resources': resources,
              'pages': len(spine), 'cover': resources[cover_id],
              'resource_bytes': sum(Path(path).stat().st_size for path in resources.values())}
    write_json(proof, result)
    return result


def prepare(job, watch):
    selected = selected_sources(job)
    completed = {}
    for path in (job / 'unpacked').glob('*/source.json'):
        result = read_json(path)
        completed[result['source']['path']] = result
    errors = {}
    while True:
        available = [row for row in backup_rows(job) if row['path'] in selected
                     and row['path'] not in completed and row['path'] not in errors]
        with ThreadPoolExecutor(max_workers=3) as workers:
            futures = [(row, workers.submit(prepare_source, job, row)) for row in available]
            for row, future in futures:
                try:
                    completed[row['path']] = future.result()
                except Exception as error:
                    errors[row['path']] = str(error)
                write_json(job / 'prepare-progress.json', {'prepared': len(completed), 'total': len(selected),
                                                         'errors': errors})
        print(json.dumps({'prepared': len(completed), 'total': len(selected), 'errors': len(errors)}), flush=True)
        backup_progress = job / 'backup-progress.json'
        finished_backup = backup_progress.exists() and read_json(backup_progress)['state'] == 'all_books_archived'
        if not watch or finished_backup:
            break
        sleep(20)
    if errors:
        raise ValueError(f'{len(errors)} source books need attention. See prepare-progress.json.')
    if watch and len(completed) != len(selected):
        raise ValueError('The selected source inventory is incomplete.')
    return sorted(completed.values(), key=lambda entry: (entry['source']['series'], comic_order_key(entry['label'])))


def volume_label(sources):
    first, last = sources[0]['label'], sources[-1]['label']
    if first == last:
        return first
    pattern = r'^(?:第\s*)?([卷巻冊册話话])\s*(\d+(?:\.\d+)?)(?:[-－~～至](\d+(?:\.\d+)?))?'
    beginning, ending = re.match(pattern, first), re.match(pattern, last)
    if beginning and ending and beginning[1] == ending[1]:
        return beginning[1] + beginning[2] + '-' + (ending[3] or ending[2])
    return first + '至' + last


def plan_series(name, sources, max_pages=900, max_bytes=350 * 1024 * 1024, *, ordered=False):
    if not ordered:
        sources = sorted(sources, key=lambda book: comic_order_key(book['label']))
    groups = []
    current = []
    size = pages = 0
    current_format = None
    for source in sources:
        metadata = source['metadata']
        source_format = metadata.get('primary-writing-mode')
        exceeds_budget = pages + source['pages'] > max_pages or size + source['resource_bytes'] > max_bytes
        if current and (exceeds_budget or source_format != current_format):
            groups.append(current)
            current, size, pages = [], 0, 0
        current.append(source)
        size += source['resource_bytes']
        pages += source['pages']
        current_format = source_format
    if current:
        groups.append(current)
    plans = []
    for number, group in enumerate(groups, 1):
        title = f'{name} - {number:02d} {volume_label(group)}'
        identity = str(uuid5(NAMESPACE_URL, 'kindletool.bundle.v1|' + title + '|' + '|'.join(
            source['source'].get('identity_sha256', source['source']['sha256']) for source in group)))
        authors = list(dict.fromkeys(author for source in group for author in source['authors']))
        plans.append({'id': identity, 'series': name, 'number': number, 'title': title,
                      'authors': authors, 'sources': group, 'pages': sum(source['pages'] for source in group),
                      'metadata': dict(group[0]['metadata']), 'language': group[0]['language']})
    return plans


def merge_package(plan, path):
    metadata = dict(plan['metadata'])
    preferences = ROOT / 'catalog' / 'reading-preferences.json'
    selected = plan.get('reading_direction')
    if selected is None and preferences.exists():
        selected = read_json(preferences).get('page_progression')
    if selected in ('ltr', 'rtl'):
        metadata['primary-writing-mode'] = 'horizontal-lr' if selected == 'ltr' else 'horizontal-rl'
    mode = metadata.get('primary-writing-mode', 'horizontal-lr')
    direction = 'rtl' if mode.endswith('-rl') else 'ltr'
    manifest = ['<item id="bundle_ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>']
    spine = []
    navigation = []
    cover_id = None
    guide = None
    with ZipFile(path, 'w', compression=ZIP_STORED) as archive:
        archive.writestr('mimetype', 'application/epub+zip')
        archive.writestr('META-INF/container.xml', '<?xml version="1.0" encoding="utf-8"?>'
                        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
                        'media-type="application/oebps-package+xml"/></rootfiles></container>')
        for number, source in enumerate(plan['sources'], 1):
            prefix = f'v{number:04d}'
            source_root = Path(source['opf']).parent
            for item_id, item in source['manifest'].items():
                local = Path(source['resources'][item_id])
                relative = local.relative_to(source_root).as_posix()
                destination = prefix + '/' + relative
                archive.write(local, 'OEBPS/' + destination)
                manifest.append(f'<item id="{prefix}_{escape(item_id, quote=True)}" '
                                f'href="{escape(destination, quote=True)}" '
                                f'media-type="{escape(item["media-type"], quote=True)}"/>')
            for reference in source['spine']:
                attributes = {**reference, 'idref': prefix + '_' + reference['idref']}
                serialized = ' '.join(f'{key}="{escape(value, quote=True)}"' for key, value in attributes.items())
                spine.append('<itemref ' + serialized + '/>')
            first_page = source['manifest'][source['spine'][0]['idref']]['href']
            target = prefix + '/' + first_page
            navigation.append((source['label'], target))
            if number == 1:
                cover_id = prefix + '_' + source['metadata']['cover']
                guide = target
        title = escape(plan['title'])
        authors = ''.join('<dc:creator>' + escape(author) + '</dc:creator>' for author in plan['authors'])
        kindle_metadata = {key: metadata[key] for key in ('fixed-layout', 'book-type', 'zero-gutter',
                           'zero-margin', 'primary-writing-mode', 'orientation-lock', 'original-resolution')
                           if key in metadata}
        kindle_metadata['cover'] = cover_id
        fields = ''.join(f'<meta name="{key}" content="{escape(value, quote=True)}"/>'
                         for key, value in kindle_metadata.items())
        opf = ('<?xml version="1.0" encoding="utf-8"?>'
               '<package version="2.0" xmlns="http://www.idpf.org/2007/opf" unique-identifier="uid">'
               '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
               f'<dc:identifier id="uid">urn:uuid:{plan["id"]}</dc:identifier>'
               f'<dc:title>{title}</dc:title>{authors}<dc:language>{escape(plan["language"])}</dc:language>'
               f'<dc:contributor>KindleTool</dc:contributor>{fields}</metadata><manifest>'
               + ''.join(manifest) + '</manifest>'
               f'<spine toc="bundle_ncx" page-progression-direction="{direction}">'
               + ''.join(spine) + '</spine>'
               f'<guide><reference type="cover" title="Cover" href="{escape(guide, quote=True)}"/></guide></package>')
        archive.writestr('OEBPS/content.opf', opf)
        points = ''.join(f'<navPoint id="n{number}" playOrder="{number}"><navLabel><text>{escape(label)}</text>'
                         f'</navLabel><content src="{escape(target, quote=True)}"/></navPoint>'
                         for number, (label, target) in enumerate(navigation, 1))
        ncx = ('<?xml version="1.0" encoding="utf-8"?>'
               '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
               f'<head><meta name="dtb:uid" content="urn:uuid:{plan["id"]}"/>'
               '<meta name="dtb:depth" content="1"/><meta name="dtb:totalPageCount" content="0"/>'
               '<meta name="dtb:maxPageNumber" content="0"/></head>'
               f'<docTitle><text>{title}</text></docTitle><navMap>{points}</navMap></ncx>')
        archive.writestr('OEBPS/toc.ncx', ncx)
    with ZipFile(path) as archive:
        package = ET.fromstring(archive.read('OEBPS/content.opf'))
        if len(package.findall('opf:spine/opf:itemref', NS)) != plan['pages'] or archive.testzip() is not None:
            raise ValueError('The merged package failed its page and CRC checks.')


def build_bundle(job, plan):
    stage = job / 'bundles' / plan['id']
    stage.mkdir(parents=True, exist_ok=True)
    proof = stage / 'verified.json'
    if proof.exists():
        result = read_json(proof)
        with Path(result['file']).open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() == result['sha256']:
                return result
        raise ValueError('A compiled bundle differs from its verification receipt.')
    write_json(stage / 'plan.json', plan)
    package = stage / 'bundle.epub'
    merge_package(plan, package)
    environment = dict(os.environ)
    environment['TEMP'] = environment['TMP'] = str(stage)
    with (stage / 'kindlegen.log').open('w', encoding='utf-8') as log:
        from kindletool.paths import settings
        kindlegen = Path(settings().get('kindlegen') or TOOLS / 'kindlegen' / 'bin' / 'kindlegen.exe')
        result = subprocess.run([str(kindlegen),
                                 '-dont_append_source', '-locale', 'en', str(package)], env=environment,
                                stdout=log, stderr=subprocess.STDOUT)
    if result.returncode not in (0, 1) or not package.with_suffix('.mobi').is_file():
        raise ValueError('KindleGen failed. See ' + str(stage / 'kindlegen.log'))
    sys.path.insert(0, str(TOOLS / 'kcc-13.0.4'))
    from kindlecomicconverter.dualmetafix import DualMobiMetaFix
    DualMobiMetaFix(str(package.with_suffix('.mobi')), plan['id'].encode('utf-8'), True)
    if 'max_output_bytes' in plan:
        from kindletool.comics.hd import compact_hd
        report = compact_hd(package, plan['max_output_bytes'])
        if report:
            write_json(stage / 'hd-optimization.json', report)
    with (stage / 'verification.log').open('w', encoding='utf-8') as log:
        subprocess.run([calibre('calibre-debug'), '-e', str(CODE_ROOT / 'kindletool/device/transfer.py'),
                        '--', 'verify', str(stage / 'plan.json')], check=True, stdout=log, stderr=subprocess.STDOUT)
    return read_json(proof)


def build(job, watch, workers=2, *, workflow_sources=None):
    from kindletool.comics.workflow import read_profile
    options = read_profile(job) if (job / 'workflow.json').exists() else {}
    selected = selected_sources(job)
    expected = defaultdict(set)
    for path, name in selected.items():
        expected[name].add(path)
    completed = {}
    errors = {}
    while True:
        prepared = defaultdict(list)
        inputs = workflow_sources if workflow_sources is not None else (
            read_json(path) for path in (job / 'unpacked').glob('*/source.json'))
        for source in inputs:
            prepared[source['source']['series']].append(source)
        candidates = []
        for name, wanted in expected.items():
            sources = prepared[name]
            if len(sources) == len(wanted) and {source['source']['path'] for source in sources} == wanted:
                if options:
                    order = {path: i for i, path in enumerate(selected)}
                    sources.sort(key=lambda item: order[item['source']['path']])
                plans = plan_series(name, sources, options.get('max_pages', 900),
                                    options.get('max_bytes', 350 * 1024 * 1024), ordered=bool(options))
                for plan in plans:
                    plan['reading_direction'] = options.get('direction')
                    if options:
                        plan['max_output_bytes'] = options['max_bytes']
                candidates.extend(plans)
        write_json(job / 'bundle-plan.json', candidates)
        pending = [plan for plan in candidates if plan['id'] not in completed and plan['id'] not in errors]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(build_bundle, job, plan): plan for plan in pending}
            for future in as_completed(futures):
                plan = futures[future]
                try:
                    completed[plan['id']] = future.result()
                    print(json.dumps({'built': len(completed), 'planned': len(candidates),
                                      'series': plan['series'], 'number': plan['number']},
                                     ensure_ascii=False), flush=True)
                except Exception as error:
                    errors[plan['id']] = {'series': plan['series'], 'error': str(error)}
                write_json(job / 'build-progress.json', {'built': len(completed), 'planned': len(candidates),
                                                       'ready_series': len({plan['series'] for plan in candidates}),
                                                       'total_series': len(expected), 'errors': errors})
                write_json(job / 'build-results.json', sorted(completed.values(),
                           key=lambda row: (row['series'], row['number'])))
        finished_sources = bool(candidates) and sum(len(p['sources']) for p in candidates) == len(selected)
        if not watch or finished_sources:
            break
        sleep(20)
    if errors:
        raise ValueError(f'{len(errors)} bundles need attention. See build-progress.json.')
    if finished_sources and len(completed) == len(candidates):
        receipt = {'books': len(completed), 'series': len(expected), 'source_files': len(selected)}
        if options:
            from kindletool.comics.workflow import digest
            receipt.update(source_hash=options['source_hash'], results_sha256=digest(job / 'build-results.json'))
        write_json(job / 'build-complete.json', receipt)
    elif options:
        raise ValueError('The build does not cover every planned chapter exactly once.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'build', 'install', 'tags', 'repair-tags', 'publish-tags', 'cloud-cleanup', 'status'))
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--watch', action='store_true')
    parser.add_argument('--workers', type=int, default=2)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    job = args.job.resolve(strict=True)
    # Workflow jobs can also arrive through the older "manga organize" CLI.
    if (job / 'workflow.json').is_file():
        from kindletool.comics.workflow import check_inputs, checked_install, delivery_books, read_profile
        if args.action in ('prepare', 'build'):
            check_inputs(read_profile(job))
        elif args.action in ('install', 'tags', 'repair-tags', 'publish-tags'):
            delivery_books(job)
            if args.action != 'install':
                checked_install(job)
    if args.action == 'prepare':
        prepare(job, args.watch)
    elif args.action == 'build':
        if args.workers < 1:
            parser.error('--workers must be positive')
        build(job, args.watch, args.workers)
    elif args.action == 'install':
        command = [calibre('calibre-debug'), '-e', str(CODE_ROOT / 'kindletool/device/transfer.py'), '--', 'install', str(job)]
        if args.watch:
            command.append('--watch')
        subprocess.run(command, check=True)
    elif args.action in ('repair-tags', 'publish-tags'):
        command = [sys.executable, str(CODE_ROOT / 'kindletool/library/bundle_labels.py'), '--job', str(job)]
        if args.action == 'publish-tags':
            command.append('--refresh-all')
        subprocess.run(command, check=True)
    elif args.action in ('tags', 'cloud-cleanup'):
        command = [sys.executable, str(CODE_ROOT / 'kindletool/library/bundle_account.py'), args.action, '--job', str(job)]
        if args.watch:
            command.append('--watch')
        if args.apply:
            command.append('--apply')
        subprocess.run(command, check=True)
    else:
        for name in ('backup-progress.json', 'prepare-progress.json', 'build-progress.json', 'device-progress.json'):
            path = job / name
            if path.exists():
                print(json.dumps({name: read_json(path)}, ensure_ascii=False))
        tagged = job / 'tag-results.json'
        if tagged.exists():
            rows = read_json(tagged)
            print(json.dumps({'tag-progress': {'collections': len(rows),
                             'books': len({book for row in rows for book in row['document_ids']}),
                             'device_verified': bool(rows) and all(row['device_verified'] for row in rows)}}))
        for name in ('build-complete.json', 'install-complete.json', 'tags-complete.json'):
            path = job / name
            if path.exists():
                print(json.dumps({name: read_json(path)}, ensure_ascii=False))
        audit = job / 'device-audit.json'
        if audit.exists():
            data = read_json(audit)
            print(json.dumps({'device-audit': {key: data[key] for key in ('state', 'after_books', 'free_bytes')}}))
        cloud = job / 'cloud-removal.json'
        if cloud.exists():
            data = read_json(cloud)
            summary = {key: data[key] for key in ('state', 'approved_count', 'account_remaining') if key in data}
            summary.update(submitted=len(data['submitted']), remaining=len(data.get('remaining', [])))
            print(json.dumps({'cloud-removal': summary}))
        completion = job / 'completion.json'
        if completion.exists():
            print(json.dumps({'completion': read_json(completion)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
