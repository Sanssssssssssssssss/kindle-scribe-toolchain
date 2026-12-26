"""Read the exported EPUB as an independent consumer and exercise failure boundaries."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZIP_STORED, ZipFile

from PIL import Image

from kindletool.comics import epub
from kindletool.library import organize
from kindletool.tasks.errors import PipelineError, Problem


class ComicEPUB(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.root / 'pages'
        self.source.mkdir()
        self.book = self.root / '星港.epub'
        self.meta = dict(title='星港 <1>', author='林舟', series='群星 & 海', number=1.5)

    def test_reader_sees_original_pages_cover_series_and_order(self):
        for ch in (10, 1, 2):
            folder = self.source / f'第{ch}话'
            folder.mkdir()
            for page in (10, 2, 1):
                Image.new('L', (64, 80), ch * 10 + page).save(folder / f'{page}.png')
        result = epub.build(self.source, self.book, **self.meta)
        self.assertEqual(result['sha256'], sha256(self.book.read_bytes()).hexdigest())
        with ZipFile(self.book) as z:
            self.assertEqual(z.namelist()[0], 'mimetype')
            self.assertEqual(z.getinfo('mimetype').compress_type, ZIP_STORED)
            self.assertEqual(z.read('mimetype'), b'application/epub+zip')
            opf = ET.fromstring(z.read('META-INF/container.xml')).find('.//{*}rootfile').get('full-path')
            package = ET.fromstring(z.read(opf))
            base = opf.rsplit('/', 1)[0] + '/'
            self.assertEqual(package.findtext('.//{*}title'), '星港 <1>')
            self.assertEqual(package.findtext('.//{*}creator'), '林舟')
            self.assertEqual(package.findtext('.//{*}meta[@property="belongs-to-collection"]'), '群星 & 海')
            self.assertEqual(package.findtext('.//{*}meta[@property="group-position"]'), '1.5')
            spine = package.find('{*}spine')
            self.assertEqual(spine.get('page-progression-direction'), 'ltr')
            manifest = {item.get('id'): item.get('href') for item in package.find('{*}manifest')}
            page_links = [manifest[item.get('idref')] for item in spine]
            cover = package.find('.//{*}item[@properties="cover-image"]').get('href')
            self.assertEqual(z.read(base + cover), (self.source / '第1话/1.png').read_bytes())
            pixels = []
            for link in page_links:
                xhtml = ET.fromstring(z.read(base + link))
                data = z.read(base + xhtml.find('.//{*}img').get('src'))
                with Image.open(BytesIO(data)) as frame:
                    self.assertEqual(frame.size, (64, 80))
                    pixels.append(frame.getpixel((0, 0)))
            self.assertEqual(pixels, [11, 12, 20, 21, 22, 30, 101, 102, 110])
            nav = package.find('.//{*}item[@properties="nav"]')
            toc = ET.fromstring(z.read(base + nav.get('href')))
            self.assertEqual([(a.text, page_links.index(a.get('href')) + 1) for a in toc.findall('.//{*}a')],
                             [('第1话', 1), ('第2话', 4), ('第10话', 7)])
        second = epub.build(self.source, self.root / 'again.epub', **self.meta)
        self.assertEqual(second['sha256'], result['sha256'])

    def test_multiple_creators_and_literal_ampersand_are_distinct(self):
        Image.new('L', (32, 64)).save(self.source / '1.png')
        epub.build(self.source, self.book, title='初卷', author='张三&李四 and R&&D 工作室', series='群星', number=0)
        with ZipFile(self.book) as z:
            package = ET.fromstring(z.read('OEBPS/content.opf'))
        self.assertEqual([c.text for c in package.findall('.//{*}creator')], ['张三', '李四', 'R&D 工作室'])
        self.assertEqual(package.findtext('.//{*}meta[@property="group-position"]'), '0')

    def test_readback_preserves_an_explicit_index_and_rejects_corrupt_cover_data(self):
        page = self.source / '1.png'
        Image.new('L', (32, 64)).save(page)
        for number in (2.5, None):
            with self.subTest(number=number):
                book = self.root / f'book-{number}.epub'
                epub.build(self.source, book, **{**self.meta, 'number': number})
                with ZipFile(book) as z:
                    original = ET.fromstring(z.read('OEBPS/content.opf'))
                # Calibre exports 1 in its sidecar even if the source supplied no index.
                sidecar = ('<metadata><title>星港</title><creator>林舟</creator>'
                           '<meta name="calibre:series" content="新系列"/>'
                           f'<meta name="calibre:series_index" content="{number or 1}"/></metadata>')
                (self.root / 'readback.opf').write_text(sidecar, encoding='utf-8')
                cover = self.root / 'cover'
                cover.write_bytes(page.read_bytes())
                meta = dict(title='星港', author='林舟', series='新系列', number=None)
                with patch.object(organize, 'run_calibre', return_value=''):
                    self.assertTrue(organize._readback(self.root, book, meta, False, original))
                    self.assertEqual(meta['number'], number)
                    cover.write_bytes(b'damaged image')
                    with self.assertRaises(Problem) as error:
                        organize._readback(self.root, book, meta, False, original)
                    self.assertEqual(error.exception.context['reason'], 'epub_cover')

    def test_bad_page_or_ambiguous_inventory_leaves_no_output(self):
        first = self.source / '1.png'
        Image.new('L', (60, 90), 91).save(first)
        for name, code in [('2.png', 'PAGE_UNREADABLE'), ('01.png', 'PAGE_CONFLICT'),
                           ('2.heic', 'INPUT_FORMAT'), ('2.cbz', 'INPUT_FORMAT')]:
            with self.subTest(name=name):
                other = self.source / name
                other.write_bytes(b'broken file')
                with self.assertRaises(PipelineError) as failure:
                    epub.build(self.source, self.book, **self.meta)
                self.assertEqual(failure.exception.problem.code, code)
                self.assertFalse(self.book.exists())
                self.assertEqual(other.read_bytes(), b'broken file')
                other.unlink()

    def test_fractional_chapters_and_mixed_tree(self):
        for name in ('第1.5话', '第1话', '第2话'):
            folder = self.source / name
            folder.mkdir()
            Image.new('L', (20, 20)).save(folder / '1.png')
        result = epub.build(self.source, self.book, direction='rtl', **self.meta)
        self.assertEqual(result['bookmarks'], [['第1话', 1], ['第1.5话', 2], ['第2话', 3]])
        Image.new('L', (20, 20)).save(self.source / '2.png')
        with self.assertRaises(PipelineError):
            epub.build(self.source, self.root / 'ambiguous.epub', **self.meta)

    def test_source_mutation_and_existing_destinations_are_protected(self):
        page = self.source / '1.bmp'
        Image.new('RGB', (32, 24), 'white').save(page)
        with self.assertRaises(PipelineError):
            epub.build(self.source, self.source / 'output.epub', **self.meta)
        self.book.write_bytes(b'previous edition')
        with self.assertRaises(PipelineError):
            epub.build(self.source, self.book, **self.meta)
        self.assertEqual(self.book.read_bytes(), b'previous edition')
        self.book.unlink()
        verify = epub._verify

        def change(*args):
            verify(*args)
            page.write_bytes(b'new page')

        with patch.object(epub, '_verify', side_effect=change):
            with self.assertRaises(PipelineError) as failure:
                epub.build(self.source, self.book, **self.meta)
        self.assertEqual(failure.exception.problem.code, 'INPUT_CHANGED')
        self.assertEqual(page.read_bytes(), b'new page')
        self.assertFalse(self.book.exists())
