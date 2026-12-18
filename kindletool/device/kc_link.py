"""Expose the KC staging directory over Kindle MTP or an authorized SSH host."""

from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import re
from shlex import quote
import subprocess

from calibre.devices.mtp.filesystem_cache import FilesystemCache
from kindletool.device.mtp import Kindle


class NativeKindle(Kindle):
    # The CLI only opens Amazon VID 1949. Using the low-level WPD open avoids
    # Calibre's library and thumbnail synchronization.
    is_kindle = True

    def is_folder_ignored(self, storage_or_storage_id, path, ignored_folders=None):
        return bool(path and path[0].casefold() not in ('documents', 'kc-sync'))


class SSHKindle:
    """The small subset of Calibre's MTP file interface used by KC's queue."""

    _main_id = 1
    is_kindle = True

    def __init__(self, host, config=None):
        if not re.fullmatch(r'(?:[\w.-]+@)?[a-zA-Z0-9][a-zA-Z0-9._-]*', host, flags=re.ASCII):
            raise ValueError('请使用 SSH 配置里的主机别名或 user@host。')
        self.args = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                     '-o', 'ConnectTimeout=8']
        if config is not None:
            self.args.extend(('-F', str(config)))
        self.args.extend(('--', host))
        self.object_id = 1
        listing = self.remote(
            "test -d documents && test -d kc-sync && find documents kc-sync -type d -print0 && printf '\\000' && "
            "find documents kc-sync -type f -print0 && "
            "{ test ! -f driveinfo.calibre || printf '%s\\000' driveinfo.calibre; }"
        )
        folders, separator, files = listing.partition(b'\0\0')
        if not separator:
            raise ValueError('SSH 没有返回有效的 KC 文件清单。')
        entries = []
        ids = {(): 1}
        for is_folder, listing in ((True, folders), (False, files)):
            paths = [PurePosixPath(name.decode('utf-8')).parts for name in listing.split(b'\0') if name]
            for parts in sorted(paths, key=len):
                self.object_id += 1
                ids[parts] = self.object_id
                entries.append({'id': self.object_id, 'storage_id': 1, 'parent_id': ids[parts[:-1]],
                                'name': parts[-1], 'is_folder': is_folder, 'size': 0})
        storage = {'id': self._main_id, 'name': 'Kindle via SSH', 'is_folder': True}
        self.filesystem_cache = FilesystemCache([storage], entries)

    def remote(self, command, data=None, timeout=30):
        prefix = 'cd /mnt/us && '
        kwargs = {'input': data} if data is not None else {'stdin': subprocess.DEVNULL}
        result = subprocess.run([*self.args, prefix + command], capture_output=True, timeout=timeout, **kwargs)
        if result.returncode:
            message = result.stderr.decode('utf-8', errors='replace').strip()
            raise OSError(message or f'Kindle SSH 操作失败，退出码 {result.returncode}。请检查已安装的 KC 运行环境。')
        return result.stdout

    def is_folder_ignored(self, storage_id, path, ignored_folders=None):
        return False

    def get_mtp_file_by_name(self, parent, *parts, stream=None, callback=None):
        path = PurePosixPath(*parts)
        if path.is_absolute() or '..' in path.parts:
            raise ValueError('Kindle SSH 路径越界。')
        storage = self.filesystem_cache.storage(self._main_id)
        if storage.find_path(path.parts) is None:
            raise FileNotFoundError(str(path))
        data = self.remote(f'cat {quote(str(path))}')
        if stream is None:
            return BytesIO(data)
        stream.write(data)
        stream.seek(0)
        if callback:
            callback(len(data), len(data))
        return stream

    def create_folder(self, parent, name):
        folder = parent.folder_named(name)
        if folder is None:
            raise ValueError('KC 任务目录尚未初始化。请先刷新已安装的 KC。')
        return folder

    def put_file(self, parent, name, stream, size, replace=False):
        parts = tuple(parent.full_path[1:])
        if parts != ('kc-sync', 'mtp-inbox') or not re.fullmatch(r'[0-9a-f-]{36}\.(json|ready)', name):
            raise ValueError('SSH 只接收 KC 的任务和确认文件。')
        data = stream.read()
        if len(data) != size:
            raise ValueError('KC 任务长度不符。')
        path = quote(str(PurePosixPath(*parts, name)))
        old = parent.file_named(name)
        if replace:
            with self.get_mtp_file_by_name(None, *parts, name) as source:
                existing = source.read()
            if not data.startswith(existing):
                raise ValueError('设备上的任务内容变化，不能覆盖。')
            expected = sha256(existing).hexdigest()
            command = f'test "$(sha256sum {path} | cut -d " " -f 1)" = {expected} && cat > {path}'
        else:
            command = f'(set -C; cat > {path})'
        self.remote(command, data=data)
        if old is not None:
            parent.remove_child(old)
        self.object_id += 1
        return parent.add_child({'id': self.object_id, 'storage_id': 1, 'parent_id': parent.object_id,
                                 'name': name, 'is_folder': False, 'size': size})
