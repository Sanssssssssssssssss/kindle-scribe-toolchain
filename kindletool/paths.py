"""Resolve portable code, persistent library data, and optional tool locations."""

import json
import os
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parents[1]
CONFIG = Path(os.environ.get('KINDLETOOL_CONFIG',
    str(Path(os.environ.get('LOCALAPPDATA', Path.home() / '.config')) / 'KindleTool' / 'settings.json')))


def settings():
    if not CONFIG.is_file():
        return {}
    value = json.loads(CONFIG.read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('KindleTool settings must be a JSON object.')
    return value


def location(environment, key, fallback):
    value = os.environ.get(environment) or settings().get(key) or fallback
    return Path(value).expanduser().resolve()


ROOT = Path(os.environ.get('KINDLETOOL_HOME') or os.environ.get('KINDLETOOL_ROOT')
            or settings().get('data_root') or CODE_ROOT).expanduser().resolve()
TOOLS = location('KINDLETOOL_TOOLS', 'tools_root', ROOT / '.tools')
VERSION = '2.2.0'
SITE = os.environ.get('KINDLETOOL_SITE') or settings().get('amazon_site', 'uk')
