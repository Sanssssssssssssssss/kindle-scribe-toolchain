"""Exercise local book creation, Calibre indexing and integrity checks on disposable data."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urljoin
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from accept import CLI, NUMBERS, fixture, require, signature


def check_epub(book, work, title, comic):
    """Read metadata and the actual page content independently of the packer."""
    with ZipFile(book) as archive:
        package = ET.fromstring(archive.read('META-INF/container.xml')).find('.//{*}rootfile').get('full-path')
        opf = ET.fromstring(archive.read(package))
        require(opf.findtext('.//{*}title') == title and opf.findtext('.//{*}creator') == '林舟',
                'Incorrect title or author')
        base = package.rpartition('/')[0]
        base = base + '/' if base else ''
        manifest = {node.get('id'): node.get('href') for node in opf.find('{*}manifest')}
        spine = [manifest[node.get('idref')] for node in opf.find('{*}spine')]
        if not comic:
            text = ''.join(''.join(ET.fromstring(archive.read(base + href)).itertext()) for href in spine)
            require('远处亮起一盏灯' in text, 'Text did not survive conversion')
            return
        cover = opf.find('.//{*}item[@properties="cover-image"]')
        require(archive.read(base + cover.get('href')) == (work / 'pages/第1话/1.png').read_bytes(),
                'Cover changed')
        toc = ET.fromstring(archive.read(base + opf.find('.//{*}item[@properties="nav"]').get('href')))
        require([(a.text, spine.index(a.get('href')) + 1) for a in toc.findall('.//{*}a')]
                == [('第1话', 1), ('第2话', 4), ('第10话', 7)], 'Incorrect chapter order or targets')
        expected = [work / 'pages' / f'第{ch}话' / f'{page}.png' for ch in NUMBERS for page in NUMBERS]
        for href, source in zip(spine, expected, strict=True):
            image = ET.fromstring(archive.read(base + href)).find('.//{*}img')
            require(archive.read(base + image.get('src')) == source.read_bytes(), 'Page content or order changed')


def check_protection(call, sample, data):
    created = call('protect', '--create', '--deep')
    manifest = Path(created['manifest']).resolve(strict=True)
    require(created['created'] and created['counts']['files'] == 2 and manifest.is_relative_to(data),
            'Baseline was not initialized inside the fixture')
    baseline = signature(manifest)
    original = sample.read_bytes()
    stamp = sample.stat()
    require(stamp.st_nlink == 1, 'Expected a disposable file without aliases')
    try:
        # A size and timestamp check alone cannot detect this change.
        sample.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        os.utime(sample, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        failed = call('protect', '--create', '--deep', error='LIBRARY_CHANGED')
        require(failed['counts']['changed'] == 1 and not failed['created'] and signature(manifest) == baseline,
                'Damaged output was accepted or replaced the original baseline')
    finally:
        sample.write_bytes(original)
        os.utime(sample, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    restored = call('protect', '--deep')
    require(restored['manifest'] == str(manifest) and restored['counts']['changed'] == 0,
            'Restoration did not match the original baseline')


def check_index(call, data, books):
    before = set(data.rglob('metadata.db'))
    plan = call('index', state='planned')
    require(plan['counts']['files'] == len(books) and set(data.rglob('metadata.db')) == before,
            'Index preview changed the database or missed a book')
    first = call('index', '--apply')
    library = Path(first['library']).resolve(strict=True)
    report = Path(first['report']).resolve(strict=True)
    require(library.is_relative_to(data) and report.is_relative_to(data) and report.is_file()
            and not first['reused'] and (library / 'metadata.db').is_file()
            and not list(library.rglob('*.epub')), 'Expected a fresh metadata-only catalogue')
    page = report.read_text(encoding='utf-8')
    links = re.findall(r'<a\s[^>]*\bhref="([^"]+)"', page)
    require(all(link.startswith('../') for link in links)
            and {urljoin(report.as_uri(), link) for link in links} == {book.as_uri() for book in books},
            'The portable catalogue does not link back to the original books')
    require('夜航:前传' in page, 'Catalogue replaced the display title with a sanitized filename')
    require(not first['unknown_authors'] and page.count('林舟') == len(books), 'Lost author in catalogue')
    overview = call('overview')
    require(overview['catalogue']['report'] == first['report'] and report.as_uri()
            in Path(overview['report']).read_text(encoding='utf-8'), 'Shelf did not link to the catalogue')
    repeated = call('index', '--apply')
    require(repeated['reused'] and repeated['library'] == first['library'], 'Index was not reused')
    old_hash = signature(library / 'metadata.db')
    book = next(iter(books))
    entry = dict(size=book.stat().st_size, mtime_ns=book.stat().st_mtime_ns, authors=['林舟', '江南'])
    authors = data / 'catalog/calibre/authors.json'
    authors.write_text(json.dumps(dict(schema_version=1, files={
        book.relative_to(data / 'ready').as_posix(): entry})), encoding='utf-8')
    changed = call('index', '--apply')
    require(not changed['reused'] and changed['counts']['saved_authors'] == 1
            and changed['library'] != first['library'] and signature(library / 'metadata.db') == old_hash
            and '江南' in Path(changed['report']).read_text(encoding='utf-8')
            and '江南' not in report.read_text(encoding='utf-8'), 'Changing one author altered the prior catalogue')
    # A pre-upgrade snapshot only carries relative links in the HTML, no key list.
    previous = Path(changed['library']) / 'metadata.db'
    digest = signature(previous)
    manifest = previous.parent.parent / 'manifest.json'
    old_data = json.loads(manifest.read_text(encoding='utf-8'))
    del old_data['keys']
    manifest.write_text(json.dumps(old_data), encoding='utf-8')
    note = data / 'ready' / '短篇 #1.txt'
    note.write_text('独立样本文档', encoding='utf-8')
    delta = call('index', '--apply')
    require(delta['reused_records'] == 2 and delta['written_records'] == 1
            and signature(previous) == digest and '江南' in Path(delta['report']).read_text(encoding='utf-8'),
            'An addition must preserve the old catalogue and author corrections')
    require(call('protect', '--append')['counts']['hashed'] == 1, 'Append must hash just the new file')
    require(call('protect', '--deep')['counts']['files'] == 3, 'New baseline lost a file')


def run(work, data):
    config = fixture(work)['config']  # creates a new directory exclusively
    env = {k: v for k, v in os.environ.items() if not k.startswith(('KINDLETOOL_', 'CALIBRE_'))}
    env.update(KINDLETOOL_CONFIG=config, KINDLETOOL_HOME=str(data),
               CALIBRE_CONFIG_DIRECTORY=str(work / 'profile'), PYTHONUTF8='1',
               CALIBRE_OVERRIDE_DATABASE_PATH=str(work / 'other-library.db'))

    def call(*args, state='completed', error=None):
        proc = subprocess.run([sys.executable, CLI, 'library', *args], cwd=work, env=env,
                              capture_output=True, encoding='utf-8', timeout=120)
        result = json.loads(proc.stdout)
        code = (result.get('error') or {}).get('code')
        if error:
            accepted = proc.returncode != 0 and code == error
        else:
            accepted = proc.returncode == 0 and result['state'] == state
        require(proc.returncode == result['exit_code'] and accepted,
                f'Unexpected {args[0]} result: {code or result.get("state")}')
        return result

    comic = work / '样本.cbz'
    with ZipFile(comic, 'x') as archive:
        for page in sorted((work / 'pages').rglob('*.png'), reverse=True):
            archive.write(page, page.relative_to(work / 'pages'))
    story = work / '故事.txt'
    story.write_text('第一章\n\n夜幕降临，远处亮起一盏灯。', encoding='utf-8')
    sources = {p: signature(p) for p in (comic, story)}
    books = {}
    for source, title in ((comic, '星港漫画'), (story, '夜航:前传')):
        args = ('pack', '--input', source, '--title', title, '--author', '林舟', '--series', '群星',
                '--number', '1' if source == comic else '0')
        result = call(*args)
        book = Path(result['file']).resolve(strict=True)
        require(book.is_relative_to(data / 'ready') and result['calibre_verified']
                and signature(book) == result['sha256'], 'Book is outside the fixture or failed readback')
        check_epub(book, work, title, source == comic)
        books[book] = result['sha256']
        if source == comic:
            require(result['cover'] and result['pages'] == 9 and result['chapters'] == 3, 'Bad comic receipt')
            conflict = call(*args, error='OUTPUT_CONFLICT')
            require(conflict['error']['context']['path'] == str(book.parent)
                    and '--number' in conflict['reply'] and '另选书名' not in conflict['reply'],
                    'The suggested fix does not change the occupied series slot')
        # Start from the requested name, as a reader would on a later visit.
        lookup = subprocess.run([sys.executable, CLI, 'reading', 'find', title, '--local-only'],
                                cwd=work, env=env, capture_output=True, check=True, encoding='utf-8', timeout=30)
        found = json.loads(lookup.stdout)['result']
        require(not found['live'] and found['local'] == [str(book)] and found['local_count'] == 1
                and found['matched'] == 0 and found['device_source'] == 'none', 'Book lost on local lookup')
        selected = call('overview', '--title', title)
        require(selected['counts']['files'] == 1 and selected['series'][0]['files'] == [str(book)]
                and selected['series'][0]['books'][0]['title'] == title, 'Shelf missed the requested original title')
        require([r['path'] for r in call('audit', '--title', title)['files']] == [str(book)]
                and call('index', '--title', title, state='planned')['counts']['files'] == 1,
                'Audit and index must select the same book as the shelf')
    broken = work / '缺页.epub'
    with ZipFile(next(iter(books))) as source, ZipFile(broken, 'x') as damaged:
        for entry in source.namelist():
            if entry != 'OEBPS/p2.xhtml':
                damaged.writestr(entry, source.read(entry))
    call('pack', '--input', broken, '--title', '缺页', '--author', '林舟', error='INVALID_INPUT')
    audit = call('audit', '--hashes')
    require([r['volume'] for r in audit['files']] == [0, 1], 'Missing or misplaced prequel')
    require(len(books) == 2 and {Path(r['path']): r['sha256'] for r in audit['files']} == books,
            'Audit did not match independently checked books')
    check_protection(call, next(iter(books)), data)
    check_index(call, data, books)
    require(not (work / 'other-library.db').exists(), 'A global override redirected the Calibre library')
    require(all(signature(path) == checksum for path, checksum in (sources | books).items()),
            'Verification or indexing modified the fixture')
    return dict(state='passed', epub_books=2, comic_pages=9, chapter_links=3, cover_and_authors_verified=True,
                conflict_blocked=True, missing_page_blocked=True, baseline_damage_detected=True, catalogue_reused=True, catalogue_links=2,
                sources_unchanged=True, author_correction_verified=True, device_accessed=False,
                prequel_verified=True, original_title_lookups=2, legacy_records_reused=2, added_records=1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New scratch directory')
    output = parser.parse_args().output.resolve()
    # Calibre limits Windows library path lengths independently of the host's long-path support.
    with TemporaryDirectory(prefix='') as scratch:
        print(json.dumps(run(output, Path(scratch).resolve())))
