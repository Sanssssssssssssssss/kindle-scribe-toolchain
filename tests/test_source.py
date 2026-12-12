"""Exercise actual HTTP retries and JPEG resume without accessing a manga service."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from PIL import Image
from kindle_source import download_image, load_backend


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


if __name__ == '__main__':
    unittest.main()
