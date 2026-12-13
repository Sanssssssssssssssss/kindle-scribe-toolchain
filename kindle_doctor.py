"""Read-only installation checks; no device, account, or library writes."""

import json
from pathlib import Path
import shutil

from kindle_paths import CODE_ROOT, CONFIG, ROOT, TOOLS, VERSION, settings


def report(strict=False):
    from kindle import calibre
    try:
        calibre_debug = calibre('calibre-debug')
    except ValueError:
        calibre_debug = None
    kindlegen = Path(settings().get('kindlegen') or TOOLS / 'kindlegen/bin/kindlegen.exe')
    checks = {
        'source_adapter': (CODE_ROOT / 'vendor/copymanga/copymanga_downloader.py').is_file(),
        'calibre': bool(calibre_debug),
        'kcc_source': (TOOLS / 'kcc-13.0.4/kindlecomicconverter/dualmetafix.py').is_file(),
        'kcc_runtime': (TOOLS / 'kcc-c2e.exe').is_file() or (
            (TOOLS / 'kcc-env/Scripts/python.exe').is_file() and (TOOLS / 'kcc-13.0.4/kcc-c2e.py').is_file()),
        'archive_tool': (TOOLS / '7zip/7z.exe').is_file() or bool(shutil.which('7z')),
        'kindlegen': kindlegen.is_file(),
        'kindleunpack': (TOOLS / 'kindleunpack/lib/kindleunpack.py').is_file(),
        'waifu2x': any((TOOLS / 'waifu2x').glob('**/waifu2x-ncnn-vulkan.exe')),
        'legacy_loader': (TOOLS / 'manga-loader-skill/scripts/manga_loader.py').is_file(),
        'legacy_epub_upscale': (TOOLS / 'manga-epub-automation/Invoke-EpubUpscalePipeline.ps1').is_file(),
    }
    print(json.dumps({'version': VERSION, 'code_root': str(CODE_ROOT), 'data_root': str(ROOT),
                      'tools_root': str(TOOLS), 'configuration': str(CONFIG), 'checks': checks,
                      'account_profile_included_in_release': False, 'device_accessed': False},
                     ensure_ascii=False, indent=2))
    return int(strict and not all(checks[name] for name in
               ('source_adapter', 'calibre', 'kcc_source', 'kcc_runtime', 'archive_tool',
                'kindlegen', 'kindleunpack', 'waifu2x')))
