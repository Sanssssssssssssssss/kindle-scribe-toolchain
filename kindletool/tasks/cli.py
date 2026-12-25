"""Run one delivery to completion, or return one machine-readable decision."""
import argparse
import json
from pathlib import Path
import sys

from kindletool.comics.upscale import ENGINES
from kindletool.paths import ROOT
from .errors import Problem, classify
from .progress import snapshot, watch


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Problem('INVALID_OPTIONS', message)


def parser():
    top = Parser(prog='kindle.py task', description=__doc__, allow_abbrev=False)
    actions = top.add_subparsers(dest='action', required=True)
    listing = actions.add_parser('list', help='列出本机任务及待处理事项', allow_abbrev=False)
    listing.add_argument('--root', type=Path, default=ROOT / 'reading' / 'jobs')
    listing.add_argument('--title')
    listing.add_argument('--limit', type=int, default=20)
    listing.add_argument('--json', action='store_true')
    listing.add_argument('--text', action='store_true')
    for name, help_text in [('plan', '固定参数和书目，仅检查本机输入'),
                            ('run', '创建并执行，或执行已有计划'), ('resume', '按原范围续做'),
                            ('status', '读取最后的任务快照'), ('watch', '等待执行结束，按变化显示'),
                            ('locate', '按目录项查各版本分册')]:
        sub = actions.add_parser(name, help=help_text, allow_abbrev=False)
        sub.add_argument('--job', required=True, type=Path, help='任务目录')
        view = sub.add_mutually_exclusive_group()
        view.add_argument('--json', action='store_true', help='标准输出为单份 JSON（默认）')
        view.add_argument('--text', action='store_true', help='终端交付单')
        sub.add_argument('--progress', choices=('auto', 'bar', 'events', 'off'), default='auto',
                         help='进度写入标准错误，events 为 JSON Lines')
        if name == 'locate':
            sub.add_argument('--chapter', required=True, help='精确目录项，例如 话029')
        if name not in ('plan', 'run'):
            continue
        # Leave unspecified options unset so existing plans cannot absorb new flags.
        group = sub.add_argument_group('只在创建任务时指定')
        group.add_argument('--input', type=Path)
        group.add_argument('--from-job', type=Path, help='复用已有 manga pipeline 目录，沿用处理参数')
        group.add_argument('--selection', type=Path)
        group.add_argument('--title')
        group.add_argument('--author', action='append')
        group.add_argument('--format', choices=['pdf', 'native', 'both'])
        group.add_argument('--profile', choices=['KS', 'KS3', 'KSCS'])
        group.add_argument('--direction', choices=['ltr', 'rtl'])
        group.add_argument('--crop', type=int, choices=[0, 1, 2])
        group.add_argument('--max-pages', type=int)
        group.add_argument('--max-mib', type=int)
        group.add_argument('--workers', type=int)
        up = group.add_mutually_exclusive_group()
        up.add_argument('--upscale', action='store_true', default=None)
        up.add_argument('--no-upscale', action='store_true', default=None)
        up.add_argument('--engine', choices=tuple(ENGINES), help='指定模型即启用超分')
        group.add_argument('--install', action='store_true', default=None)
        group.add_argument('--archive-only', action='store_true', default=None,
                           help='仅归档并移出明确选中的完整文件')
        group.add_argument('--tags', action='store_true', default=None)
        group.add_argument('--remove', action='append', metavar='DEVICE_PATH',
                           help='经确认的完整旧书路径，可重复')
        group.add_argument('--cleanup-tags', action='store_true', default=None,
                           help='只清理本次已归档文件的本地标签关联')
        group.add_argument('--device-id', help='指定目标设备，换书时必填')
    return top


def options(args):
    return {k: str(v.resolve()) if isinstance(v, Path) else v for k, v in vars(args).items()
            if k not in ('job', 'action', 'progress', 'text', 'json') and v is not None}


def list_tasks(args):
    from kindletool.library.reading import title_key
    if not 1 <= args.limit <= 500:
        raise Problem('INVALID_OPTIONS', 'limit 应在 1 到 500 之间。')
    items = []
    for path in sorted(args.root.resolve().glob('*/task-plan.json'), key=lambda p: p.stat().st_mtime,
                       reverse=True):
        if path.parent.is_symlink() or path.parent.is_junction():
            continue
        try:
            data = snapshot(path.parent)
        except (Problem, ValueError, KeyError, OSError):
            data = {'job': str(path.parent), 'state': 'unreadable'}
        if args.title and title_key(args.title) not in title_key(data.get('title', '')):
            continue
        row = {k: data[k] for k in ('task_id', 'job', 'title', 'state', 'stage', 'done', 'total', 'unit',
                                     'next_action', 'report', 'usb_released', 'heartbeat_at') if k in data}
        row['volumes'] = {fmt: r['count'] for fmt, r in data.get('receipts', {}).items()}
        items.append(row)
        if len(items) == args.limit:
            break
    return dict(schema_version=1, state='completed', exit_code=0, tasks=items)


def locate(data, chapter):
    from kindletool.comics.bundles import read_json
    if not data.get('index_file'):
        raise Problem('INDEX_MISSING')
    index = read_json(Path(data['index_file']))
    found = {edition: rows[chapter] for edition, rows in index.items()
             if edition in data['receipts'] and chapter in rows}
    if not found:
        raise Problem('CHAPTER_NOT_FOUND', chapter=chapter)
    return {'schema_version': 1, 'task_id': data['task_id'], 'state': 'completed',
            'exit_code': 0, 'chapter': chapter, 'locations': found}


def show(data):
    if 'tasks' in data:
        for item in data['tasks']:
            print(f"{item['state']}  {item.get('title', '')}  {item['job']}")
        return
    print(f"{data['state']}  {data.get('title', '')}  {data.get('task_id', '')}")
    if data.get('stage'):
        print(f"{data['stage']}  {data['done']}/{data['total']} {data['unit']}" if data['total'] else data['stage'])
    for target, receipt in data.get('receipts', {}).items():
        print(f"✓ {target}  {receipt['count']} 册  {receipt['path']}")
    for edition, row in data.get('locations', {}).items():
        print(f"{edition}  第 {row['volume']} 册  目录第 {row['entry']} 项  {row['file']}"
              + (f"  第 {row['page']} 页" if 'page' in row else ''))
    if data.get('usb_released'):
        print('✓ USB 可拔线')
    if data.get('tags'):
        print('账号标签已核对提交记录及成员总数。设备界面待确认。')
    if data.get('error'):
        print('! ' + data['error']['code'] + '  ' + data['error']['detail'])
    if data.get('next_action'):
        print('→ ' + data['next_action']['message'])
    if data.get('report'):
        print('▤ ' + data['report'])


def main(argv):
    args = None
    try:
        args = parser().parse_args(argv)
        job = args.job.resolve() if args.action != 'list' else None
        mode = getattr(args, 'progress', 'off')
        if mode == 'auto':
            mode = 'bar' if sys.stderr.isatty() else 'off'
        if args.action == 'list':
            data = list_tasks(args)
        elif args.action == 'watch':
            data = watch(job, mode)
        elif args.action in ('status', 'locate'):
            data = snapshot(job)
            if args.action == 'locate':
                data = locate(data, args.chapter)
        else:
            from .runner import execute
            data = execute(job, args.action, options(args), mode)
    except (Exception, KeyboardInterrupt) as exc:
        data = {'schema_version': 1, **classify(exc, 'cli').outcome()}
    if args and args.text:
        show(data)
    else:
        print(json.dumps({key: value for key, value in data.items() if key != 'index'}, ensure_ascii=False))
    return data['exit_code']
