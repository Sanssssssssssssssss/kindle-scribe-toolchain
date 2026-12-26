"""Publish new books or independent Calibre catalogues without modifying existing items."""
from hashlib import sha256
import json
import math
import os
import posixpath
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from kindletool.library import storage
from kindletool.library.reading import ebook_name
from kindletool.library.updates import Parser
from kindletool.paths import ROOT, library_path
from kindletool.tasks.errors import Problem, classify, enrich


def available():
    if problem := storage.check():
        raise Problem(problem['error']['code'], **problem['error']['context'])


def directory(root, *parts):
    """Create parents individually, rejecting Windows aliases, junctions and links."""
    available()
    base = root.resolve(strict=True)
    path = root
    for part in parts:
        if not part or part in ('.', '..') or ':' in part or Path(part).name != part:
            raise Problem('UNSAFE_DESTINATION')
        path /= part
        if path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(base):
            raise Problem('UNSAFE_DESTINATION')
        path.mkdir(exist_ok=True)
        if path.resolve() != path or not path.is_dir():
            raise Problem('UNSAFE_DESTINATION')
    return path


def publish(root, staged, target):
    """All production paths are on the same Windows volume. rename must never replace."""
    available()
    if (target.parent.resolve(strict=True) != target.parent or not target.is_relative_to(root)
            or staged.resolve(strict=True) != staged or not staged.is_relative_to(root)):
        raise Problem('UNSAFE_DESTINATION')
    if target.exists() or target.is_symlink() or target.is_junction():
        raise Problem('OUTPUT_CONFLICT', path=str(target))
    try:
        staged.rename(target)
    except FileExistsError as exc:
        raise Problem('OUTPUT_CONFLICT', path=str(target)) from exc


def run_calibre(profile, tool, *args, timeout=600):
    from kindle import calibre
    available()
    try:
        command = calibre(tool)
    except ValueError as exc:
        raise Problem('DEPENDENCY_MISSING', tool=tool) from exc
    # Inherited Calibre overrides can redirect even a named new library to a live database.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('CALIBRE_')}
    env.update(CALIBRE_CONFIG_DIRECTORY=str(profile), CALIBRE_CACHE_DIRECTORY=str(profile / 'cache'),
               PYTHONIOENCODING='utf-8')
    try:
        run = subprocess.run([command, *map(str, args)], capture_output=True, timeout=timeout,
                             encoding='utf-8', errors='replace', cwd=profile.parent, env=env)
    except subprocess.TimeoutExpired as exc:
        raise Problem('CALIBRE_FAILED', tool=tool, reason='timeout') from exc
    if run.returncode:
        if ('path too long' in run.stderr.casefold() or '路径太长' in run.stderr
                or 'path is too long' in run.stderr.casefold()):
            raise Problem('CALIBRE_PATH_LIMIT', tool=tool)
        raise Problem('CALIBRE_FAILED', tool=tool, returncode=run.returncode)
    return run.stdout


def _resource(base, href):
    ref = urlsplit(href)
    if ref.scheme or ref.netloc:
        return None
    path = posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(ref.path)))
    if not ref.path or path.startswith(('/', '../')) or '\\' in path:
        raise ValueError('invalid resource path')
    return path


def _structure(archive):
    """Resolve the package, local resources and reading order before publishing."""
    names = archive.namelist()
    if (len(set(names)) != len(names) or archive.testzip()
            or archive.read('mimetype') != b'application/epub+zip'):
        raise ValueError('archive')
    container = ET.fromstring(archive.read('META-INF/container.xml'))
    package = container.find('.//{*}rootfile')
    if package is None:
        raise ValueError('missing package')
    opf = package.attrib['full-path']
    doc = ET.fromstring(archive.read(opf))
    pages = {}
    for item in doc.findall('./{*}manifest/{*}item'):
        name = _resource(opf, item.attrib['href'])
        if name is None:
            # External media cannot satisfy a local spine reference.
            continue
        if not archive.getinfo(name).file_size or item.attrib['id'] in pages:
            raise ValueError('invalid resource')
        pages[item.attrib['id']] = (name, item.attrib['media-type'])
    spine = doc.findall('./{*}spine/{*}itemref')
    if not spine or any(ref.attrib['idref'] not in pages for ref in spine):
        raise ValueError('invalid spine')
    resources = {name for name, _ in pages.values()}
    for ref in spine:
        name, kind = pages[ref.attrib['idref']]
        if kind not in ('application/xhtml+xml', 'image/svg+xml', 'text/html'):
            continue
        page = ET.fromstring(archive.read(name))
        for node in page.iter():
            tag = node.tag.rsplit('}', 1)[-1]
            if tag == 'img':
                href = node.get('src')
            elif tag == 'image':
                href = node.get('href') or node.get('{http://www.w3.org/1999/xlink}href')
            else:
                continue
            if not href:
                raise ValueError('image without reference')
            target = _resource(name, href)
            if target is not None and target not in resources:
                raise ValueError('unlisted image')
    return doc


def _check_cover(cover, required):
    from PIL import Image
    if not cover.is_file() and not required:
        return False
    try:
        # ebook-meta can export a nonempty file even when the image is unreadable.
        with Image.open(cover) as image:
            image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise Problem('VERIFY_FAILED', reason='epub_cover') from exc
    return True


def _readback(temp, book, metadata, images, original):
    from kindletool.comics.epub import author_names
    # Read through another implementation, independently of the writer.
    opf, cover = temp / 'readback.opf', temp / 'cover'
    run_calibre(temp / 'profile', 'ebook-meta', book, '--to-opf', opf, '--get-cover', cover)
    try:
        with ZipFile(book) as epub:
            _structure(epub)
        doc = ET.parse(opf)
        authors = [a.text for a in doc.findall('.//{*}creator') if a.text]
        tags = {a.get('name'): a.get('content') for a in doc.findall('.//{*}meta')}
        series = metadata['series']
        number = metadata['number']
        if (doc.findtext('.//{*}title') != metadata['title']
                or authors != author_names(metadata['author'])
                or (series and tags.get('calibre:series') != series)
                or (number is not None and float(tags.get('calibre:series_index', 'nan')) != number)):
            raise Problem('VERIFY_FAILED', reason='epub_metadata')
        metadata['author'] = ' & '.join(authors)
        # A renamed series can retain the old book's index. Calibre also defaults an
        # absent index to 1, which must not turn every unnumbered book into volume 1.
        if original is not None and tags.get('calibre:series'):
            metadata['series'] = tags['calibre:series']
            if number is None and (original.find('.//{*}meta[@name="calibre:series_index"]') is not None
                                   or original.find('.//{*}meta[@property="group-position"]') is not None):
                value = float(tags.get('calibre:series_index', 'nan'))
                if not math.isfinite(value) or value < 0:
                    raise Problem('VERIFY_FAILED', reason='epub_metadata')
                metadata['number'] = value
    except (BadZipFile, ET.ParseError, ValueError, KeyError, FileNotFoundError) as exc:
        raise Problem('VERIFY_FAILED', reason='epub_readback') from exc
    has_cover = original is not None and (
        original.find('.//{*}meta[@name="cover"]') is not None
        or any('cover-image' in item.get('properties', '').split() for item in original.findall('.//{*}item')))
    return _check_cover(cover, images or has_cover)


def _convert(temp, source, output, args):
    from kindletool.comics.workflow import digest, extract_archive
    if source.is_dir() or source.suffix.lower() == '.cbz':
        from kindletool.comics.epub import build
        pages = source
        if source.is_file():
            pages = temp / 'pages'
            original = digest(source)
            try:
                extract_archive(source, pages)
            except (ValueError, RuntimeError, BadZipFile) as exc:
                raise Problem('INVALID_INPUT', reason='invalid_archive') from exc
            if digest(source) != original:
                raise Problem('INPUT_CHANGED')
        result = build(pages, output, title=args.title, author=args.author, series=args.series,
                       number=args.number, direction=args.direction or 'ltr')
        return result, None

    fmt = source.suffix.lower()
    if fmt not in ('.txt', '.docx', '.epub') or not source.is_file():
        raise Problem('INPUT_FORMAT')
    if args.direction:
        raise Problem('INVALID_OPTIONS', '翻页方向仅适用于页图目录或 CBZ。')
    import shutil
    original = digest(source)
    copy = temp / ('source' + fmt)
    shutil.copyfile(source, copy)
    if digest(copy) != original:
        raise Problem('INPUT_CHANGED')
    flags = ['--title', args.title, '--authors', args.author]
    if args.series:
        flags.extend(['--series', args.series])
    if args.number is not None:
        flags.extend(['--index' if fmt == '.epub' else '--series-index', str(args.number)])
    original_package = None
    if fmt == '.epub':
        try:
            with ZipFile(copy) as original_book:
                original_package = _structure(original_book)
        except (ValueError, RuntimeError, KeyError, ET.ParseError, BadZipFile) as exc:
            raise Problem('INVALID_INPUT', reason='epub_structure') from exc
        copy.rename(output)
        run_calibre(temp / 'profile', 'ebook-meta', output, *flags)
    else:
        if fmt == '.txt':
            try:
                if not copy.read_text(encoding='utf-8-sig').strip():
                    raise Problem('INPUT_EMPTY')
            except UnicodeError as exc:
                raise Problem('INPUT_FORMAT', reason='utf8') from exc
            flags.extend(['--input-encoding', 'utf-8'])
        if '&&' in args.author:
            # Calibre's EPUB 2 reader splits a literal ampersand into two authors.
            flags.extend(['--epub-version', '3'])
        run_calibre(temp / 'profile', 'ebook-convert', copy, output, *flags)
        if args.number == 0:
            # ebook-convert skips zero; ebook-meta can explicitly write the prequel index.
            run_calibre(temp / 'profile', 'ebook-meta', output, '--index', '0')
    if digest(source) != original:
        raise Problem('INPUT_CHANGED')
    return dict(sha256=digest(output), bytes=output.stat().st_size, input_sha256=original), original_package


def _target(root, metadata):
    title, series, number = (metadata[k] for k in ('title', 'series', 'number'))
    label = ebook_name(series or title)
    if number is not None:
        folder = 'EPUB ' + str(number).removesuffix('.0')
    elif series:
        folder = 'EPUB - ' + ebook_name(title)
    else:
        folder = 'EPUB'
    return root / 'ready' / label / folder


def _occupied(target, meta):
    if target.exists() or target.is_symlink() or target.is_junction():
        raise Problem('OUTPUT_CONFLICT', path=str(target), series=meta['series'], number=meta['number'])


def pack(root, args):
    from kindletool.comics.epub import author_names
    from kindletool.comics.workflow import digest
    if not args.input.exists():
        raise Problem('INPUT_MISSING')
    if args.input.is_symlink() or args.input.is_junction():
        raise Problem('INVALID_INPUT', reason='link')
    source = args.input.resolve(strict=True)
    for key in ('title', 'series', 'author'):
        value = getattr(args, key)
        if value and (not value.strip() or value.lstrip().startswith('-') or any(ord(c) < 32 for c in value)):
            raise Problem('INVALID_OPTIONS', '书名、系列名及作者需要有效文字。')
        setattr(args, key, ' '.join(value.split()))
    if not args.title or not args.author:
        raise Problem('INVALID_OPTIONS', '请给出书名和作者。')
    author_names(args.author)
    if args.number is not None and (not args.series or not math.isfinite(args.number) or args.number < 0):
        raise Problem('INVALID_OPTIONS', '系列编号需为非负数，且需要系列名。')
    name = ebook_name(args.title) + '.epub'
    meta = dict(title=args.title, author=args.author, series=args.series, number=args.number)
    target = _target(root, meta)
    if source.is_dir() and any(p.is_relative_to(source) for p in (target, root / 'catalog' / 'staging')):
        raise Problem('INVALID_OPTIONS', '请将输入页图与成品目录分开。')
    if args.number is not None or source.is_dir() or source.suffix.lower() != '.epub':
        _occupied(target, meta)
    with TemporaryDirectory(dir=directory(root, 'catalog', 'staging')) as tempdir:
        temp = Path(tempdir)
        stage = directory(temp, 'edition')
        book = stage / name
        result, original = _convert(temp, source, book, args)
        images = 'pages' in result
        cover = _readback(temp, book, meta, images, original)
        if digest(book) != result['sha256']:
            raise Problem('VERIFY_FAILED', reason='digest')
        receipt = dict(schema_version=1, state='verified', **meta, **result, filename=name,
                       mtime_ns=book.stat().st_mtime_ns, cover=cover, calibre_verified=True)
        (stage / 'book.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
        target = _target(root, meta)
        directory(root, 'ready', target.parent.name)
        _occupied(target, meta)  # An imported EPUB may supply its own series and number.
        publish(root, stage, target)
    details = f"共 {result['chapters']} 章、{result['pages']} 页，" if images else ''
    return dict(schema_version=1, state='completed', exit_code=0, **meta, file=str(target / name),
                receipt=str(target / 'book.json'), sha256=result['sha256'], bytes=result['bytes'],
                chapters=result.get('chapters'), pages=result.get('pages'), cover=cover,
                calibre_verified=True, reply=f'《{args.title}》已制成 EPUB，{details}Calibre 已回读书目信息。')


def main(argv):
    parser = Parser(prog='kindle.py library', allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    create = commands.add_parser('pack', help='从页图、CBZ、TXT、DOCX 或 EPUB 生成新书', allow_abbrev=False)
    create.add_argument('--input', type=library_path, required=True)
    create.add_argument('--title', required=True)
    create.add_argument('--author', required=True)
    create.add_argument('--series', default='')
    create.add_argument('--number', type=float)
    create.add_argument('--direction', choices=('ltr', 'rtl'))
    catalog = commands.add_parser('index', help='生成带链接的独立 Calibre 目录', allow_abbrev=False)
    catalog.add_argument('--apply', action='store_true', help='写入新版目录，默认仅预览')
    catalog.add_argument('--title', help='只整理指定作品')
    for sub in (create, catalog):
        view = sub.add_mutually_exclusive_group()
        view.add_argument('--text', action='store_true')
        view.add_argument('--json', action='store_true')
    stage = argv[0]
    try:
        args = parser.parse_args(argv)
        if stage == 'pack':
            result = pack(ROOT, args)
        else:
            from .index import organize
            result = organize(ROOT, args.title, args.apply)
    except (Exception, KeyboardInterrupt) as exc:
        problem = classify(exc, stage)
        if isinstance(exc, BadZipFile):
            problem = Problem('INVALID_INPUT', reason='invalid_archive')
        failure = problem.outcome()
        if problem.context.get('reason') == 'epub_structure':
            failure['next_action']['message'] = '此 EPUB 的资源、阅读顺序或压缩包不完整。请检查原书或换用完整副本。'
        if problem.code == 'INPUT_FORMAT':
            failure['next_action']['message'] = '选择页图目录、CBZ、UTF-8 文本、DOCX 或 EPUB。'
        if stage == 'index' and problem.code == 'BOOK_NOT_FOUND':
            failure['next_action']['message'] = '用 library audit 核对已保存的书名和版本。'
        context = problem.context
        if stage == 'index' and problem.code == 'CALIBRE_PATH_LIMIT' and 'root_limit' in context:
            failure['error']['message'] = (f"书目路径长 {context['length']} 个字符，Calibre 上限为 "
                                           f"{context['limit']} 个字符（{context['path']}）")
            failure['next_action']['message'] = (f"将书库根路径缩短到 {context['root_limit']} 个字符以内，"
                                                 "用 doctor 核对 data_root 后重新预览。")
        if stage == 'index' and problem.code == 'OUTPUT_CONFLICT':
            path = context.get('file') or context.get('path', '')
            failure['error']['message'] = f'已有目录无法通过校验（{path}）'
            failure['next_action']['message'] = ('请关闭 Calibre，核对并备份原目录。需要重建时，'
                                                 f"先将目录 {context.get('path', '')} 改名保留，再按原范围预览。")
        elif problem.code == 'OUTPUT_CONFLICT':
            path = context.get('path', '')
            if context.get('number') is not None:
                number = str(context['number']).removesuffix('.0')
                failure['error']['message'] = f"《{context['series']}》第 {number} 册已占用（{path}）"
                failure['next_action']['message'] = ('先用 library audit 核对已有版本。新增时请选用空闲的'
                                                     '系列编号 --number 或另一个系列 --series。')
            else:
                failure['error']['message'] = f'成品目录已占用（{path}）'
                failure['next_action']['message'] = '请用 library audit 核对已有版本，另选书名或系列。'
        if problem.code == 'INVALID_OPTIONS' and not any('\u4e00' <= c <= '\u9fff' for c in problem.detail):
            failure['next_action']['message'] = f'查看 library {stage} --help，核对所需参数。'
        result = storage.check() or enrich(dict(schema_version=1, **failure), stage=stage)
    if '--text' in argv and '--json' not in argv:
        print(result['reply'])
        if result.get('file') or result.get('report'):
            print(result.get('file') or result['report'])
    else:
        print(json.dumps(result, ensure_ascii=False))
    return result['exit_code']
