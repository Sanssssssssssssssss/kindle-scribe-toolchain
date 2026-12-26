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


_settings = settings()
ROOT = Path(os.environ.get('KINDLETOOL_HOME') or os.environ.get('KINDLETOOL_ROOT')
            or _settings.get('data_root') or CODE_ROOT).expanduser().resolve()
TOOLS = location('KINDLETOOL_TOOLS', 'tools_root', ROOT / '.tools')
VERSION = '3.4.0'
SITE = os.environ.get('KINDLETOOL_SITE') or _settings.get('amazon_site', 'uk')

# Rebase only the persisted library, never executables, user input outside the
# library or relative paths on the reader. Match lexically even with the old drive offline.
DATA_FOLDERS = frozenset({'ready', 'reading', 'recovery', 'inbox', 'catalog', 'library', '.preview'})
_override = os.environ.get('KINDLETOOL_HOME') or os.environ.get('KINDLETOOL_ROOT')
_managed = not _override or ROOT == Path(_settings.get('data_root', CODE_ROOT)).resolve()
LIBRARY_ID = _settings.get('library_id') if _managed else None
LIBRARY_ROOTS = tuple(Path(p) for p in _settings.get('library_roots', ())) if _managed else ()


def relocate(value):
    """Project absolute filenames in old records into the selected library without rewriting evidence."""
    if not LIBRARY_ROOTS:
        return value
    if isinstance(value, dict):
        return {key: relocate(item) for key, item in value.items()}
    if isinstance(value, list):
        return [relocate(item) for item in value]
    if not isinstance(value, str) or (value[1:3] not in (':\\', ':/') and not value.startswith('\\\\')):
        return value
    path = Path(value)
    if '..' in path.parts:
        return value
    if path.is_relative_to(ROOT):
        current = path.relative_to(ROOT)
        if not current.parts or current.parts[0].lower() in DATA_FOLDERS:
            return value
    for old in LIBRARY_ROOTS:
        if path.is_relative_to(old):
            relative = path.relative_to(old)
            if not relative.parts or relative.parts[0].lower() in DATA_FOLDERS:
                return str(ROOT / relative)
    return value


def library_path(argument):
    """Also accept paths from commands copied before a library move."""
    path = Path(argument).expanduser()
    absolute = str(path) if path.is_absolute() else os.path.abspath(path)
    return Path(relocate(absolute))
