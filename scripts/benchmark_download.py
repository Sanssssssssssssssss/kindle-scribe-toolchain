"""Compare the pinned one-request client with connection reuse on a local HTTP fixture."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
from io import BytesIO
import json
from pathlib import Path
from statistics import median
import sys
from threading import Lock, Thread
from time import perf_counter, sleep

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kindletool.comics.source import load_backend
from kindletool.comics.transport import MAX_WORKERS


def benchmark(pages=96, workers=8, rounds=3, setup_ms=30):
    backend = ROOT / 'vendor/copymanga/copymanga_downloader.py'
    spec = importlib.util.spec_from_file_location('baseline', backend)
    original = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(original)
    pooled = load_backend(backend)
    images = []
    for i in range(pages):
        buf = BytesIO()
        Image.new('RGB', (240, 320), (i % 256, 40, 80)).save(buf, 'JPEG')
        images.append(buf.getvalue())
    expected = [sha256(v).hexdigest() for v in images]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        disable_nagle_algorithm = True
        sockets = 0
        lock = Lock()

        def log_message(self, *args):
            pass

        def setup(self):
            super().setup()
            with self.lock:
                Handler.sockets += 1
            sleep(setup_ms / 1000)

        def do_GET(self):
            image = images[int(self.path[1:])]
            sleep(.004)
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Content-Length', str(len(image)))
            self.end_headers()
            self.wfile.write(image)

    class Server(ThreadingHTTPServer):
        request_queue_size = 64

    server = Server(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    samples = {'baseline': [], 'pooled': []}
    try:
        for run in range(rounds):
            order = [('baseline', original), ('pooled', pooled)]
            for name, client in order[::1 if run % 2 == 0 else -1]:
                pooled.fetch_image_bytes.direct.clear()

                def get(i):
                    data, _ = client.fetch_image_bytes(f'http://127.0.0.1:{server.server_port}/{i}',
                        timeout=5, retries=0, retry_base_sec=0, retry_jitter_sec=0)
                    return sha256(data).hexdigest()

                before = Handler.sockets
                start = perf_counter()
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    received = list(pool.map(get, range(pages)))
                if received != expected:
                    raise ValueError('The HTTP payload or order changed')
                samples[name].append({'seconds': round(perf_counter()-start, 4),
                                      'connections': Handler.sockets - before})
    finally:
        pooled.fetch_image_bytes.direct.clear()
        server.shutdown()
        server.server_close()
        thread.join()
    times = {k: median(r['seconds'] for r in v) for k, v in samples.items()}
    return {'transport': 'loopback HTTP/1.1', 'workers': workers, 'pages': pages,
            'setup_ms': setup_ms, 'response_ms': 4, 'ordered_hashes_match': True, 'samples': samples,
            'median_seconds': times, 'speedup': round(times['baseline'] / times['pooled'], 2)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers', type=int, choices=range(1, MAX_WORKERS + 1), default=8)
    parser.add_argument('--pages', type=int, default=96)
    parser.add_argument('--runs', type=int, default=3)
    parser.add_argument('--setup-ms', type=int, default=30)
    args = parser.parse_args()
    if min(args.runs, args.pages) <= 0 or args.setup_ms < 0:
        parser.error('Invalid sample dimensions')
    print(json.dumps(benchmark(args.pages, args.workers, args.runs, args.setup_ms)))
