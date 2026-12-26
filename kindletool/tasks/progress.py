"""Atomic status snapshots, opt-in CLI rendering and a local heartbeat."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import sys
import threading
import time

from kindletool.comics.bundles import read_json, write_json
from kindletool.library import storage
from .errors import Problem, enrich
from .issues import EXITS, LABELS
from .view import write_report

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


def _read_status(path):
    try:
        data = read_json(path)
    except ValueError as exc:
        raise Problem('TASK_RECORD_INVALID') from exc
    if not isinstance(data, dict) or not isinstance(data.get('state'), str) or data['state'] not in EXITS:
        raise Problem('TASK_RECORD_INVALID')
    status = EXITS[data['state']]
    records = data.get('receipts', {})
    error = data.get('error')
    if (data.setdefault('exit_code', status) != status or not isinstance(records, dict)
            or any(not isinstance(r, dict) or 'path' not in r or 'count' not in r for r in records.values())
            or not isinstance(data.get('next_action') or {}, dict)
            or not isinstance(data.get('stage', ''), str)
            or bool(status) != bool(error)
            or (error and (not isinstance(error, dict) or not isinstance(error.get('code'), str)))):
        raise Problem('TASK_RECORD_INVALID')
    return data


def snapshot(job):
    path = job / 'status.json'
    if not path.is_file():
        raise Problem('TASK_MISSING')
    data = _read_status(path)
    if data['state'] == 'running':
        try:
            with exclusive(job / '.task.lock'):
                data = _read_status(path)
                if data['state'] == 'running':
                    data.update(Problem('INTERRUPTED').outcome())
        except Problem as exc:
            if exc.code != 'TASK_BUSY':
                raise
    # Keep old status files intact. A lost worker may have left a running reply.
    try:
        return enrich(data)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise Problem('TASK_RECORD_INVALID') from exc


def render(data, mode):
    if mode == 'off':
        return
    event = {k: data[k] for k in ('task_id', 'seq', 'state', 'stage', 'done', 'total', 'unit',
                                   'heartbeat_at', 'last_progress_at', 'usb_released', 'free_bytes',
                                   'error', 'next_action', 'reply') if k in data}
    if mode == 'events':
        if event.get('error'):
            # Keep diagnostics in status.json, out of live notifications.
            event['error'] = {**event['error'], 'detail': event['error']['message']}
        print(json.dumps(event, ensure_ascii=False), file=sys.stderr, flush=True)
        return
    done, total = event.get('done', 0), event.get('total', 0)
    n = min(18, 18 * done // total) if total else 0
    bar = '█' * n + '░' * (18 - n)
    count = f'[{bar}] {done}/{total} {event.get("unit", "")}' if total else '…'
    symbol = {'completed': '✓', 'running': '▶', 'planned': '◇'}.get(event['state'], '!')
    label = LABELS.get(event.get('stage'), '任务')
    msg = (f'! {event["error"]["code"]}  {event["reply"]}' if event.get('error')
           else f'{symbol} {label} {count}')
    if event.get('usb_released') and not event.get('error'):
        msg += '  USB 可拔线'
    update = sys.stderr.isatty() and event['state'] == 'running'
    print(('\r' if sys.stderr.isatty() else '') + msg.ljust(58),
          file=sys.stderr, end='' if update else '\n', flush=True)


def watch(job, mode):
    last = None
    while True:
        data = snapshot(job)
        if (data.get('seq'), data['state']) != last:
            render(data, mode)
            last = (data.get('seq'), data['state'])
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
            if not heartbeat or 'reply' not in self.data:
                self.data.update(enrich(self.data))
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
