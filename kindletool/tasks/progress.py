"""Atomic status snapshots, opt-in CLI rendering and a local heartbeat."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import sys
import threading
import time

from kindletool.comics.bundles import read_json, write_json
from kindletool.library import storage
from .errors import Problem
from .view import write_report

LABELS = {'plan': '规划', 'pdf': '制作 PDF', 'native': '转换章节', 'bind': '合订',
          'inventory': '设备盘点', 'usb': '传书回读', 'archive': '归档移出',
          'audit': '核对书目', 'tags': '系列标签', 'cleanup': '移出旧标签', 'done': '交付'}
HEARTBEAT = 10


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


@contextmanager
def exclusive(path):
    import msvcrt
    with path.open('a+b') as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise Problem('TASK_BUSY') from exc
        yield


def snapshot(job):
    path = job / 'status.json'
    if not path.is_file():
        raise Problem('TASK_MISSING')
    data = read_json(path)
    if data['state'] == 'running':
        try:
            with exclusive(job / '.task.lock'):
                data = read_json(path)
                if data['state'] == 'running':
                    data.update(Problem('INTERRUPTED').outcome())
        except Problem as exc:
            if exc.code != 'TASK_BUSY':
                raise
    return data


def render(data, mode):
    if mode == 'off':
        return
    event = {k: data[k] for k in ('task_id', 'seq', 'state', 'stage', 'done', 'total', 'unit',
                                   'heartbeat_at', 'last_progress_at', 'usb_released', 'free_bytes',
                                   'error', 'next_action') if k in data}
    if mode == 'events':
        print(json.dumps(event, ensure_ascii=False), file=sys.stderr, flush=True)
        return
    done, total = event['done'], event['total']
    n = min(18, 18 * done // total) if total else 0
    bar = '█' * n + '░' * (18 - n)
    count = f'[{bar}] {done}/{total} {event["unit"]}' if total else '…'
    symbol = {'completed': '✓', 'running': '▶', 'planned': '◇'}.get(event['state'], '!')
    label = LABELS.get(event['stage'], event['stage'].replace('verify_', '校验 '))
    msg = f'{symbol} {label} {count}'
    if event.get('usb_released'):
        msg += '  USB 可拔线'
    update = sys.stderr.isatty() and event['state'] == 'running'
    print(('\r' if sys.stderr.isatty() else '') + msg.ljust(58),
          file=sys.stderr, end='' if update else '\n', flush=True)


def watch(job, mode):
    last = None
    while True:
        data = snapshot(job)
        if (data['seq'], data['state']) != last:
            render(data, mode)
            last = (data['seq'], data['state'])
        if data['state'] != 'running':
            return data
        time.sleep(0.5)


class Reporter:
    def __init__(self, job, data, mode):
        self.job, self.data, self.mode = job, data, mode
        self.guard = threading.RLock()
        self.finished = threading.Event()
        self.ticker = threading.Thread(target=self._tick, daemon=True)
        self.tick_error = None
        self.last_display = None
        self.last_page = 0

    def __enter__(self):
        self.ticker.start()
        return self

    def __exit__(self, *exc):
        self.finished.set()
        self.ticker.join()

    def _tick(self):
        try:
            while not self.finished.wait(HEARTBEAT):
                with self.guard:
                    if self.data['state'] == 'running':
                        self.emit(heartbeat=True)
        except OSError as exc:
            self.tick_error = exc

    def emit(self, heartbeat=False, **updates):
        with self.guard:
            if self.tick_error:
                raise self.tick_error
            unavailable = storage.check()
            if unavailable:
                raise OSError(unavailable['error']['code'])
            stamp = now()
            if not heartbeat:
                self.data['last_progress_at'] = stamp
            self.data.update(updates, heartbeat_at=stamp, seq=self.data.get('seq', 0) + 1)
            view = self.job / 'progress.html'
            visible = tuple(self.data.get(k) for k in ('stage', 'state', 'done', 'total', 'usb_released'))
            if self.data['state'] != 'running' or time.monotonic() - self.last_page > 1 or updates.get('usb_released'):
                stage = self.data['stage']
                try:
                    write_report(view, self.data, LABELS.get(stage, stage.replace('verify_', '校验 ')))
                    self.data['report'] = str(view)
                    self.last_page = time.monotonic()
                except (OSError, ValueError):
                    self.data.pop('report', None)
            write_json(self.job / 'status.json', self.data)
            if self.mode == 'events' or visible != self.last_display:
                render(self.data, self.mode)
                self.last_display = visible

    def stage(self, stage, total=0, unit='', done=0, **updates):
        self.emit(stage=stage, done=done, total=total, unit=unit, **updates)

    def advance(self, done, **fields):
        if done > self.data['total'] or done < self.data['done']:
            raise Problem('VERIFY_FAILED', '进度超出计划范围。')
        self.emit(done=done, **fields)


def stream_events(report, row, converted):
    """Worker IDs can arrive out of order. Count distinct completed chapters."""
    if 'converted_chapter' in row:
        converted.add(row['converted_chapter'])
        report.advance(len(converted))
    elif 'pdf_chapters' in row:
        report.advance(row['pdf_chapters'])
    elif 'built' in row:
        if report.data['stage'] != 'bind':
            report.stage('bind', row['planned'], '册')
        report.advance(row['built'])
    elif 'installed' in row:
        report.advance(row['installed'], free_bytes=row['free_bytes'])
