"""Identify an external library before any command can create files there."""
import argparse
import json
from pathlib import Path
import shutil
from uuid import UUID, uuid4

from kindletool import paths

MARKER = '.kindle-library-id'
MESSAGES = {
    'LIBRARY_OFFLINE': '书库所在磁盘或文件夹不可用。接回外置盘，盘符变化时用 library storage --attach 指定新位置。',
    'LIBRARY_MISMATCH': '书库标识不匹配。请核对磁盘和目录，保留现有配置。',
    'LIBRARY_CONFIG': '当前会话指定了临时书库，请在常规配置下切换外置盘。',
}


def identity(root):
    marker = root / MARKER
    if marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 128:
        return None
    try:
        return str(UUID(marker.read_text(encoding='ascii').strip()))
    except ValueError:
        return None


def problem(code, detail=None):
    return dict(schema_version=1, state='blocked', exit_code=5,
                error={'code': code, 'detail': detail or MESSAGES[code], 'retryable': False},
                next_action={'owner': 'user', 'action': 'check_library',
                             'message': '用 library storage 检查数据目录和书库标识。'})


def check():
    """Existing unmarked installations continue to work without an implicit migration."""
    if paths.LIBRARY_ID is not None:
        try:
            if not paths.ROOT.is_dir():
                return problem('LIBRARY_OFFLINE')
            if not paths.LIBRARY_ID or identity(paths.ROOT) != paths.LIBRARY_ID:
                return problem('LIBRARY_MISMATCH')
        except OSError:
            return problem('LIBRARY_OFFLINE')
    return None


def inspect():
    result = check() or dict(schema_version=1, state='completed', exit_code=0)
    result.update(data_root=str(paths.ROOT), tools_root=str(paths.TOOLS),
                  protected=paths.LIBRARY_ID is not None, previous_roots=len(paths.LIBRARY_ROOTS))
    if not result['exit_code']:
        try:
            if not paths.ROOT.is_dir():
                return {**result, **problem('LIBRARY_OFFLINE')}
            usage = shutil.disk_usage(paths.ROOT)
            result.update(free_bytes=usage.free, capacity_bytes=usage.total)
        except OSError:
            result.update(problem('LIBRARY_OFFLINE'))
    return result


def attach(folder, initialize=False, aliases=()):
    """Select an already copied library. Never copy, remove or rewrite books here."""
    if paths._override:
        return problem('LIBRARY_CONFIG')
    if any(not p.is_absolute() or '..' in p.parts for p in aliases):
        return problem('LIBRARY_CONFIG', '请用完整的绝对路径指定原书库根目录。')
    root = folder.expanduser().resolve()
    config = paths.settings()
    expected = config.get('library_id')
    if not root.is_dir():
        return problem('LIBRARY_OFFLINE')
    tag = identity(root)
    if not tag and initialize and expected is None:
        marker = root / MARKER
        if marker.exists() or marker.is_symlink():
            return problem('LIBRARY_MISMATCH')
        tag = str(uuid4())
        with marker.open('x', encoding='ascii') as stream:
            stream.write(tag)
    if not tag or (expected is not None and tag != expected):
        return problem('LIBRARY_MISMATCH')
    old = Path(config.get('data_root', paths.ROOT))
    previous = [Path(p) for p in config.get('library_roots', [])]
    for item in (old, *aliases):
        if item != root and item not in previous:
            previous.append(item)
    config.update(data_root=str(root), library_id=tag,
                  library_roots=[str(p) for p in previous if p != root])
    config.setdefault('tools_root', str(paths.TOOLS))
    paths.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    stage = paths.CONFIG.with_suffix('.' + uuid4().hex + '.tmp')
    stage.write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')
    if identity(root) != tag:
        stage.unlink()
        return problem('LIBRARY_MISMATCH')
    stage.replace(paths.CONFIG)
    return dict(schema_version=1, state='completed', exit_code=0, data_root=str(root),
                protected=True, previous_roots=len(config['library_roots']), books_modified=False)


def main(argv):
    parser = argparse.ArgumentParser(prog='kindle.py library storage', allow_abbrev=False,
                                     description='查看当前书库和所在卷的可用空间，或连接已迁移的书库。')
    parser.add_argument('--attach', type=Path, help='选择已经存在的书库目录，只切换本机配置')
    parser.add_argument('--init', action='store_true', help='首次绑定时在指定目录创建标识文件')
    parser.add_argument('--previous-root', type=Path, action='append', default=[],
                        help='换电脑时补登记旧书库绝对路径，可重复指定，无需连接旧盘')
    args = parser.parse_args(argv)
    try:
        if (args.init or args.previous_root) and not args.attach:
            data = problem('LIBRARY_CONFIG', '登记旧路径或创建书库标识需要同时指定 --attach 目录。')
        else:
            data = attach(args.attach, args.init, args.previous_root) if args.attach else inspect()
    except OSError as exc:
        data = problem('LIBRARY_OFFLINE', f'无法访问书库或保存配置。{exc}')
    print(json.dumps(data, ensure_ascii=False))
    return data['exit_code']
