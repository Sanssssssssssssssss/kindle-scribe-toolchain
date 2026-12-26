"""Identify an external library before any command can create files there."""
import argparse
import json
from pathlib import Path
import shutil
from stat import S_ISDIR, S_ISREG
from uuid import UUID, uuid4

MARKER = '.kindle-library-id'
# Stable codes for callers, a specific reason and recovery step for each failure.
ISSUES = {
    'missing_root': ('LIBRARY_OFFLINE', '找不到书库目录。',
                     '接回书库所在磁盘。盘符变化时，用 library storage --attach 指定新目录。'),
    'not_directory': ('LIBRARY_OFFLINE', '书库路径指向文件。', '请选包含 ready 和 reading 的书库根目录。'),
    'access_denied': ('LIBRARY_OFFLINE', '没有权限访问书库。', '检查书库目录和标识文件的访问权限。'),
    'storage_io': ('LIBRARY_OFFLINE', '无法读写书库所在磁盘。', '检查磁盘连接和可用空间，再运行 library storage。'),
    'marker_missing': ('LIBRARY_MISMATCH', '没有找到原书库的标识文件。',
                       '核对磁盘和目录，确认迁移时已复制 .kindle-library-id。'),
    'uninitialized': ('LIBRARY_MISMATCH', '所选书库尚未标记。',
                      '仅在首次绑定已核对的无标识书库时，给 library storage --attach 加上 --init。'),
    'marker_invalid': ('LIBRARY_MISMATCH', '书库标识文件无效。', '核对目录，从原书库恢复 .kindle-library-id。'),
    'wrong_library': ('LIBRARY_MISMATCH', '当前目录属于另一份书库。', '接回原书库所在磁盘，核对目录和盘符。'),
    'override': ('LIBRARY_CONFIG', '当前会话覆盖了书库路径。',
                 '在未设置 KINDLETOOL_HOME 和 KINDLETOOL_ROOT 的会话中连接书库。'),
    'invalid_alias': ('LIBRARY_CONFIG', '原书库路径无效。', '给 --previous-root 传完整绝对路径，移除 .. 路径段。'),
    'invalid_arguments': ('LIBRARY_CONFIG', '书库命令参数不正确。', '用 library storage --help 核对选项和路径参数。'),
    'attach_required': ('LIBRARY_CONFIG', '缺少目标书库目录。', '使用 --init 或 --previous-root 时同时指定 --attach 目录。'),
    'invalid_config': ('LIBRARY_CONFIG', '无法读取工具配置。', '核对 settings.json 的权限、JSON 格式和路径，必要时从备份恢复。'),
    'config_write': ('LIBRARY_CONFIG', '无法保存书库配置。', '检查本机配置目录的写入权限与剩余空间，再连接书库。'),
}


def validate_config(config):
    """Reject malformed path values before a falsey override can select the code directory."""
    keys = ('data_root', 'tools_root', 'code_root', 'runtime_python', 'kindlegen', 'library_id')
    if any(not isinstance(config[k], str) or not config[k].strip() for k in keys if k in config):
        raise ValueError('Invalid settings')
    previous = config.get('library_roots', [])
    if not isinstance(previous, list) or any(not isinstance(p, str) or not Path(p).is_absolute() for p in previous):
        raise ValueError('Invalid previous library roots')


def problem(reason):
    from kindletool.tasks.errors import enrich
    code, message, hint = ISSUES[reason]
    usage = reason == 'invalid_arguments'
    return enrich(dict(schema_version=1, state='waiting_for_input' if usage else 'blocked', exit_code=2 if usage else 5,
                       error=dict(code=code, detail=message, message=message, retryable=False, context=dict(reason=reason)),
                       next_action=dict(owner='agent' if usage else 'user', action='correct_options' if usage else 'check_library',
                                        message=hint)), stage='storage')


def emit(data, argv=()):
    if argv[:1] == ['task'] and '--text' in argv:
        print(data['reply'])
    else:
        print(json.dumps(data, ensure_ascii=False))
    return data['exit_code']


def identity(root, expected):
    """Distinguish absence from corruption. Never create a replacement for an invalid ID."""
    marker = root / MARKER
    try:
        info = marker.lstat()
    except FileNotFoundError:
        return None, 'marker_missing' if expected is not None else 'uninitialized'
    if not S_ISREG(info.st_mode) or info.st_size > 128:
        return None, 'marker_invalid'
    try:
        tag = str(UUID(marker.read_text(encoding='ascii').strip()))
    except ValueError:
        return None, 'marker_invalid'
    return tag, 'wrong_library' if expected is not None and expected != tag else None


def access_issue(exc):
    return problem('access_denied' if isinstance(exc, PermissionError) else 'storage_io')


def root_issue(root):
    try:
        return None if S_ISDIR(root.stat().st_mode) else problem('not_directory')
    except FileNotFoundError:
        return problem('missing_root')
    except OSError as exc:
        return access_issue(exc)


def check():
    """Existing unmarked installations continue to work without an implicit migration."""
    from kindletool import paths
    if paths.LIBRARY_ID is not None:
        try:
            if issue := root_issue(paths.ROOT):
                return issue
            _, reason = identity(paths.ROOT, paths.LIBRARY_ID)
            if reason:
                return problem(reason)
        except OSError as exc:
            return access_issue(exc)
    return None


def inspect():
    from kindletool import paths
    result = check() or dict(schema_version=1, state='completed', exit_code=0)
    result.update(data_root=str(paths.ROOT), tools_root=str(paths.TOOLS),
                  protected=paths.LIBRARY_ID is not None, previous_roots=len(paths.LIBRARY_ROOTS))
    if not result['exit_code']:
        try:
            if paths.LIBRARY_ID is None and (issue := root_issue(paths.ROOT)):
                return {**result, **issue}
            usage = shutil.disk_usage(paths.ROOT)
            result.update(free_bytes=usage.free, capacity_bytes=usage.total)
        except OSError as exc:
            result.update(access_issue(exc))
    return result


def attach(folder, initialize=False, aliases=()):
    """Select an already copied library. Never copy, remove or rewrite books here."""
    from kindletool import paths
    if paths._override:
        return problem('override')
    if any(not p.is_absolute() or '..' in p.parts for p in aliases):
        return problem('invalid_alias')
    root = folder.expanduser().resolve()
    config = paths.settings()
    expected = config.get('library_id')
    validate_config(config)
    if issue := root_issue(root):
        return issue
    tag, reason = identity(root, expected)
    if reason == 'uninitialized' and initialize:
        tag = str(uuid4())
        with (root / MARKER).open('x', encoding='ascii') as stream:
            stream.write(tag)
    elif reason:
        return problem(reason)
    old = Path(config.get('data_root', paths.ROOT))
    previous = [Path(p) for p in config.get('library_roots', [])]
    for item in (old, *aliases):
        if item != root and item not in previous:
            previous.append(item)
    config.update(data_root=str(root), library_id=tag,
                  library_roots=[str(p) for p in previous if p != root])
    config.setdefault('tools_root', str(paths.TOOLS))
    stage = paths.CONFIG.with_suffix('.' + uuid4().hex + '.tmp')
    try:
        paths.CONFIG.parent.mkdir(parents=True, exist_ok=True)
        stage.write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')
        try:
            _, reason = identity(root, tag)
        except OSError as exc:
            return access_issue(exc)
        if reason:
            return problem(reason)
        stage.replace(paths.CONFIG)
    except OSError:
        return problem('config_write')
    finally:
        stage.unlink(missing_ok=True)
    return dict(schema_version=1, state='completed', exit_code=0, data_root=str(root),
                protected=True, previous_roots=len(config['library_roots']), books_modified=False)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise argparse.ArgumentError(None, message)


def main(argv):
    parser = Parser(prog='kindle.py library storage', allow_abbrev=False,
                    description='查看当前书库和所在卷的可用空间，或连接已迁移的书库。')
    parser.add_argument('--attach', type=Path, help='选择已经存在的书库目录，只切换本机配置')
    parser.add_argument('--init', action='store_true', help='首次绑定时在指定目录创建标识文件')
    parser.add_argument('--previous-root', type=Path, action='append', default=[],
                        help='换电脑时补登记旧书库绝对路径，可重复指定，无需连接旧盘')
    try:
        args = parser.parse_args(argv)
        if (args.init or args.previous_root) and not args.attach:
            data = problem('attach_required')
        else:
            data = attach(args.attach, args.init, args.previous_root) if args.attach else inspect()
    except (argparse.ArgumentError, RuntimeError):
        data = problem('invalid_arguments')
    except (TypeError, ValueError):
        data = problem('invalid_config')
    except OSError as exc:
        data = access_issue(exc)
    return emit(data)
