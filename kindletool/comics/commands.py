"""Call the existing manga project CLIs from the Kindle workspace."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


from kindletool.paths import CODE_ROOT, TOOLS


COPYMANGA_DEFAULT_API_DOMAIN = 'api.copy202601.com'
COPYMANGA_LEGACY_API_DOMAIN = 'api.2025copy.com'


def copymanga_api_domain(settings):
    from kindletool.paths import settings as tool_settings
    override = os.environ.get('KINDLETOOL_MANGA_API_DOMAIN') or tool_settings().get('manga_api_domain')
    if override:
        return override.strip()
    if settings.is_file():
        options = json.loads(settings.read_text(encoding='utf-8-sig'))
        domain = options.get('downloader', {}).get('api_domain', '').strip()
        if domain and domain.casefold() != COPYMANGA_LEGACY_API_DOMAIN:
            return domain
    return COPYMANGA_DEFAULT_API_DOMAIN


def add_manga_commands(sub):
    manga = sub.add_parser('manga', help='调用现有漫画搜索、打包和 EPUB 超分工具')
    actions = manga.add_subparsers(dest='manga_action', required=True)
    search = actions.add_parser('search', help='按书名查漫画')
    search.add_argument('title')
    search.add_argument('--limit', type=int, default=8)
    loader = actions.add_parser('loader', help='传递参数给原 manga-loader-skill 命令')
    loader.add_argument('arguments', nargs=argparse.REMAINDER)
    source = actions.add_parser('source', help='调用现有轻量后端获取章节和页图')
    source.add_argument('arguments', nargs=argparse.REMAINDER)
    pipeline = actions.add_parser('pipeline', add_help=False, help='从下载的章节或本地漫画建立可恢复的合订任务')
    pipeline.add_argument('-h', '--help', action='store_true', dest='pipeline_help')
    pipeline.add_argument('arguments', nargs=argparse.REMAINDER)
    organize = actions.add_parser('organize', help='从已校验的书库归档整理 Scribe 漫画')
    organize.add_argument('arguments', nargs=argparse.REMAINDER)
    direction = actions.add_parser('reading-direction', help='统一原生漫画的左右翻页方向')
    direction.add_argument('arguments', nargs=argparse.REMAINDER)
    epub = actions.add_parser('epub-upscale', help='调用原 MangaEpubAutomation EPUB 超分命令')
    epub.add_argument('file', type=Path)
    epub.add_argument('--output-dir', type=Path)
    epub.add_argument('--deps-config', type=Path)
    epub.add_argument('--plan', action='store_true', help='只运行旧工具的预检')
    epub.add_argument('--legacy', action='store_true', help='使用原 EPUB 超分仓库及其独立模型配置')
    actions.add_parser('doctor', help='显示各个漫画入口的安装位置')


def run_manga(args, root):
    tools = TOOLS
    loader_root = tools / 'manga-loader-skill'
    loader = loader_root / 'scripts' / 'manga_loader.py'
    native = loader_root / '.runtime' / 'bin' / 'copymanga-headless-rs.exe'
    search = tools / 'manga-search-compat' / 'copymanga_downloader.py'
    if not search.is_file():
        search = CODE_ROOT / 'vendor' / 'copymanga' / 'copymanga_downloader.py'
    epub = tools / 'manga-epub-automation' / 'Invoke-EpubUpscalePipeline.ps1'
    action = args.manga_action
    if action == 'pipeline':
        from kindletool.comics.workflow import main
        arguments = ['--help'] if args.pipeline_help else args.arguments
        if not arguments or os.environ.get('KINDLETOOL_TASK_EVENTS') != '1':
            return main(arguments)
        from kindletool.tasks.errors import classify
        stage = {'build': 'native', 'install': 'usb', 'link-reading': 'usb'}.get(arguments[0], arguments[0])
        try:
            return main(arguments)
        except Exception as exc:
            # Only send the typed failure. Raw converter and account output stays out of task events.
            error = classify(exc, stage).outcome()['error']
            print(json.dumps({'task_failure': error}, ensure_ascii=False), flush=True)
            return 1

    if action == 'organize':
        return subprocess.call([sys.executable, str(CODE_ROOT / 'kindletool/comics/bundles.py'), *args.arguments],
                               env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    if action == 'reading-direction':
        return subprocess.call([sys.executable, str(CODE_ROOT / 'kindletool/comics/direction.py'), *args.arguments],
                               env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})

    if action == 'doctor':
        locations = {'manga_loader': loader, 'native_downloader': native, 'compatibility_search': search,
                     'epub_automation': epub, 'epub_dependencies': epub.with_name('manga_epub_automation.deps.json')}
        print(json.dumps({name: {'path': str(path), 'present': path.is_file()} for name, path in locations.items()},
                         indent=2, ensure_ascii=False))
        return 0

    if action == 'source':
        return run_manga_source(search, loader_root, args.arguments or ['--help'])
    if action == 'search':
        query = args.title.strip()
        if not query or args.limit < 1:
            raise ValueError('请填写书名并提供正数的结果上限。')
        if not native.is_file():
            return run_manga_source(search, loader_root, ['--api-retries', '0', '--api-timeout-sec', '15',
                                    'search', '--limit', str(args.limit), '--json', '--', query])
        arguments = ['search', '--query=' + query, '--limit', str(args.limit)]
    elif action == 'loader':
        arguments = args.arguments or ['--help']
    else:
        return run_epub_upscale(args, root, epub)

    if not loader.is_file():
        raise ValueError('找不到 .tools/manga-loader-skill/scripts/manga_loader.py。')
    python = native.parent.parent / 'python-venv' / 'Scripts' / 'python.exe'
    return subprocess.call([str(python) if python.is_file() else sys.executable, str(loader), *arguments])


def run_manga_source(script, loader_root, arguments):
    if not script.is_file():
        raise ValueError('找不到现有漫画工具的轻量 Python 后端。')
    domain = copymanga_api_domain(loader_root / 'config' / 'settings.json')
    return subprocess.call([sys.executable, str(CODE_ROOT / 'kindletool/comics/source.py'), '--backend-file', str(script),
                            '--api-domain', domain, *arguments], cwd=Path.cwd())


def run_epub_upscale(args, root, script):
    if not args.legacy and args.deps_config is None:
        return run_portable_epub_upscale(args, root)
    if not script.is_file():
        raise ValueError('找不到 .tools/manga-epub-automation/Invoke-EpubUpscalePipeline.ps1。')
    source = args.file.resolve(strict=True)
    if not source.is_file() or source.suffix.lower() != '.epub':
        raise ValueError('请选择一个漫画 EPUB 文件。')
    output = args.output_dir.resolve() if args.output_dir else root / 'ready' / 'manga-epub'
    expected = output / f'{source.stem}-upscaled.epub'
    if not args.plan and expected.exists():
        raise ValueError(f'超分成品已存在 {expected}')
    output.mkdir(parents=True, exist_ok=True)
    powershell = shutil.which('powershell.exe')
    if powershell is None:
        raise ValueError('找不到 Windows PowerShell。')
    command = [powershell, '-NoProfile', '-NonInteractive', '-File', str(script), '-InputEpubPath', str(source),
               '-OutputDirectory', str(output), '-UpscaleFactor', '2', '-AutoConfirm']
    if args.plan:
        command.append('-PlanOnly')
    if args.deps_config:
        command.extend(('-DepsConfigPath', str(args.deps_config.resolve(strict=True))))
    result = subprocess.call(command, cwd=script.parent)
    if result == 0 and not args.plan:
        if not expected.is_file() or not expected.stat().st_size:
            raise ValueError('旧 EPUB 超分工具未生成预期的文件。')
        print(expected)
    return result


def run_portable_epub_upscale(args, root):
    from uuid import uuid4
    from xml.etree import ElementTree as ET
    from zipfile import ZipFile
    from kindletool.comics.workflow import convert_chapter, digest
    source = args.file.resolve(strict=True)
    if source.suffix.lower() != '.epub':
        raise ValueError('请选择 EPUB 漫画。')
    if args.plan:
        print(json.dumps({'input': str(source), 'backend': 'kcc-waifu2x', 'factor': 2,
                          'kcc_required': True, 'waifu2x_required': True, 'source_modified': False},
                         ensure_ascii=False, indent=2))
        return 0
    with ZipFile(source) as archive:
        container = ET.fromstring(archive.read('META-INF/container.xml'))
        package = container.find('.//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile')
        document = ET.fromstring(archive.read(package.get('full-path')))
        authors = [row.text for row in document.findall('.//{http://purl.org/dc/elements/1.1/}creator') if row.text]
        title = document.findtext('.//{http://purl.org/dc/elements/1.1/}title') or source.stem
    output = args.output_dir.resolve() if args.output_dir else root / 'ready' / 'manga-epub'
    output.mkdir(parents=True, exist_ok=True)
    destination = output / (source.stem + '-upscaled.epub')
    if destination.exists():
        raise ValueError('超分成品已存在：' + str(destination))
    job = root / 'reading' / 'jobs' / ('epub-upscale-' + uuid4().hex)
    chapter = {'number': 1, 'label': title, 'files': [{'file': str(source),
               'sha256': digest(source), 'bytes': source.stat().st_size}]}
    package = convert_chapter(job, {'profile':'KS', 'authors':authors or ['Unknown'], 'upscale':True, 'crop':0}, chapter)
    from kindletool.comics.bundles import prepare_source, write_json
    proof = prepare_source(job, {'local_file':str(package), 'sha256':digest(package),
        'encryption':0, 'path':'local/epub-upscale', 'area':'local'})
    shutil.copyfile(package, destination)
    write_json(job / 'upscale-complete.json', {'file':str(destination), 'sha256':digest(destination),
                                             'pages':proof['pages'], 'authors':proof['authors']})
    print(destination)
    return 0
