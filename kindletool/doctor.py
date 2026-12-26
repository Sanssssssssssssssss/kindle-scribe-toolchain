"""Read-only installation checks; no device, account, or library writes."""

from importlib.util import find_spec
import json
from pathlib import Path
import shutil

from kindletool.paths import CODE_ROOT, CONFIG, ROOT, TOOLS, VERSION, settings


def report(strict=False, require=None):
    from kindle import calibre
    from kindletool.library.storage import inspect
    from kindletool.comics.upscale import ENGINES, engine_command
    try:
        calibre_debug = calibre('calibre-debug')
    except ValueError:
        calibre_debug = None
    kindlegen = Path(settings().get('kindlegen') or TOOLS / 'kindlegen/bin/kindlegen.exe')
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
    for name in ENGINES:
        try:
            engine_command(name)
        except ValueError:
            checks[name] = False
        else:
            checks[name] = True
    capabilities = {
        'storage': ['library_available'],
        'desktop': ['pillow', 'pdf_reader'],
        'source': ['pillow', 'http_pool', 'source_adapter'],
        'native': ['pillow', 'calibre', 'kcc_source', 'kcc_runtime', 'kindlegen', 'kindleunpack'],
        **{name: ['pillow', name] for name in ENGINES},
    }
    required = set(capabilities.get(require, []))
    if strict:
        required.update(capabilities['storage'] + capabilities['source'] + capabilities['native'] + ['archive_tool', 'waifu2x'])
    missing = sorted(k for k in required if not checks[k])
    print(json.dumps({'version': VERSION, 'code_root': str(CODE_ROOT), 'data_root': str(ROOT),
                      'tools_root': str(TOOLS), 'configuration': str(CONFIG), 'checks': checks, 'storage': storage,
                      'capabilities': {k: all(checks[c] for c in v) for k, v in capabilities.items()},
                      'missing': missing,
                      'account_profile_included_in_release': False, 'device_accessed': False},
                     ensure_ascii=False, indent=2))
    return int(bool(missing))
