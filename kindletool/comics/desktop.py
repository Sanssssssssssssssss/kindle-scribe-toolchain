"""Portable local PDF edition, using the same ordered chapter plan as native books."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from kindletool.comics.bundles import read_json, write_json
from kindletool.comics.workflow import IMAGES, check_inputs, digest, read_profile
from kindletool.paths import ROOT
from kindletool.tasks.errors import PipelineError


def pdf_module():
    try:
        import pymupdf
    except ImportError as exc:
        raise ValueError('PDF support requires python scripts/bootstrap.py --features desktop') from exc
    return pymupdf


def encode(path):
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        if getattr(im, 'n_frames', 1) != 1:
            raise ValueError('Animated images need an explicit frame selection.')
        pic = ImageOps.exif_transpose(im)
        if 'A' in pic.getbands() or 'transparency' in pic.info:
            rgba = pic.convert('RGBA')
            pic = Image.new('RGB', rgba.size, 'white')
            pic.paste(rgba, mask=rgba.getchannel('A'))
        elif pic.mode != 'L':
            pic = pic.convert('RGB')
        buf = BytesIO()
        pic.save(buf, 'JPEG', quality=92, optimize=True, subsampling=0)
        return pic.size, buf.getvalue()


def readback(file, book):
    with pdf_module().open(str(file)) as doc:
        if (doc.is_repaired or doc.page_count != book['pages'] or doc.get_toc() != book['toc']
                or doc.metadata['title'] != book['title'] or doc.metadata['author'] != book['author']
                or len(book['images']) != doc.page_count):
            raise PipelineError('VERIFY_FAILED', 'PDF metadata, page count or bookmarks changed.', reason='metadata')
        for n, expected in enumerate(book['images']):
            refs = doc.get_page_images(n)
            if len(refs) != 1 or sha256(doc.xref_stream_raw(refs[0][0])).hexdigest() != expected:
                raise PipelineError('VERIFY_FAILED', f'PDF image order or content failed at page {n+1}.',
                                    reason='page_order', page=n+1)
        for n in {i[2]-1 for i in book['toc']} | {doc.page_count-1}:
            page = doc[n]
            if not page.get_pixmap(matrix=pdf_module().Matrix(.2, .2)).samples:
                raise ValueError('PDF rendering failed.')


def expected_toc(chapters):
    page = 1
    result = []
    for c in chapters:
        result.append([1, c['label'], page])
        page += len(c['files'])
    return result


def validate_book(file, book, profile, chapters, n):
    if (not chapters or book['source_hash'] != profile['source_hash']
            or book['toc'] != expected_toc(chapters) or book['pages'] != sum(len(c['files']) for c in chapters)
            or book['title'] != f"{profile['series']} - {n:02d}" or book['author'] != ' & '.join(profile['authors'])
            or book['pages'] > profile['max_pages'] or file.stat().st_size > profile['max_bytes']
            or digest(file) != book['sha256']):
        raise PipelineError('VERIFY_FAILED', 'The desktop copy does not match the ordered plan or size limits.',
                            reason='digest', volume=n)
    readback(file, book)


def verify_pdf(job, profile):
    receipt = read_json(job / 'desktop.json')
    books = receipt['books']
    first = 0
    for n, book in enumerate(books, 1):
        end = first + len(book['toc'])
        file = Path(book['file'])
        validate_book(file, book, profile, profile['chapters'][first:end], n)
        first = end
    if first != len(profile['chapters']) or not books or receipt['source_hash'] != profile['source_hash']:
        raise ValueError('Incomplete PDF coverage.')
    return books


def images(chapter, temp, profile):
    paths = [Path(row['file']) for row in chapter['files']]
    if any(p.suffix.lower() not in IMAGES for p in paths):
        raise ValueError('Desktop export expects image folders. Use native for packaged sources.')
    if not profile['upscale']:
        return paths
    from kindletool.comics.upscale import upscale_pages
    inputs = temp / 'input'
    inputs.mkdir()
    for i, p in enumerate(paths):
        shutil.copyfile(p, inputs / f'{i:06d}{p.suffix.lower()}')
    enhanced = upscale_pages(ROOT, inputs, temp / 'stage', [], os.environ.copy(), profile['profile'],
                             staged_images=True, engine=profile.get('engine', 'waifu2x'))
    return sorted(enhanced.iterdir())


def build_pdf(job, workers):
    profile = read_profile(job)
    check_inputs(profile)
    pdf = pdf_module()
    if profile['crop']:
        raise ValueError('Desktop mode preserves full pages. Plan with --crop 0.')
    if (job / 'desktop.json').exists():
        return verify_pdf(job, profile)
    target = ROOT / 'ready' / profile['series'] / '电脑阅读'
    if target.resolve().is_relative_to(Path(profile['input']).resolve()):
        raise ValueError('Keep the output outside the source tree.')
    target.mkdir(parents=True, exist_ok=True)
    books = []
    chapters = profile['chapters']
    start = 0
    with ThreadPoolExecutor(max_workers=min(workers, 6)) as pool:
        while start < len(chapters):
            n = len(books) + 1
            title = f"{profile['series']} - {n:02d}"
            file = target / (title + '.pdf')
            proof = job / 'pdf' / f'{n:04}.json'
            if proof.exists() and file.exists():
                book = read_json(proof)
                if book['file'] != str(file):
                    raise ValueError('The desktop output location changed.')
                end = start + len(book['toc'])
                validate_book(file, book, profile, chapters[start:end], n)
            else:
                if file.exists():
                    raise ValueError('Another file occupies the output. Choose a distinct edition title.')
                end = start
                size = 0
                hashes = []
                with TemporaryDirectory(dir=target) as sandbox, pdf.open() as doc:
                    for chapter in chapters[start:]:
                        if len(hashes) + len(chapter['files']) > profile['max_pages']:
                            break
                        with TemporaryDirectory(dir=job) as tmp:
                            paths = images(chapter, Path(tmp), profile)
                            accepted = True
                            for offset in range(0, len(paths), 8):
                                for (w, h), data in pool.map(encode, paths[offset:offset+8]):
                                    size += len(data) + 1024
                                    if size + 4096 > profile['max_bytes']:
                                        accepted = False
                                        break
                                    factor = 720 / max(w, h)
                                    page = doc.new_page(width=w * factor, height=h * factor)
                                    page.insert_image(page.rect, stream=data)
                                    hashes.append(sha256(data).hexdigest())
                                if not accepted:
                                    break
                            if not accepted:
                                count = sum(len(c['files']) for c in chapters[start:end])
                                if len(hashes) > count:
                                    doc.delete_pages(count, len(hashes)-1)
                                    del hashes[count:]
                                break
                        end += 1
                        if os.environ.get('KINDLETOOL_TASK_EVENTS') == '1':
                            print(json.dumps({'pdf_chapters': end}), flush=True)
                    if start == end:
                        pages = len(chapter['files'])
                        raise PipelineError('CHAPTER_TOO_LARGE', 'A chapter exceeds the PDF budget. Split it with --selection.',
                                            chapter=chapter['label'], pages=pages, max_pages=profile['max_pages'],
                                            max_bytes=profile['max_bytes'],
                                            limit='pages' if pages > profile['max_pages'] else 'bytes')
                    toc = expected_toc(chapters[start:end])
                    author = ' & '.join(profile['authors'])
                    doc.set_toc(toc)
                    doc.set_metadata({'title': title, 'author': author})
                    doc.xref_set_key(doc.pdf_catalog(), 'PageMode', '/UseOutlines')
                    if profile['direction'] == 'rtl':
                        doc.xref_set_key(doc.pdf_catalog(), 'ViewerPreferences', '<</Direction/R2L>>')
                    temp = Path(sandbox) / 'output.pdf'
                    doc.save(str(temp), garbage=1, deflate=True, use_objstms=1)
                    book = dict(file=str(file), pages=len(hashes), title=title, author=author, toc=toc,
                                images=hashes, sha256=digest(temp), source_hash=profile['source_hash'])
                    validate_book(temp, book, profile, chapters[start:end], n)
                    # Journal the verified bytes first. Without the final file a retry rebuilds this volume.
                    write_json(proof, book)
                    temp.rename(file)
            start = end
            books.append(book)
            write_json(job / 'pdf-progress.json', {'books': len(books), 'chapters': start,
                                                    'total_chapters': len(chapters)})
    write_json(job / 'desktop.json', dict(source_hash=profile['source_hash'], books=books))
    return books
