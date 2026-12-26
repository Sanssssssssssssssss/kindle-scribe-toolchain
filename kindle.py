"""Windows entry point for the Calibre, Wi-Fi, USB and manga workflows."""

import argparse
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


from kindletool.library import storage

try:
    from kindletool.paths import CODE_ROOT, ROOT, TOOLS, VERSION, CONFIG, _settings
    if CONFIG.exists() and not CONFIG.is_file():
        raise ValueError('Invalid configuration path')
    storage.validate_config(_settings)
except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
    if __name__ != '__main__':
        raise
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(storage.emit(storage.problem('invalid_config'), sys.argv[1:])) from None

LIBRARY = ROOT / 'library'
READY = ROOT / 'ready'
PRIVATE_NETWORKS = tuple(IPv4Network(network) for network in (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16',
))


def calibre(tool):
    path = shutil.which(tool)
    if path:
        return path
    installed = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Calibre2' / f'{tool}.exe'
    if not installed.is_file():
        raise ValueError(f'找不到 {tool}。请安装 Calibre。')
    return str(installed)


def device_command(*args):
    return [calibre('calibre-debug'), '-e', str(CODE_ROOT / 'kindletool/device/mtp.py'), '--', *args]


def reading_device(*args):
    result = subprocess.run(device_command(*args), capture_output=True, encoding='utf-8',
                            errors='replace', env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    if result.returncode:
        lines = result.stderr.strip().splitlines()
        raise ValueError(lines[-1] if lines else 'Kindle 命令失败。')
    return json.loads(result.stdout)


def reading_library():
    if not (LIBRARY / 'metadata.db').is_file():
        return []
    result = subprocess.run([calibre('calibredb'), 'list', '--fields', 'title,formats', '--for-machine',
                             f'--with-library={LIBRARY}'], capture_output=True, encoding='utf-8', check=True,
                            env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    return json.loads(result.stdout)


def wifi(args):
    host = IPv4Address(args.host)
    if not host.is_loopback and not any(host in network for network in PRIVATE_NETWORKS):
        raise ValueError('请指定电脑的 Wi-Fi 局域网 IPv4 地址。')
    library = args.library.resolve() if args.library else LIBRARY
    if not (library / 'metadata.db').is_file():
        raise ValueError('这个目录还没有 Calibre 书库。先通过 library add 导入书籍。')
    print(f'Kindle 浏览器打开 http://{host}:{args.port}/mobile', flush=True)
    if not host.is_loopback:
        print('同一局域网内可访问此书库。用 Ctrl+C 结束共享。', flush=True)
    return subprocess.call([
        calibre('calibre-server'), str(library), '--listen-on', str(host), '--port', str(args.port),
        '--disable-fallback-to-detected-interface', '--disable-use-bonjour', '--disable-local-write',
    ])


def convert_file(args, destination=None, metadata=None, quiet=False):
    source = args.source.resolve(strict=True)
    env = os.environ.copy()
    metadata = metadata or {}
    if args.command == 'ebook':
        if not source.is_file() or source.suffix.lower() == f'.{args.format}':
            raise ValueError('请提供需要转换的文件。已有目标格式的文件可以直接使用。')
        command = [calibre('ebook-convert'), str(source)]
    else:
        tools = TOOLS
        binary = tools / 'kcc-c2e.exe'
        script = tools / 'kcc-13.0.4' / 'kcc-c2e.py'
        python = tools / 'kcc-env' / 'Scripts' / 'python.exe'
        if binary.is_file():
            command = [str(binary)]
        elif python.is_file() and script.is_file():
            command = [str(python), str(script)]
        else:
            raise ValueError('请将 KCC 发布页的 AMD64 CLI 放到 .tools/kcc-c2e.exe。')
        kcc = command.copy()
        if (tools / '7zip' / '7z.exe').is_file():
            env['PATH'] = str(tools / '7zip') + os.pathsep + env.get('PATH', '')
        command.extend(('--profile', args.profile, '--format', 'PDF', '--cropping', '1'))
        if args.manga:
            command.append('--manga-style')
        if args.profile == 'KSCS':
            command.append('--forcecolor')
        for field in ('title', 'author'):
            if metadata.get(field):
                command.extend((f'--{field}', metadata[field]))
        if getattr(args, 'upscale', False) and not metadata.get('title'):
            command.extend(('--title', source.stem if source.is_file() else source.name))

    suffix = args.format if args.command == 'ebook' else 'pdf'
    filename = f'{source.stem if source.is_file() else source.name}.{suffix}'
    destination = destination or READY / filename
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise ValueError(f'目标文件已存在 {destination}')
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        output = Path(staging) / destination.name
        if args.command == 'ebook':
            command.append(str(output))
            command.extend(book_metadata_args(metadata, index_flag='--series-index'))
        else:
            if getattr(args, 'upscale', False):
                from kindletool.comics.upscale import upscale_pages

                source = upscale_pages(ROOT, source, Path(staging), kcc, env, args.profile)
            command.extend(('--output', staging, '--filename', destination.stem, str(source)))
        subprocess.run(command, check=True, env=env, stdout=sys.stderr if quiet else None)
        if args.command == 'comic':
            pdfs = list(Path(staging).glob('*.pdf'))
            if len(pdfs) != 1:
                raise ValueError('需要每份漫画源生成一个 PDF。')
            output = pdfs[0]
        if not output.is_file() or not output.stat().st_size:
            raise ValueError('转换器没有生成预期的输出文件。')
        output.rename(destination)
    return destination


def book_metadata_args(metadata, index_flag='--index'):
    flags = {'title': '--title', 'author': '--authors', 'series': '--series', 'number': index_flag}
    return [value for field, flag in flags.items() if metadata.get(field) is not None
            for value in (flag, str(metadata[field]))]


def prepare_reading_file(source, destination, item):
    metadata = {name: item[name] for name in ('title', 'author', 'series', 'number') if name in item}
    if source.is_file() and source.suffix.casefold() == destination.suffix.casefold() and not item.get('upscale'):
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
            candidate = Path(staging) / destination.name
            shutil.copyfile(source, candidate)
            if candidate.suffix.casefold() in {'.azw3', '.mobi', '.pdf'}:
                subprocess.run([calibre('ebook-meta'), str(candidate), *book_metadata_args(metadata)],
                               check=True, stdout=sys.stderr)
            if not candidate.stat().st_size:
                raise ValueError('源文件为空。')
            candidate.rename(destination)
        return
    comic = destination.suffix == '.pdf'
    args = argparse.Namespace(source=source, command='comic' if comic else 'ebook', format='azw3',
                              profile=item.get('profile', 'KS'), manga=item.get('manga', False),
                              upscale=item.get('upscale', False))
    convert_file(args, destination, metadata, quiet=True)


def main():
    if sys.argv[1:3] == ['library', 'storage']:
        return storage.main(sys.argv[3:])
    if (sys.argv[1:2] not in ([], ['--help'], ['-h'], ['--version'], ['doctor'])
            and sys.argv[1:3] != ['task', 'explain']):
        unavailable = storage.check()
        if unavailable:
            return storage.emit(unavailable, sys.argv[1:])
    if sys.argv[1:3] == ['library', 'audit']:
        from kindletool.library.audit import main as audit
        return audit(sys.argv[3:])
    if sys.argv[1:3] == ['library', 'protect']:
        from kindletool.library.protect import main as protect
        return protect(sys.argv[3:])
    if sys.argv[1:2] == ['library'] and sys.argv[2:3] in (['pack'], ['index']):
        from kindletool.library.organize import main as organize
        return organize(sys.argv[2:])
    if sys.argv[1:3] == ['library', 'overview']:
        from kindletool.library.overview import main as run_overview
        return run_overview(sys.argv[3:])

    if sys.argv[1:2] == ['updates']:
        from kindletool.library.updates import main as run_updates
        return run_updates(sys.argv[2:])

    if sys.argv[1:2] == ['task']:
        from kindletool.tasks.cli import main as run_task
        return run_task(sys.argv[2:])

    from kindletool.comics.commands import add_manga_commands, run_manga
    from kindletool.library.reading import add_commands, run_reading
    from kindletool.library.tags import add_tag_commands, run_tags

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', action='version', version=VERSION)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('task', help='本机制作、换书、进度和续做，详见 task --help')
    sub.add_parser('updates', help='手动查询漫画更新，详见 updates --help')
    doctor = sub.add_parser('doctor', help='检查工具依赖及代码、数据目录')
    doctor.add_argument('--strict', action='store_true')
    doctor.add_argument('--require', choices=('storage', 'desktop', 'source', 'native', 'calibre', 'waifu2x', 'realcugan', 'realesrgan'))
    library = sub.add_parser('library', help='overview 书架、storage 外置盘、audit 盘点、protect 校验、pack 制书、index 整理书目',
                             description='library audit 盘点成品，protect 检查基线，pack 制作 EPUB，index 生成独立 Calibre 书目。其他参数转给项目书库的 calibredb。')
    library.add_argument('arguments', nargs=argparse.REMAINDER)
    device = sub.add_parser('device', help='通过 USB 读取容量、传书、备份和移除')
    device.add_argument('arguments', nargs=argparse.REMAINDER)
    kc = sub.add_parser('kc', help='通过 USB 或已授权的 SSH 读取和修改原生收藏夹')
    kc.add_argument('arguments', nargs=argparse.REMAINDER)
    catalog = sub.add_parser('catalog', help='按系列书名和卷话号生成目录')
    catalog.add_argument('--snapshot', type=Path, help='读取现有设备盘点 JSON')
    server = sub.add_parser('wifi', help='启动 Calibre 的浏览器下载页')
    server.add_argument('--host', default='127.0.0.1')
    server.add_argument('--port', type=int, default=8765)
    server.add_argument('--library', type=Path)
    ebook = sub.add_parser('ebook', help='将普通电子书转成 Kindle 格式或 EPUB')
    ebook.add_argument('source', type=Path)
    ebook.add_argument('--format', choices=('azw3', 'epub', 'mobi'), default='azw3')
    comic = sub.add_parser('comic', help='用 KCC 将漫画转为 Scribe PDF')
    comic.add_argument('source', type=Path)
    comic.add_argument('--profile', required=True, choices=('KS', 'KS3', 'KSCS'))
    comic.add_argument('--manga', action='store_true', help='从右向左阅读')
    comic.add_argument('--upscale', action='store_true', help='对较小的漫画页做 2× 超分')
    add_manga_commands(sub)
    add_commands(sub)
    add_tag_commands(sub)
    args = parser.parse_args()

    try:
        if args.command == 'doctor':
            from kindletool.doctor import report
            return report(args.strict, args.require)
        if args.command == 'library':
            if not args.arguments:
                library.error('请提供 calibredb 子命令，如 list、add 或 set_metadata。')
            LIBRARY.mkdir(exist_ok=True)
            return subprocess.call([
                calibre('calibredb'), *args.arguments, f'--with-library={LIBRARY}',
            ])
        if args.command == 'device':
            return subprocess.call(device_command(*args.arguments),
                                   env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        if args.command == 'kc':
            return subprocess.call([calibre('calibre-debug'), '-e', str(CODE_ROOT / 'kindletool/device/kc.py'), '--',
                                    *(args.arguments or ('--help',))],
                                   env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        if args.command == 'catalog':
            from kindletool.library.catalog import write_catalog

            snapshot = (args.snapshot.read_text(encoding='utf-8-sig') if args.snapshot else
                        subprocess.check_output(device_command('inventory', '--limit', '0'),
                                                encoding='utf-8', env={**os.environ, 'PYTHONIOENCODING': 'utf-8'}))
            print(write_catalog(snapshot, ROOT / 'catalog'))
            return 0
        if args.command == 'wifi':
            return wifi(args)
        if args.command == 'manga':
            return run_manga(args, ROOT)
        if args.command == 'reading':
            return run_reading(args, ROOT, reading_device, reading_library, prepare_reading_file)
        if args.command == 'tags':
            return run_tags(args, ROOT / 'catalog' / 'collections.json')
        print(convert_file(args))
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding='utf-8')
    if not sys.stderr.isatty():
        sys.stderr.reconfigure(encoding='utf-8')
    raise SystemExit(main())
