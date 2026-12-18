"""Use Calibre's Windows MTP driver from calibre-debug."""

import argparse
from contextlib import redirect_stdout
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
import msvcrt
import os
from pathlib import Path, PurePosixPath
import re
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from uuid import uuid4

from calibre.devices.errors import DeviceError
from calibre.devices.mtp.driver import MTP_DEVICE
from calibre.devices.mtp.windows.driver import MTP_DEVICE as WindowsMTP


CODE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE_ROOT))
from kindletool.paths import ROOT
BACKUPS = ROOT / 'recovery'
MANAGED = 'KindleTool'
PERSONAL = {'.azw3', '.mobi', '.pdf', '.prc', '.txt'}
NATIVE = PERSONAL | {'.azw', '.azw1', '.azw4', '.kfx'}
SCANNED = {'documents', '.notebooks', 'audible'}


class Kindle(MTP_DEVICE):
    def is_folder_ignored(self, storage_or_storage_id, path, ignored_folders=None):
        return bool(path and path[0].casefold() not in SCANNED)


def status(device):
    total = device.total_space()[0]
    free = device.free_space()[0]
    return {'device': device.current_friendly_name, 'device_id': device_id(device), 'total_bytes': total,
            'free_bytes': free, 'used_bytes': total - free}


def device_id(device):
    identity = device.current_serial_num or device.currently_connected_pnp_id
    return sha256(identity.encode()).hexdigest()


def all_files(folder):
    yield from folder.files
    for child in folder.folders:
        yield from all_files(child)


def document_area(parts):
    if len(parts) < 2 or parts[0].casefold() != 'documents':
        return None
    if any(part.startswith('.') or part.casefold().endswith('.sdr') for part in parts[1:-1]):
        return None
    if parts[-1].casefold() in {'my clippings.txt', '我的剪贴.txt'}:
        return None
    if PurePosixPath(parts[-1]).suffix.casefold() not in NATIVE:
        return None
    if len(parts) > 2:
        top = parts[1].casefold()
        if top == 'downloads':
            return 'downloads'
        if top == 'dictionaries':
            return 'dictionaries'
        if top == MANAGED.casefold():
            return 'managed'
    return 'documents'


def personal_book(file):
    parts = file.full_path[1:]
    area = document_area(parts)
    return (not file.is_folder and file.can_delete and not file.is_system
            and (area == 'managed' or (area == 'documents'
                 and PurePosixPath(parts[-1]).suffix.casefold() in PERSONAL)))


def sidecar(file):
    return file.parent.folder_named(f'{PurePosixPath(file.name).stem}.sdr')


def tree_size(folder):
    return sum(file.size for file in all_files(folder)) if folder else 0


def inventory(device, root, match, limit):
    result = status(device)
    result['folder_bytes'] = {
        folder.name: tree_size(folder) for folder in root.folders if folder.name.casefold() in SCANNED
    }
    docs = root.folder_named('documents')
    result['documents_groups_bytes'] = {
        folder.name: tree_size(folder) for folder in docs.folders
        if not folder.name.startswith('.') and not folder.name.casefold().endswith('.sdr')
    }
    books = []
    for file in all_files(docs):
        parts = file.full_path[1:]
        area = document_area(parts)
        if area:
            books.append({'path': '/'.join(parts), 'bytes': file.size,
                          'sidecar_bytes': tree_size(sidecar(file)), 'area': area,
                          'can_archive_remove': personal_book(file)})
    result['book_count'] = len(books)
    books = [book for book in books if match.casefold() in book['path'].casefold()]
    books.sort(key=lambda book: (-(book['bytes'] + book['sidecar_bytes']), book['path']))
    result['matched'] = len(books)
    result['books'] = books[:limit] if limit else books
    return result


def checked_parts(path):
    parts = tuple(path.split('/'))
    if any(part in ('', '.', '..') or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
           or part.endswith((' ', '.')) for part in parts):
        raise ValueError('路径含有 Windows 无法保存的文件名。')
    if parts[0].casefold() != 'documents':
        raise ValueError('请从 inventory 复制 documents 下的完整文件路径。')
    return parts


def send_file(device, parent, name, source, expected=None):
    with source.open('rb') as stream:
        size = os.fstat(stream.fileno()).st_size
        digest = file_digest(stream, 'sha256').hexdigest()
        if (not size and expected is None) or (expected is not None and digest != expected):
            raise ValueError(f'源文件为空或备份校验失败 {source}')
        present = parent.file_named(name)
        if present is not None:
            if present.size == size and device_hash(device, present) == digest:
                return size
            raise ValueError(f'设备上的同名文件内容不同 {name}')
        if size > device.free_space()[0]:
            raise ValueError('Kindle 剩余空间不足。')
        stream.seek(0)
        uploaded = device.put_file(parent, name, stream, size, replace=False)
    if uploaded.size != size or device_hash(device, uploaded) != digest:
        raise ValueError(f'传输后校验失败，请检查设备上的 {name}。')
    return size


def send_books(device, docs, files, series, fingerprint):
    sources = [file.resolve(strict=True) for file in files]
    names = {source.name.casefold() for source in sources}
    if len(names) != len(sources):
        raise ValueError('同一批传书不能含有同名文件。')
    target = f'{docs.name}/{MANAGED}'
    if series is not None:
        if '/' in series:
            raise ValueError('系列名只能是单个文件夹名。')
        target = f'{target}/{series}'
    for source in sources:
        if not source.is_file() or source.suffix.casefold() not in NATIVE or not source.stat().st_size:
            raise ValueError(f'请选择非空的 Kindle 原生书籍文件 {source}')
        checked_parts(f'{target}/{source.name}')

    folder = device.create_folder(docs, MANAGED)
    if series is not None:
        folder = device.create_folder(folder, series)
    missing_bytes = sum(source.stat().st_size for source in sources if folder.file_named(source.name) is None)
    if missing_bytes > device.free_space()[0]:
        raise ValueError('Kindle 剩余空间不足以传入这批书。')

    sent = []
    for source in sources:
        size = send_file(device, folder, source.name, source)
        sent.append({'sent': f'{target}/{source.name}', 'bytes': size, 'verified': True,
                     'device_id': fingerprint})
    return sent[0] if len(sent) == 1 else {'sent_files': sent, 'device_id': fingerprint}


def device_hash(device, file):
    with TemporaryFile() as stream:
        device.get_mtp_file(file, stream)
        return file_digest(stream, 'sha256').hexdigest()


def backup_dir(backup_id):
    if not re.fullmatch(r'\d{8}T\d{6}-[a-f0-9]{8}', backup_id):
        raise ValueError('请使用备份文件夹名称。')
    return BACKUPS / backup_id


def load_backup(backup, fingerprint, original=None):
    manifest = json.loads((backup / 'backup.json').read_text(encoding='utf-8'))
    if manifest['device'] != fingerprint:
        raise ValueError('当前 Kindle 与备份记录中的设备不一致。')
    entries = manifest['files']
    if not entries or (original is not None and entries[0]['path'] != original):
        raise ValueError('备份与指定书籍不一致。')
    return entries


def verify_backup(backup, entries):
    for index, entry in enumerate(entries):
        with backup_file(backup, index, entry).open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != entry['sha256']:
                raise ValueError(f'备份校验失败 {entry["path"]}')


def backup_file(backup, index, entry):
    suffix = PurePosixPath(entry['path']).suffix.casefold()
    expected = f'book{suffix}' if index == 0 and suffix in NATIVE else f'{index}.dat'
    filename = entry.get('file', f'{index}.dat')
    if filename not in (expected, f'{index}.dat'):
        raise ValueError('备份清单中的文件名无效。')
    return backup / filename


def archive_book(device, file, original, backup_id, mode):
    fingerprint = device_id(device)
    backup = backup_dir(backup_id)
    if file is None:
        if mode in ('remove', 'archive') and backup.is_dir():
            entries = load_backup(backup, fingerprint, original)
            verify_backup(backup, entries)
            return {'path': original, 'backup': str(backup), 'removed': True}
        raise ValueError('没有找到这一个完整文件路径，请重新读取 Kindle 书目。')
    original = '/'.join(file.full_path[1:])
    parts = checked_parts(original)
    if file.is_folder or document_area(parts) in (None, 'dictionaries'):
        raise ValueError('请选择书籍文件。')
    if mode in ('remove', 'preview') and not personal_book(file):
        raise ValueError('该文件应通过 Kindle 或亚马逊的“移除下载”管理。')
    notes = sidecar(file)
    result = {'path': original, 'bytes': file.size, 'sidecar_bytes': tree_size(notes)}
    if mode == 'preview':
        return {**result, 'removed': False}

    if backup.exists():
        entries = load_backup(backup, fingerprint, original)
        verify_backup(backup, entries)
        files = [file, *all_files(notes)] if notes else [file]
        current = {'/'.join(item.full_path[1:]): item for item in files}
        if set(current) != {entry['path'] for entry in entries} or any(
            device_hash(device, current[entry['path']]) != entry['sha256'] for entry in entries
        ):
            raise ValueError('书籍或附属文件在归档后有变化，请重新归档。')
    else:
        BACKUPS.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix='.pending-', dir=BACKUPS) as directory:
            staged = Path(directory) / backup.name
            staged.mkdir()
            write_backup(device, staged, file, notes, fingerprint)
            staged.rename(backup)
    if mode == 'remove':
        device.delete_file_or_folder(file)
    return {**result, 'removed': mode == 'remove', 'backup': str(backup)}


def write_backup(device, backup, file, notes, fingerprint):
    entries = []
    files = [file, *all_files(notes)] if notes else [file]
    for index, item in enumerate(files):
        path = '/'.join(item.full_path[1:])
        checked_parts(path)
        filename = f'book{PurePosixPath(item.name).suffix.casefold()}' if index == 0 else f'{index}.dat'
        saved = backup / filename
        with saved.open('x+b') as stream:
            device.get_mtp_file(item, stream)
            stream.flush()
            os.fsync(stream.fileno())
            if os.fstat(stream.fileno()).st_size != item.size:
                raise ValueError(f'复制到电脑后的大小与 Kindle 不一致 {path}')
            digest = file_digest(stream, 'sha256').hexdigest()
        entries.append({'path': path, 'sha256': digest, 'file': filename, 'bytes': item.size})

    with (backup / 'backup.json').open('x', encoding='utf-8') as stream:
        json.dump({'device': fingerprint, 'files': entries}, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


def restore(device, root, fingerprint, backup_id):
    backup = backup_dir(backup_id)
    entries = load_backup(backup, fingerprint)
    verify_backup(backup, entries)
    restored = []
    for index, entry in enumerate(entries):
        parts = checked_parts(entry['path'])
        parent = root
        for part in parts[:-1]:
            parent = device.create_folder(parent, part)
        present = parent.file_named(parts[-1])
        if present is not None:
            if index == 0 and device_hash(device, present) != entry['sha256']:
                raise ValueError('原位置已有不同的书籍文件，请先处理同名文件。')
            continue
        send_file(device, parent, parts[-1], backup_file(backup, index, entry), entry['sha256'])
        restored.append(entry['path'])
    return {'restored': restored, 'book': entries[0]['path']}


def run(args):
    device = Kindle(None)
    device.startup()
    try:
        if device.wpd_error:
            raise ValueError(f'Windows WPD 服务不可用 {device.wpd_error}')
        matches = [p for p in device.wpd.enumerate_devices() if 'vid_1949' in p.casefold()]
        if len(matches) != 1:
            raise ValueError(f'Windows 检测到 {len(matches)} 台 USB Kindle，请连接一台并选择文件传输。')
        WindowsMTP.open(device, matches[0], None)
        fingerprint = device_id(device)
        if getattr(args, 'device_id', None) not in (None, fingerprint):
            raise ValueError('连接的是另一台 Kindle。')
        if args.action == 'status':
            return status(device)

        root = device.filesystem_cache.entries[0]
        docs = root.folder_named('documents')
        if docs is None:
            raise ValueError('设备未报告 documents 目录，请检查是否已切换到文件传输。')
        if args.action == 'inventory':
            return inventory(device, root, args.match, args.limit)

        if args.action == 'send':
            return send_books(device, docs, args.files, args.series, fingerprint)
        if args.action == 'restore':
            return restore(device, root, fingerprint, args.backup_id)
        file = root.find_path(checked_parts(args.path))
        backup_id = args.backup_id or f'{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid4().hex[:8]}'
        mode = 'archive' if args.action == 'archive' else 'remove' if args.apply else 'preview'
        result = archive_book(device, file, args.path, backup_id, mode)
        if result['removed']:
            result['free_bytes'] = device.free_space()[0]
        return result
    finally:
        device.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('status')
    scan = actions.add_parser('inventory')
    scan.add_argument('--match', default='')
    scan.add_argument('--limit', type=int, default=20)
    send = actions.add_parser('send')
    send.add_argument('files', nargs='+', type=Path)
    send.add_argument('--series', help='将这批书传到 KindleTool 下的同名系列文件夹')
    send.add_argument('--device-id')
    for action in ('archive', 'remove'):
        operation = actions.add_parser(action)
        operation.add_argument('path')
        operation.add_argument('--backup-id')
        operation.add_argument('--device-id')
        if action == 'remove':
            operation.add_argument('--apply', action='store_true')
    actions.add_parser('restore').add_argument('backup_id')
    args = parser.parse_args()
    if args.action == 'inventory' and args.limit < 0:
        parser.error('--limit 必须为零或正整数。')
    try:
        with (ROOT / '.device.lock').open('a+b') as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            with redirect_stdout(sys.stderr):
                result = run(args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (DeviceError, OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
