"""Build a fixed-layout EPUB from local images. Verify the archive before publishing."""
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from html import escape
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from kindletool.comics.workflow import IMAGES, digest, source_chapters, source_files
from kindletool.library.catalog import natural_key
from kindletool.tasks.errors import PipelineError


MIME = b'application/epub+zip'
CONTAINER = ('<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
             '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
             '</rootfiles></container>')
XHTML = 'http://www.w3.org/1999/xhtml'
OPF = 'http://www.idpf.org/2007/opf'
DC = 'http://purl.org/dc/elements/1.1/'
NCX = 'http://www.daisy.org/z3986/2005/ncx/'


def author_names(author):
    """Follow Calibre CLI author separators, including && for a literal ampersand."""
    parts = re.split(r'&|\s+(?:and|with)\s+', author.replace('&&', '\0'), flags=re.I)
    names = [' '.join(part.split()).replace('\0', '&') for part in parts]
    if not all(names):
        raise PipelineError('INVALID_OPTIONS', '请完整填写作者名，多位作者之间使用 & 分隔。')
    return names


def _stamp(path):
    st = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode):
        raise PipelineError('INVALID_INPUT', 'Expected a regular image file.')
    return st.st_ino, st.st_size, st.st_mtime_ns


def _chapter_key(name):
    # 第1话 must precede 第1.5话 even though "." sorts before "话".
    fields = re.split(r'(\d+(?:\.\d+)?)', name.casefold())
    return tuple(Decimal(v) if i % 2 else v for i, v in enumerate(fields))


def _inventory(root):
    known = {}
    chapters = source_chapters(root, download_hashes=known)
    folders = {files[0].parent for _, files in chapters}
    if any(folders.intersection(folder.parents) for folder in folders):
        raise PipelineError('INVALID_INPUT', 'Keep pages in a single folder or separate chapter folders.')
    # Sort by directory to preserve any explicit ordering prefixes removed from the labels.
    chapters.sort(key=lambda row: _chapter_key(str(row[1][0].parent.relative_to(root))))
    stamps = {}
    labels = set()
    for label, files in chapters:
        key = _chapter_key(label)
        if key in labels or len({tuple(natural_key(f.stem)) for f in files}) != len(files):
            raise PipelineError('PAGE_CONFLICT', 'Duplicate chapter or page number.', chapter=label)
        labels.add(key)
        for file in files:
            if file.suffix.casefold() not in IMAGES:
                raise PipelineError('INPUT_FORMAT', 'Select images only, not book packages.')
            stamps[file] = _stamp(file)
    # The generic reader ignores unknown formats. An EPUB must not silently omit a page.
    for file in source_files(root):
        if file in stamps or file.suffix.casefold() in {'.json', '.txt', '.md', '.xml', '.nfo'}:
            continue
        if file.name.casefold() not in {'.ds_store', 'desktop.ini', 'thumbs.db'}:
            raise PipelineError('INPUT_FORMAT', 'Unexpected file in the image tree.', file=file.name)
    return chapters, stamps, known


def _encode(path, expected):
    from PIL import Image, ImageOps
    raw = path.read_bytes()
    if expected and sha256(raw).hexdigest() != expected:
        raise PipelineError('INPUT_CHANGED', 'Image checksum differs from the input receipt.', file=path.name)
    try:
        with Image.open(BytesIO(raw), formats=('JPEG', 'PNG', 'WEBP', 'BMP', 'GIF', 'TIFF')) as im:
            if getattr(im, 'n_frames', 1) != 1:
                raise PipelineError('INPUT_FORMAT', 'Select one image frame per page.', file=path.name)
            im.load()
            if im.format in ('JPEG', 'PNG') and im.getexif().get(274, 1) == 1:
                return im.size, im.format.lower(), raw
            page = ImageOps.exif_transpose(im)
            if page.mode not in ('L', 'RGB', 'RGBA'):
                page = page.convert('RGBA')
            buffer = BytesIO()
            page.save(buffer, format='PNG')
            return page.size, 'png', buffer.getvalue()
    except PipelineError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise PipelineError('PAGE_UNREADABLE', 'Image could not be decoded.', file=path.name) from exc


def _put(archive, name, data, compression=ZIP_DEFLATED):
    # Fixed ZIP headers make repeat builds independent of the wall clock.
    archive.writestr(ZipInfo(name), data, compress_type=compression)


def _documents(archive, title, author, series, number, direction, pages, bookmarks, modified):
    uid = 'urn:sha256:' + sha256(json.dumps(
        [title, author, series, number, direction, pages, bookmarks], ensure_ascii=False).encode()).hexdigest()
    nav = []
    points = []
    for i, (label, first) in enumerate(bookmarks, 1):
        href = f'p{first}.xhtml'
        nav.append(f'<li><a href="{href}">{escape(label)}</a></li>')
        points.append(f'<navPoint id="n{i}" playOrder="{i}"><navLabel><text>{escape(label)}</text></navLabel>'
                      f'<content src="{href}"/></navPoint>')
    _put(archive, 'OEBPS/nav.xhtml',
         f'<html xmlns="{XHTML}" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>目录</title></head>'
         f'<body><nav epub:type="toc"><h1>目录</h1><ol>{"".join(nav)}</ol></nav></body></html>')
    _put(archive, 'OEBPS/toc.ncx',
         f'<ncx xmlns="{NCX}" version="2005-1"><head><meta name="dtb:uid" content="{uid}"/>'
         '<meta name="dtb:depth" content="1"/><meta name="dtb:totalPageCount" content="0"/>'
         '<meta name="dtb:maxPageNumber" content="0"/></head>'
         f'<docTitle><text>{escape(title)}</text></docTitle><navMap>{"".join(points)}</navMap></ncx>')
    manifest = []
    spine = []
    for i, (image, _) in enumerate(pages, 1):
        prop = ' properties="cover-image"' if i == 1 else ''
        manifest.append(f'<item id="i{i}" href="{image}" media-type="image/{image.split(".")[-1]}"{prop}/>'
                        f'<item id="p{i}" href="p{i}.xhtml" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="p{i}"/>')
    collection = ''
    if series:
        collection = (f'<meta property="belongs-to-collection" id="series">{escape(series)}</meta>'
                      '<meta refines="#series" property="collection-type">series</meta>'
                      f'<meta name="calibre:series" content="{escape(series)}"/>')
        if number is not None:
            collection += (f'<meta refines="#series" property="group-position">{number}</meta>'
                           f'<meta name="calibre:series_index" content="{number}"/>')
    creators = ''.join(f'<dc:creator>{escape(name)}</dc:creator>' for name in author_names(author))
    _put(archive, 'OEBPS/content.opf',
         f'<package xmlns="{OPF}" version="3.0" unique-identifier="uid"><metadata xmlns:dc="{DC}">'
         f'<dc:identifier id="uid">{uid}</dc:identifier><dc:title>{escape(title)}</dc:title>'
         f'{creators}<dc:language>und</dc:language>'
         f'<meta property="dcterms:modified">{modified}</meta><meta name="cover" content="i1"/>'
         '<meta property="rendition:layout">pre-paginated</meta><meta property="rendition:spread">none</meta>'
         f'{collection}</metadata><manifest><item id="nav" properties="nav" href="nav.xhtml" '
         'media-type="application/xhtml+xml"/><item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
         f'{"".join(manifest)}</manifest><spine toc="ncx" page-progression-direction="{direction}">'
         f'{"".join(spine)}</spine></package>')


def _verify(path, pages, bookmarks, direction, title, author):
    def require(ok):
        if not ok:
            raise PipelineError('VERIFY_FAILED', 'EPUB package differs from the ordered images or metadata.')

    with ZipFile(path) as archive:
        first = archive.infolist()[0]
        require(first.filename == 'mimetype' and first.compress_type == ZIP_STORED and archive.read(first) == MIME)
        require(archive.read('META-INF/container.xml') == CONTAINER.encode())
        require(len(set(archive.namelist())) == len(archive.namelist()) == 5 + 2 * len(pages))
        book = ET.fromstring(archive.read('OEBPS/content.opf'))
        require(book.findtext(f'.//{{{DC}}}title') == title)
        require([c.text for c in book.iter(f'{{{DC}}}creator')] == author_names(author))
        manifest = {item.get('id'): item for item in book.find(f'{{{OPF}}}manifest')}
        spine = book.find(f'{{{OPF}}}spine')
        require(len(spine) == len(pages) and spine.get('page-progression-direction') == direction)
        require(manifest['i1'].get('properties') == 'cover-image')
        for i, (entry, (image, checksum)) in enumerate(zip(spine, pages, strict=True), 1):
            href = manifest[entry.get('idref')].get('href')
            require(href == f'p{i}.xhtml' and manifest[f'i{i}'].get('href') == image)
            page = ET.fromstring(archive.read('OEBPS/' + href))
            require(page.find(f'.//{{{XHTML}}}img').get('src') == image)
            require(sha256(archive.read('OEBPS/' + image)).hexdigest() == checksum)
        nav = ET.fromstring(archive.read('OEBPS/nav.xhtml'))
        ncx = ET.fromstring(archive.read('OEBPS/toc.ncx'))
        targets = [(label, f'p{n}.xhtml') for label, n in bookmarks]
        require([(a.text, a.get('href')) for a in nav.iter(f'{{{XHTML}}}a')] == targets)
        require([(p.findtext(f'.//{{{NCX}}}text'), p.find(f'{{{NCX}}}content').get('src'))
                 for p in ncx.iter(f'{{{NCX}}}navPoint')] == targets)


def build(source: Path, output: Path, *, title: str, author: str, series: str,
          number: float | None, direction: str = 'ltr') -> dict:
    """Package one image tree. Output must be fresh and outside the source tree."""
    if not title.strip() or not author.strip() or direction not in ('ltr', 'rtl'):
        raise PipelineError('INVALID_OPTIONS', '请提供书名、作者和有效翻页方向。')
    if number is not None and (not series.strip() or not math.isfinite(number) or number < 0):
        raise PipelineError('INVALID_OPTIONS', '系列编号需为非负数，且需要系列名。')
    if source.is_symlink() or source.is_junction() or not source.is_dir():
        raise PipelineError('INVALID_INPUT', 'Choose a local image folder without links.')
    root = source.resolve(strict=True)
    destination = output.parent.resolve(strict=True) / output.name
    if destination.is_relative_to(root) or destination.suffix.lower() != '.epub':
        raise PipelineError('INVALID_OPTIONS', '请将 EPUB 输出到源目录之外。')
    if destination.exists() or destination.is_symlink():
        raise PipelineError('OUTPUT_CONFLICT', 'Output already exists.')
    chapters, stamps, hashes = _inventory(root)
    modified = datetime.fromtimestamp(max(s[2] for s in stamps.values()) / 1e9, timezone.utc)
    pages, bookmarks = [], []
    with TemporaryDirectory(dir=destination.parent) as staging:
        temp = Path(staging) / 'book.epub'
        with ZipFile(temp, 'x') as archive:
            _put(archive, 'mimetype', MIME, ZIP_STORED)
            _put(archive, 'META-INF/container.xml', CONTAINER)
            for label, files in chapters:
                bookmarks.append([label, len(pages) + 1])
                for file in files:
                    i = len(pages) + 1
                    if _stamp(file) != stamps[file] or file.resolve(strict=True) != file:
                        raise PipelineError('INPUT_CHANGED', 'An input page moved before conversion.')
                    (w, h), fmt, data = _encode(file, hashes.get(file))
                    image = f'i{i}.{fmt}'
                    pages.append((image, sha256(data).hexdigest()))
                    _put(archive, 'OEBPS/' + image, data, ZIP_STORED)
                    _put(archive, f'OEBPS/p{i}.xhtml',
                         f'<html xmlns="{XHTML}"><head><title>{i}</title>'
                         f'<meta name="viewport" content="width={w},height={h}"/>'
                         '<style>html,body{margin:0;padding:0}img{display:block;width:100%;height:auto}</style>'
                         f'</head><body><img src="{image}" alt="Page {i}"/></body></html>')
            _documents(archive, title, author, series, number, direction, pages, bookmarks,
                       modified.strftime('%Y-%m-%dT%H:%M:%SZ'))
        try:
            _verify(temp, pages, bookmarks, direction, title, author)
        except (ET.ParseError, BadZipFile, KeyError, AttributeError) as exc:
            raise PipelineError('VERIFY_FAILED', 'Invalid EPUB structure.') from exc
        if _inventory(root) != (chapters, stamps, hashes):
            raise PipelineError('INPUT_CHANGED', 'The input changed during conversion.')
        result = dict(pages=len(pages), chapters=len(chapters), bookmarks=bookmarks, direction=direction,
                      sha256=digest(temp), bytes=temp.stat().st_size)
        if os.name == 'nt':
            temp.rename(destination)  # Windows rename fails when the destination already exists.
        else:
            os.link(temp, destination)
        return result
