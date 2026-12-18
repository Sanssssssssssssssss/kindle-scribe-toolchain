"""Exercise actual HTTP retries and JPEG resume without accessing a manga service."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from kindletool.comics import bundles
from kindletool.comics.source import CHAPTER, GROUP, download, download_image, load_backend, ordered_pages
from kindletool.comics.workflow import check_inputs, main, read_profile, source_chapters


class OrderingTest(unittest.TestCase):
    def test_source_order_is_not_filename_order_and_signatures_can_rotate(self):
        chapter = {'uuid': 'c', 'size': 3}
        def result(words, urls, key):
            contents = [{'url': f'https://example.org/{page}?token={key}'} for page in urls]
            return ordered_pages({'chapter': {**chapter, 'words': words, 'contents': contents}}, chapter)
        data, fingerprint = result([2, 0, 1], 'cab', 1)
        self.assertEqual([p['url'].split('?')[0][-1] for p in data['chapter']['contents']], list('abc'))
        self.assertEqual(result([1, 2, 0], 'bca', 2)[1], fingerprint)
        self.assertNotEqual(result([1, 0, 2], 'bca', 2)[1], fingerprint)
        for bad in ([1, 2, 3], [0, 0, 1], [1], [False, 1, 2], None):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'permutation'):
                result(bad, 'abc', 1)
        with self.assertRaisesRegex(ValueError, 'length'):
            result([0, 1], 'ab', 1)


class SourceTest(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        stream=BytesIO()
        Image.new('RGB',(64,96),'blue').save(stream,'JPEG')
        self.content=stream.getvalue()
        test=self
        class Handler(BaseHTTPRequestHandler):
            calls=0
            def log_message(self,*args): pass
            def do_GET(self):
                Handler.calls+=1
                if Handler.calls==1:
                    self.send_response(503)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header('Content-Type','image/jpeg')
                self.end_headers()
                self.wfile.write(test.content)
        self.handler=Handler
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.thread=Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        def close():
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=3)
        self.addCleanup(close)
        self.backend=load_backend(Path(__file__).resolve().parents[1]/'vendor/copymanga/copymanga_downloader.py')

    def download(self,skip=True):
        return download_image(self.backend,f'http://127.0.0.1:{self.server.server_port}/page',
            self.root/'0001.webp',skip,image_timeout_sec=3,api_retries=1,
            retry_base_sec=0,retry_jitter_sec=0,image_interval_sec=0)

    def test_retry_then_jpeg_resume_does_not_repeat_the_request(self):
        self.assertTrue(self.download().startswith('OK'))
        self.assertEqual(self.handler.calls,2)
        self.assertEqual((self.root/'0001.jpg').read_bytes(),self.content)
        self.assertTrue(self.download().startswith('SKIP'))
        self.assertEqual(self.handler.calls,2)

    def test_corrupt_existing_page_is_retained_and_replaced_with_valid_data(self):
        (self.root/'0001.webp').write_bytes(b'broken')
        self.download()
        self.assertEqual((self.root/'0001.jpg').read_bytes(),self.content)
        self.assertEqual(len(list(self.root.glob('*.invalid-*'))),1)

    def test_changed_valid_source_does_not_overwrite_the_original(self):
        self.download()
        original=(self.root/'0001.jpg').read_bytes()
        changed=BytesIO()
        Image.new('RGB',(64,96),'red').save(changed,'JPEG')
        self.content=changed.getvalue()
        with self.assertRaisesRegex(ValueError,'new directory'):
            self.download(skip=False)
        self.assertEqual((self.root/'0001.jpg').read_bytes(),original)

    def prepare_group(self):
        rows = [{'name': 'Chapter ' + str(i), 'uuid': str(i), 'index': i - 1} for i in (1, 2)]
        self.backend.get_comic = Mock(return_value={
            'comic': {'path_word': 'comic', 'name': 'Fixture', 'author': [{'name': 'Tester'}]},
            'groups': {'default': {'name': 'Series', 'count': 2}}})
        self.backend.get_group_chapters = Mock(return_value=rows)
        url = f'http://127.0.0.1:{self.server.server_port}/page'
        self.details = [{'chapter': {**row, 'contents': [{'url': url}, {'url': url}]}} for row in rows]
        self.backend.get_chapter = Mock(side_effect=self.details)
        self.handler.calls = 1
        return self.backend.build_parser().parse_args([
            'download-group', 'comic', '--group', 'default', '--output-root', str(self.root), '--skip-existing'])

    def test_interrupted_group_resumes_only_missing_chapters_then_replays_offline(self):
        self.prepare_group()
        self.backend.get_chapter.side_effect = [self.details[0], OSError('offline'), self.details[1]]
        job = self.root / 'job'
        command = ['fetch', 'comic', '--job', str(job)]
        with patch('kindletool.comics.source.load_backend', return_value=self.backend), \
                patch('kindletool.comics.workflow.build_job') as build, patch('builtins.print'):
            with self.assertRaisesRegex(OSError, 'offline'):
                main(command)
            build.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'Incomplete'):
                source_chapters(job / 'downloads')
            main(command)
            profile = json.loads((job / 'workflow.json').read_text('utf-8'))
            self.assertEqual(profile['authors'], ['Tester'])
            self.assertEqual([len(c['files']) for c in profile['chapters']], [2, 2])
            self.assertEqual([call.args[1] for call in self.backend.get_chapter.call_args_list], ['1', '2', '2'])
            main(command)
            self.assertEqual(self.backend.get_comic.call_count, 2)
            self.assertEqual(self.handler.calls, 5)
            self.assertEqual(build.call_count, 2)
            with self.assertRaisesRegex(ValueError, 'selection changed'):
                main([*command, '--group', 'other'])

    def test_partial_download_and_modified_page_cannot_be_planned(self):
        args = self.prepare_group()
        args.max_images = 1
        with patch('builtins.print'):
            path = download(self.backend, args)
            with self.assertRaisesRegex(ValueError, 'Incomplete'):
                source_chapters(path)
            args.max_images = None
            self.backend.get_chapter.side_effect = self.details
            download(self.backend, args)
            self.assertEqual(self.handler.calls, 5)
            page = next(path.rglob('*.jpg'))
            page.write_bytes(b'corrupt page')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                main(['plan', '--input', str(path), '--author', 'Author', '--title', 'Test',
                      '--job', str(self.root / 'job')])
            self.backend.get_chapter.side_effect = lambda comic, key, **kw: self.details[int(key) - 1]
            download(self.backend, args)
            self.assertEqual(page.read_bytes(), self.content)
            self.assertEqual(self.handler.calls, 6)

    def test_malformed_or_missing_pages_block_the_entire_group(self):
        args = self.prepare_group()
        self.details[0]['chapter']['contents'][1] = {}
        with patch('builtins.print'), self.assertRaisesRegex(ValueError, 'missing image URLs'):
            download(self.backend, args)
        self.assertEqual(self.handler.calls, 1)
        self.backend.get_group_chapters.return_value.pop()
        with self.assertRaisesRegex(ValueError, 'incomplete chapter list'):
            download(self.backend, args)

    def test_resume_refuses_changed_page_identity_before_writing(self):
        args = self.prepare_group()
        args.max_images = 1
        first = self.details[0]['chapter']
        first['contents'][1]['url'] += '-second'
        first['words'] = [1, 0]
        with patch('builtins.print'):
            path = download(self.backend, args)
            args.max_images = None
            first['words'] = [0, 1]
            self.backend.get_chapter.side_effect = self.details
            calls = self.handler.calls
            with self.assertRaisesRegex(ValueError, 'identity changed'):
                download(self.backend, args)
        self.assertEqual(self.handler.calls, calls)
        self.assertEqual(len(list(path.rglob('*.jpg'))), 2)

    def test_legacy_order_requires_new_destination_without_invalidating_receipts(self):
        args = self.prepare_group()
        job = self.root / 'job'
        with patch('builtins.print'):
            path = download(self.backend, args)
            main(['plan', '--input', str(path), '--title', 'Fixture', '--author', 'Tester', '--job', str(job)])
        receipt = next(path.rglob(CHAPTER))
        data = json.loads(receipt.read_text('utf-8'))
        del data['order_sha256']
        receipt.write_text(json.dumps(data), 'utf-8')
        previous = (path / GROUP).read_bytes()
        with self.assertRaisesRegex(ValueError, 'earlier download'):
            download(self.backend, args)
        self.assertEqual((path / GROUP).read_bytes(), previous)
        with patch('kindle.reading_device') as device, patch('kindletool.library.bundle_account.apply_tags') as tags, \
                patch('kindletool.comics.workflow.kcc_command') as kcc:
            for action in ('pdf', 'build', 'run', 'install', 'tags'):
                with self.subTest(action=action), self.assertRaisesRegex(ValueError, 'Unverified page order'):
                    main([action, '--job', str(job)])
            with patch('subprocess.run') as spawn:
                for action in ('build', 'install', 'tags', 'publish-tags'):
                    with patch('sys.argv', ['organize', action, '--job', str(job)]), \
                            self.assertRaisesRegex(ValueError, 'Unverified page order'):
                        bundles.main()
                spawn.assert_not_called()
            device.assert_not_called()
            tags.assert_not_called()
            kcc.assert_not_called()
        self.assertTrue(check_inputs(read_profile(job), legacy_readback=True))

    def test_query_page_numbers_are_part_of_the_download_identity(self):
        args = self.prepare_group()
        args.max_images = 1
        first = self.details[0]['chapter']
        for i, page in enumerate(first['contents']):
            page['url'] += f'?page={i}&token=temporary'
        with patch('builtins.print'):
            path = download(self.backend, args)
            before = self.handler.calls
            first['words'] = [1, 0]
            self.backend.get_chapter.side_effect = self.details
            args.max_images = None
            with self.assertRaisesRegex(ValueError, 'identity changed'):
                download(self.backend, args)
        self.assertEqual(self.handler.calls, before)
        self.assertNotIn('temporary', next(path.rglob(CHAPTER)).read_text('utf-8'))

    def test_valid_replacement_after_interrupted_chapter_is_not_trusted(self):
        args = self.prepare_group()
        args.max_images = 1
        with patch('builtins.print'):
            folder = download(self.backend, args)
            swapped = next(folder.rglob('*.jpg'))
            Image.new('RGB', (64, 96), 'red').save(swapped)
            replacement = swapped.read_bytes()
            args.max_images = None
            self.backend.get_chapter.side_effect = self.details
            with self.assertRaisesRegex(ValueError, 'source page changed'):
                download(self.backend, args)
        self.assertEqual(swapped.read_bytes(), replacement)
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            source_chapters(folder)


if __name__ == '__main__':
    unittest.main()
