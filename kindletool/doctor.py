"""Read-only installation checks; no device, account, or library writes."""

from importlib.util import find_spec
import json
import os
from pathlib import Path
import shutil
import sys

from kindletool.paths import CODE_ROOT, CONFIG, ROOT, TOOLS, VERSION, settings


DEPENDENCIES = {
    'pillow': ('Pillow', 'desktop'), 'http_pool': ('urllib3', 'desktop'),
    'pdf_reader': ('PyMuPDF', 'desktop'), 'source_adapter': ('来源适配器', None),
    'calibre': ('calibre-debug', None), 'kindlegen': ('KindleGen', None),
    'calibredb': ('calibredb', None), 'ebook-meta': ('ebook-meta', None), 'ebook-convert': ('ebook-convert', None),
    'kcc_source': ('KCC 源码', 'comics'), 'kcc_runtime': ('KCC 运行环境', 'comics'),
    'kindleunpack': ('KindleUnpack', 'comics'), 'archive_tool': ('7-Zip', 'comics'),
    'waifu2x': ('waifu2x', 'upscale'), 'realcugan': ('Real-CUGAN', 'realcugan'),
    'realesrgan': ('Real-ESRGAN', 'realesrgan'),
}


def dependency_failure(missing, require, strict, configured):
    from kindletool.tasks.errors import enrich
    context = dict(missing=missing, capability=require or 'strict', strict=strict)
    names = '、'.join(DEPENDENCIES[key][0] for key in missing)
    message = f'当前环境缺少 {names}。'
    features = sorted({DEPENDENCIES[key][1] for key in missing if DEPENDENCIES[key][1]})
    fixes = []
    wrong_runtime = (configured.is_file() and configured.resolve() != Path(sys.executable).resolve()) or sys.flags.no_site
    if wrong_runtime and set(missing).intersection(('pillow', 'http_pool', 'pdf_reader')):
        context['reason'] = 'runtime_mismatch'
        flags = (' --strict' if strict else '') + (f' --require {require}' if require else '')
        fixes.append(f'先用插件环境复查，运行 python skills/kindle-scribe/scripts/kindle.py doctor{flags}。')
        message = f'当前 Python 环境找不到 {names}。'
        action = 'check_runtime'
    else:
        context['reason'] = 'dependency_missing'
        action = 'install_dependencies'
        if set(missing).intersection(('calibre', 'calibredb', 'ebook-meta', 'ebook-convert')):
            fixes.append('安装 Calibre 并核对缺少的命令是否可用。')
        if 'source_adapter' in missing:
            fixes.append('从完整发布包恢复来源适配器。')
        if 'kindlegen' in missing:
            fixes.append('准备本机已有的 KindleGen 程序。')
            if 'comics' not in features:
                features.append('comics')
        if features:
            extra = ' --kindlegen "<程序路径>"' if 'kindlegen' in missing else ''
            fixes.append(f'在工具目录运行 python scripts/bootstrap.py --features {",".join(features)} --reuse-existing{extra}。')
    return enrich(dict(state='blocked', exit_code=1,
                       error=dict(code='DEPENDENCY_MISSING', detail=message, message=message,
                                  retryable=False, context=context),
                       next_action=dict(owner='agent', action=action, message=''.join(fixes))), stage='doctor')


def report(strict=False, require=None):
    from kindle import calibre
    from kindletool.library.storage import inspect
    from kindletool.comics.upscale import ENGINES, engine_command
    try:
        calibre_debug = calibre('calibre-debug')
    except ValueError:
        calibre_debug = None
    config = settings()
    kindlegen = Path(config.get('kindlegen') or TOOLS / 'kindlegen/bin/kindlegen.exe')
    configured = Path(config.get('runtime_python') or sys.executable)
    storage = inspect()
    checks = {
        'library_available': storage['exit_code'] == 0,
        'pillow': find_spec('PIL') is not None,
        'http_pool': find_spec('urllib3') is not None,
        'pdf_reader': find_spec('pymupdf') is not None,
        'source_adapter': (CODE_ROOT / 'vendor/copymanga/copymanga_downloader.py').is_file(),
        'calibre': bool(calibre_debug),
        'kcc_source': (TOOLS / 'kcc-13.0.4/kindlecomicconverter/dualmetafix.py').is_file(),
        'kcc_runtime': (TOOLS / 'kcc-c2e.exe').is_file() or (
            (TOOLS / 'kcc-env/Scripts/python.exe').is_file() and (TOOLS / 'kcc-13.0.4/kcc-c2e.py').is_file()),
        'archive_tool': (TOOLS / '7zip/7z.exe').is_file() or bool(shutil.which('7z')),
        'kindlegen': kindlegen.is_file(),
        'kindleunpack': (TOOLS / 'kindleunpack/lib/kindleunpack.py').is_file(),
        'legacy_loader': (TOOLS / 'manga-loader-skill/scripts/manga_loader.py').is_file(),
        'legacy_epub_upscale': (TOOLS / 'manga-epub-automation/Invoke-EpubUpscalePipeline.ps1').is_file(),
    }
    for name in ('calibredb', 'ebook-meta', 'ebook-convert'):
        try:
            checks[name] = bool(calibre(name))
        except ValueError:
            checks[name] = False
    for name in ENGINES:
        try:
            engine_command(name)
        except ValueError:
            checks[name] = False
        else:
            checks[name] = True
    capabilities = {
        'storage': ['library_available'],
        'calibre': ['library_available', 'calibre', 'calibredb', 'ebook-meta', 'ebook-convert', 'pillow'],
        'desktop': ['pillow', 'pdf_reader'],
        'source': ['pillow', 'http_pool', 'source_adapter'],
        'native': ['pillow', 'calibre', 'kcc_source', 'kcc_runtime', 'kindlegen', 'kindleunpack'],
        **{name: ['pillow', name] for name in ENGINES},
    }
    required = set(capabilities.get(require, []))
    if strict:
        required.update(capabilities['storage'] + capabilities['source'] + capabilities['native'] + ['archive_tool', 'waifu2x'])
    missing = sorted(k for k in required if not checks[k])
    override = os.environ.get('KINDLETOOL_HOME') or os.environ.get('KINDLETOOL_ROOT')
    root_source = 'environment' if override else 'settings' if config.get('data_root') else 'project'
    data = dict(schema_version=1, version=VERSION, code_root=str(CODE_ROOT), data_root=str(ROOT),
                configuration_loaded=CONFIG.is_file(), data_root_source=root_source,
                tools_root=str(TOOLS), configuration=str(CONFIG), checks=checks, storage=storage,
                runtime_python=sys.executable, configured_python=str(configured),
                capabilities={k: all(checks[c] for c in v) for k, v in capabilities.items()},
                missing=missing, account_profile_included_in_release=False, device_accessed=False,
                state='completed', exit_code=0, reply=f'{require} 检查通过。' if require else '环境检查完成。')
    if 'library_available' in missing:
        data.update({k: storage[k] for k in ('error', 'state', 'next_action', 'reply')}, exit_code=1)
    elif missing:
        data.update(dependency_failure(missing, require, strict, configured))
    elif require in ('storage', 'calibre') and root_source == 'project':
        data['reply'] += '当前使用项目目录。若已有外接书库，先核对 KINDLETOOL_CONFIG 和 data_root。'
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return data['exit_code']
