"""Persistent reading requests backed by the Kindle USB and Calibre commands."""

import ctypes
from datetime import datetime, timezone
from errno import EACCES, EAGAIN, EDEADLK
from hashlib import file_digest, sha256
import json
import msvcrt
import os
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
from time import monotonic, sleep
import unicodedata
from uuid import uuid4

from kindletool import paths
from kindletool.library.catalog import NUMBERED, book_title, natural_key


NATIVE = {'.azw', '.azw1', '.azw3', '.azw4', '.kfx', '.mobi', '.pdf', '.prc', '.txt'}
COMICS = {'.cbz', '.cbr', '.cb7', '.zip', '.rar', '.7z'}
READING_FORMATS = ('.azw3', '.epub', '.pdf', '.mobi', '.cbz', '.cbr', '.cb7', '.fb2', '.docx', '.txt')
FINISHED_WANTS = {'sent', 'on_device', 'finished'}


def track_device_paths(queue, device_id, paths):
    """A local request can change independently of any copies already on a reader."""
    if device_id and paths:
        active = queue.setdefault('active_device_paths', {})
        active[device_id] = sorted(set(active.get(device_id, ())).union(paths))


def content_hash(path):
    if not path.is_dir():
        with path.open('rb') as stream:
            return file_digest(stream, 'sha256').hexdigest()
    result = sha256()
    for page in sorted(path.rglob('*')):
        if page.is_symlink() or page.is_junction():
            raise ValueError('请使用不含链接的漫画源目录。')
        if page.is_file():
            result.update(page.relative_to(path).as_posix().encode('utf-8') + b'\0')
            result.update(bytes.fromhex(content_hash(page)))
    return result.hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def title_key(title):
    title = unicodedata.normalize('NFKC', title).strip(' 《》〈〉「」『』').casefold()
    if not title:
        return ''
    map_string = ctypes.windll.kernel32.LCMapStringEx
    simplified_chinese = 0x02000000
    size = map_string('zh-CN', simplified_chinese, title, -1, None, 0, None, None, 0)
    if size:
        buffer = ctypes.create_unicode_buffer(size)
        if map_string('zh-CN', simplified_chinese, title, -1, buffer, size, None, None, 0):
            title = buffer.value
    return re.sub(r'\s+', '', title)


def save_json(path, value):
    with NamedTemporaryFile(mode='w', dir=path.parent, encoding='utf-8', delete=False) as stream:
        staging = Path(stream.name)
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    staging.replace(path)


def described_books(snapshot):
    for book in snapshot['books']:
        title, amazon_id = book_title(book)
        if (book['area'] == 'dictionaries'
                or ('oxford' in title.casefold() and 'dictionary' in title.casefold())):
            continue
        prefix, separator, suffix = title.partition(' - ')
        yield {**book, 'title': title, 'amazon_id': amazon_id,
               'series': prefix if separator else '', 'numbered': bool(NUMBERED.match(suffix))}


def select_books(snapshot, query, series=False, search=False):
    books = list(described_books(snapshot))
    key = title_key(query)
    if not key:
        return []
    exact_path = [book for book in books if book['path'].casefold() == query.casefold()]
    if exact_path and not series:
        return exact_path
    if series:
        matches = [book for book in books if title_key(book['series']) == key]
        return (sorted(matches, key=lambda book: (not book['numbered'], natural_key(book['title'])))
                if any(book['numbered'] for book in matches) else [])
    exact = [book for book in books if title_key(book['title']) == key]
    if exact or not search:
        return exact
    return [book for book in books if key in title_key(book['title'])]


def ebook_name(title):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', ' ', title)
    name = re.sub(r'\s+', ' ', name).strip(' .')[:110].rstrip(' .') or 'Kindle book'
    if re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', name, re.IGNORECASE):
        name = '_' + name
    return name


def add_commands(sub):
    parser = sub.add_parser('reading', help='管理想看、归档和移除队列')
    parser.add_argument('--state-dir', type=Path, help='指定阅读队列目录')
    commands = parser.add_subparsers(dest='reading_action', required=True)
    commands.add_parser('status', help='查看阅读队列和归档记录')
    commands.add_parser('sync', help='处理已确认的待办并核对移除结果')
    find = commands.add_parser('find', help='从 Kindle 书单按名称找书')
    find.add_argument('title')
    find.add_argument('--series', action='store_true')
    find.add_argument('--local-only', action='store_true', help='只读本地目录和缓存书单，不连接设备')
    want = commands.add_parser('want', help='记录想看，整理有文件的书并尝试传书')
    want.add_argument('title')
    delivery = want.add_mutually_exclusive_group()
    delivery.add_argument('--local-only', action='store_true', help='仅在电脑登记或准备，后续 sync 也不传书')
    delivery.add_argument('--allow-send', action='store_true', help='明确解除该条目的本地限制并尝试发送')
    want.add_argument('--file', type=Path)
    want.add_argument('--source-url')
    want.add_argument('--author')
    want.add_argument('--series')
    want.add_argument('--number', type=float)
    want.add_argument('--profile', choices=('KS', 'KS3', 'KSCS'))
    want.add_argument('--comic', action='store_true', default=None, help='将固定版式 EPUB 按漫画处理')
    want.add_argument('--manga', action='store_true', default=None, help='按右翻处理漫画')
    want.add_argument('--upscale', action='store_true', default=None, help='对较小的漫画页做 2× 超分')
    finish = commands.add_parser('finish', help='归档读完的书并移除设备上的个人文件')
    finish.add_argument('title', help='精确书名或设备文件路径')
    finish.add_argument('--series', action='store_true', help='明确选中整个系列')


class ReadingQueue:
    def __init__(self, root, directory, device, library, prepare):
        self.root = root
        self.directory = directory
        self.device = device
        self.library = library
        self.prepare = prepare
        self.state_path = directory / 'state.json'
        self.inventory_path = directory / 'inventory.json'
        self.state = (json.loads(self.state_path.read_text(encoding='utf-8'))
                      if self.state_path.is_file() else {'want': [], 'finished': []})
        # Device paths and backup IDs identify the original Kindle and stay verbatim.
        for item in self.state['want']:
            for key in ('source_file', 'staged_file', 'source_candidates'):
                if key in item:
                    item[key] = paths.relocate(item[key])
            if item.get('status') in ('sent', 'on_device'):
                track_device_paths(self.state, item.get('device_id'), item.get('device_paths'))
        for job in self.state.get('finished', []):
            for book in job.get('books', []):
                if 'backup' in book:
                    book['backup'] = paths.relocate(book['backup'])
        self.inventory = None
        self.connection_error = None

    def save(self):
        save_json(self.state_path, self.state)

    def save_inventory(self):
        self.inventory['book_count'] = self.inventory['matched'] = len(self.inventory['books'])
        save_json(self.inventory_path, self.inventory)

    def connect(self):
        try:
            self.inventory = self.device('inventory', '--limit', '0')
        except (OSError, ValueError) as error:
            self.connection_error = str(error)
        else:
            self.save_inventory()

    def find(self, args):
        snapshot = self.inventory
        if snapshot is None and self.inventory_path.is_file():
            snapshot = json.loads(self.inventory_path.read_text(encoding='utf-8'))
        matches = select_books(snapshot, args.title, args.series, search=True) if snapshot else []
        from .coverage import packed_books, select_paths
        warnings = []
        ready = self.root / 'ready'
        candidates = [(path, series, title) for path, series, title, _, _ in packed_books(ready, warnings)]
        parents = {path.parent.parent for path, _, _ in candidates}
        parents.update(Path(receipt).parent.parent for receipt in warnings)
        for folder in (self.root / 'inbox', ready):
            if folder.is_symlink() or folder.is_junction():
                continue
            for path in folder.glob('*'):
                if path not in parents and not path.is_symlink() and not path.is_junction():
                    candidates.append((path, '', path.name if path.is_dir() else path.stem))
        local = select_paths(args.title, candidates)
        source = 'live' if self.inventory is not None else 'cache' if snapshot is not None else 'none'
        device_note = {'live': f'设备匹配 {len(matches)} 项', 'cache': f'设备缓存匹配 {len(matches)} 项，实机待核对',
                       'none': '没有设备书目可供核对'}[source]
        reply = f'本机找到 {len(local)} 项候选。{device_note}。'
        if warnings:
            reply += f'有 {len(warnings)} 项本机记录需要复核。'
        return {'live': self.inventory is not None, 'matched': len(matches), 'device_source': source,
                'local_count': len(local), 'reply': reply,
                'local': [str(p) for p in sorted(local, key=lambda p: [natural_key(s) for s in p.parts])],
                'warnings': warnings,
                'books': matches if args.series else matches[:40]}

    def want(self, args):
        key = title_key(args.title)
        item = next((row for row in self.state['want'] if title_key(row['title']) == key), None)
        if item is None:
            item = {'id': 'W-' + uuid4().hex[:8], 'title': args.title.strip(), 'added': now(),
                    'status': 'waiting_for_source'}
            self.state['want'].append(item)
        if args.local_only:
            item['delivery'] = 'local_only'
        elif args.allow_send:
            item.pop('delivery', None)
        changes = {name: getattr(args, name) for name in
                   ('source_url', 'author', 'series', 'number', 'profile', 'comic', 'manga', 'upscale')
                   if getattr(args, name) is not None}
        if args.file is not None:
            changes['source_file'] = str(args.file.resolve())
            changes['explicit_file'] = True
        elif item['status'] == 'finished':
            item.pop('explicit_file', None)
            item['status'] = 'waiting_for_source'
        if any(item.get(name) != value for name, value in changes.items() if name != 'source_url'):
            item.pop('staged_file', None)
            item.pop('device_paths', None)
            item.pop('device_id', None)
            item['status'] = 'waiting_for_source'
        item.update(changes)
        item['requested'] = now()
        self.save()
        if item.get('delivery') == 'local_only' and args.file is None:
            return item
        self.process_want(item)
        return item

    def local_sources(self, title):
        key = title_key(title)
        inbox = self.root / 'inbox'
        matches = []
        if inbox.is_dir():
            for path in inbox.iterdir():
                if (path.is_dir() and title_key(path.name) == key
                        or path.suffix.casefold() in NATIVE | COMICS | set(READING_FORMATS)
                        and title_key(path.stem) == key):
                    matches.append(path.resolve())
        if matches:
            return list(dict.fromkeys(matches))
        for book in self.library():
            if title_key(book['title']) == key:
                files = [Path(path) for path in book.get('formats') or []]
                by_format = {file.suffix.casefold(): file for file in files if file.is_file()}
                first = next((by_format[suffix] for suffix in READING_FORMATS if suffix in by_format), None)
                if first is not None:
                    matches.append(first.resolve())
        return list(dict.fromkeys(matches))

    def process_want(self, item):
        item.pop('error', None)
        try:
            self.deliver(item)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            item['error'] = str(error)
        self.save()

    def deliver(self, item):
        local = item.get('delivery') == 'local_only'
        if not local and self.inventory and not item.get('explicit_file'):
            present = select_books(self.inventory, item['title']) or select_books(
                self.inventory, item['title'], series=True)
            if present:
                item.update(status='on_device', device_id=self.inventory['device_id'],
                            device_paths=[book['path'] for book in present])
                return
            if self.restore_for_reading(item):
                return
        staged = Path(item['staged_file']) if item.get('staged_file') else None
        if staged is not None:
            source = Path(item['source_file']) if item.get('source_file') else None
            if (not staged.is_file() or not source or not source.exists()
                    or item.get('source_sha256') != content_hash(source)
                    or item.get('staged_sha256') != content_hash(staged)):
                item.pop('staged_file', None)
                staged = None
        if staged is None or not staged.is_file():
            item['status'] = 'waiting_for_source'
            if item.get('source_file'):
                source = Path(item['source_file']).resolve(strict=True)
            else:
                sources = self.local_sources(item['title'])
                item['source_candidates'] = [str(path) for path in sources]
                if len(sources) != 1:
                    return
                source = sources[0]
            item['source_file'] = str(source)
            suffix = source.suffix.casefold()
            comic = source.is_dir() or suffix in COMICS or (suffix == '.epub' and (item.get('comic') or item.get('manga')))
            if item.get('upscale'):
                if not comic and suffix not in ('.epub', '.pdf'):
                    raise ValueError('超分可用在漫画压缩包、图片目录、漫画 EPUB 或 PDF。')
                comic = True
            suffix = '.pdf' if comic else suffix if suffix in NATIVE else '.azw3'
            staged = self.directory / 'staged' / item['id'] / uuid4().hex[:8] / (ebook_name(item['title']) + suffix)
            before = content_hash(source)
            self.prepare(source, staged, item)
            if content_hash(source) != before:
                raise ValueError('准备过程中源文件发生变化，请核对后重试。')
            item.update(staged_file=str(staged), source_sha256=before, staged_sha256=content_hash(staged))
            item.pop('source_candidates', None)
        item['status'] = 'ready_local' if local else 'ready'
        self.save()
        if local or self.inventory is None:
            return
        sent = self.device('send', str(staged), '--device-id', self.inventory['device_id'])
        if not sent.get('verified'):
            raise ValueError('Kindle 没有确认文件回读校验。')
        item.update(status='sent', sent_at=now(), device_id=sent['device_id'], device_paths=[sent['sent']])
        if not any(book['path'] == sent['sent'] for book in self.inventory['books']):
            self.inventory['books'].append({'path': sent['sent'], 'bytes': sent['bytes'], 'sidecar_bytes': 0,
                                            'area': 'managed', 'can_archive_remove': True})
            self.save_inventory()

    def restore_for_reading(self, item):
        key = title_key(item['title'])
        fingerprint = self.inventory['device_id']
        archives = {}
        for job in reversed(self.state['finished']):
            if job.get('device_id') != fingerprint:
                continue
            for book in job['books']:
                if book['status'] == 'removed' and book['can_archive_remove'] and title_key(book['title']) == key:
                    archives.setdefault(book['path'], book)
        if len(archives) != 1:
            return False
        book = next(iter(archives.values()))
        restored = self.device('restore', book['backup_id'])
        item.update(status='sent', sent_at=now(), device_id=fingerprint, device_paths=[restored['book']],
                    restored_from=book['backup_id'])
        self.inventory['books'].append({field: book[field] for field in
                                        ('path', 'bytes', 'sidecar_bytes', 'area', 'can_archive_remove')})
        self.save_inventory()
        return True

    def finish(self, args):
        key = title_key(args.title)
        existing = next((job for job in reversed(self.state['finished'])
                         if title_key(job['title']) == key and job['series'] == args.series), None)
        if existing is not None and existing['status'] in ('removed', 'superseded'):
            if self.inventory is None or not select_books(self.inventory, args.title, args.series):
                return existing
            existing = None
        job = existing or {'id': 'F-' + uuid4().hex[:8], 'title': args.title.strip(),
                           'series': args.series, 'requested': now(), 'status': 'waiting_for_device', 'books': []}
        if existing is None:
            self.state['finished'].append(job)
        else:
            job['requested'] = now()
            for book in job['books']:
                if book['status'] == 'kept':
                    book['status'] = 'waiting_for_download_removal' if book.get('backup') else 'queued'
        self.save()
        self.process_finish(job)
        return job

    def process_finish(self, job):
        if self.inventory is None:
            return
        fingerprint = self.inventory['device_id']
        if not job['books']:
            selected = select_books(self.inventory, job['title'], job['series'])
            if not selected or (not job['series'] and len(selected) != 1):
                job['status'] = 'needs_match'
                job['candidates'] = [book['path'] for book in
                                     select_books(self.inventory, job['title'], search=True)[:30]]
                self.save()
                return
            job['device_id'] = fingerprint
            job['books'] = [
                {**book, 'status': 'queued',
                 'backup_id': f'{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid4().hex[:8]}'}
                for book in selected
            ]
            job.pop('candidates', None)
            job['status'] = 'queued'
            self.save()
        if job['device_id'] != fingerprint:
            job['error'] = '待办记录属于另一台 Kindle。'
            self.save()
            return
        job.pop('error', None)
        for book in job['books']:
            if book['status'] in ('removed', 'kept'):
                continue
            book.pop('error', None)
            matching_wants = [item for item in self.state['want'] if title_key(item['title']) == title_key(book['title'])]
            if any(item.get('requested', item['added']) > job['requested'] for item in matching_wants):
                book['status'] = 'kept'
                self.save()
                continue
            for item in matching_wants:
                if item['status'] not in FINISHED_WANTS:
                    item.update(status='finished', finished_at=job['requested'])
            try:
                self.finish_book(book, fingerprint)
            except (OSError, ValueError) as error:
                book['error'] = str(error)
            self.save()
        statuses = {book['status'] for book in job['books']}
        if statuses == {'removed'}:
            job['status'] = 'removed'
        elif 'queued' in statuses:
            job['status'] = 'queued'
        elif statuses <= {'removed', 'kept'}:
            job['status'] = 'superseded'
        else:
            job['status'] = 'waiting_for_download_removal'
        self.save()

    def finish_book(self, book, fingerprint):
        path = book['path']
        backup = self.root / 'recovery' / book['backup_id']
        if book['status'] == 'waiting_for_download_removal':
            if not (backup / 'backup.json').is_file():
                raise ValueError('找不到读完归档的文件。')
            if any(candidate['path'] == path or
                   (book['amazon_id'] and candidate['amazon_id'] == book['amazon_id'])
                   for candidate in described_books(self.inventory)):
                return
        else:
            operation = ('remove', path, '--apply') if book['can_archive_remove'] else ('archive', path)
            result = self.device(*operation, '--device-id', fingerprint, '--backup-id', book['backup_id'])
            book.update(backup=result['backup'], archived_at=now())
            if not result['removed']:
                book['status'] = 'waiting_for_download_removal'
                return
        book.update(status='removed', removed_at=now())
        active = self.state.get('active_device_paths', {})
        if fingerprint in active:
            active[fingerprint] = [p for p in active[fingerprint] if p != path]
            if not active[fingerprint]:
                del active[fingerprint]
        self.inventory['books'] = [row for row in self.inventory['books'] if row['path'] != path]
        self.save_inventory()
        for item in self.state['want']:
            if item.get('device_id') == fingerprint and path in item.get('device_paths', []):
                item['device_paths'] = [other for other in item['device_paths'] if other != path]
                if not item['device_paths']:
                    item['status'] = 'finished'
                    item['finished_at'] = now()

    def sync(self):
        for job in self.state['finished']:
            if job['status'] not in ('removed', 'needs_match', 'superseded'):
                self.process_finish(job)
        for item in self.state['want']:
            if item['status'] not in FINISHED_WANTS and item.get('delivery') != 'local_only':
                self.process_want(item)
        self.save()
        return self.state


def run_reading(args, root, device, library, prepare):
    directory = args.state_dir.resolve() if args.state_dir else root / 'reading'
    directory.mkdir(parents=True, exist_ok=True)
    if args.reading_action in ('want', 'finish', 'find') and not title_key(args.title):
        raise ValueError('请输入书名。')
    if args.reading_action == 'want' and args.number is not None:
        if not 0 <= args.number < float('inf') or not args.series:
            raise ValueError('卷号需要填写系列名和非负数字。')
        if title_key(args.title) == title_key(args.series):
            args.title = f'{args.title.strip()} - 卷{args.number:g}'
    with (directory / '.lock').open('a+b') as lock:
        lock.seek(0)
        deadline = monotonic() + 30
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if error.errno not in (EACCES, EAGAIN, EDEADLK):
                    raise
                if monotonic() >= deadline:
                    raise ValueError('阅读队列被其他命令占用，请稍后再试。') from error
                sleep(0.05)
        queue = ReadingQueue(root, directory, device, library, prepare)
        held = (args.reading_action == 'want' and not args.allow_send
                and any(title_key(r['title']) == title_key(args.title) and r.get('delivery') == 'local_only'
                        for r in queue.state['want']))
        if args.reading_action != 'status' and not getattr(args, 'local_only', False) and not held:
            queue.connect()
        action = args.reading_action
        if action == 'status':
            result = queue.state
        elif action == 'sync':
            result = queue.sync()
        elif action == 'find':
            result = queue.find(args)
        elif action == 'want':
            result = queue.want(args)
        else:
            result = queue.finish(args)
        print(json.dumps({'state_file': str(queue.state_path), 'device_error': queue.connection_error,
                          'result': result}, ensure_ascii=False, indent=2))
    return 0
