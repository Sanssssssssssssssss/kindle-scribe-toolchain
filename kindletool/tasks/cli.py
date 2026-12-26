"""Run one delivery to completion, or return one machine-readable decision."""
import argparse
import json
from pathlib import Path
import re
import sys

from kindletool.comics.upscale import ENGINES
from kindletool.paths import ROOT, library_path
from kindletool.library import storage
from .errors import Problem, classify, enrich, explain
from .navigation import locate
from .progress import LABELS, snapshot, watch
from .view import STATES


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Only quote option names in public replies. Values can contain private paths.
        flags = list(dict.fromkeys(re.findall(r'--[A-Za-z][A-Za-z0-9-]*', message)))
        context = {}
        if flags and 'not allowed with argument' in message:
            context = dict(reason='conflict', options=flags)
        elif flags and 'required' in message:
            context = dict(reason='required', missing_options=flags)
        elif flags and 'invalid choice' in message:
            action = next((a for a in self._actions if flags[0] in a.option_strings), None)
            context = dict(reason='choice', option=flags[0], choices=list(action.choices or ()) if action else [])
        elif flags and 'expected one argument' in message:
            context = dict(reason='missing_value', option=flags[0])
        elif flags and 'invalid int value' in message:
            context = dict(reason='integer', option=flags[0])
        elif flags and 'unrecognized arguments' in message:
            context = dict(reason='unknown_option', option=flags[0])
        context.setdefault('reason', 'argument_parse')
        raise Problem('INVALID_OPTIONS', '命令行参数有误。', **context)


def parser():
    top = Parser(prog='kindle.py task', description=__doc__, allow_abbrev=False)
    actions = top.add_subparsers(dest='action', required=True)
    lookup = actions.add_parser('explain', help='离线查询错误原因和处理办法', allow_abbrev=False)
    lookup.add_argument('code', help='错误码，例如 DEVICE_FULL')
    output = lookup.add_mutually_exclusive_group()
    output.add_argument('--text', action='store_true', help='仅显示中文说明')
    output.add_argument('--json', action='store_true', help='返回结构化说明（默认）')
    listing = actions.add_parser('list', help='列出本机任务及待处理事项', allow_abbrev=False)
    listing.add_argument('--root', type=library_path, default=ROOT / 'reading' / 'jobs')
    listing.add_argument('--title')
    listing.add_argument('--limit', type=int, default=20)
    listing.add_argument('--json', action='store_true')
    listing.add_argument('--text', action='store_true')
    for name, help_text in [('plan', '固定参数和书目，仅检查本机输入'),
                            ('run', '创建并执行，或执行已有计划'), ('resume', '按原范围续做'),
                            ('status', '读取最后的任务快照'), ('watch', '等待执行结束，按变化显示'),
                            ('locate', '按目录项查各版本分册')]:
        sub = actions.add_parser(name, help=help_text, allow_abbrev=False)
        sub.add_argument('--job', required=True, type=library_path, help='任务目录')
        view = sub.add_mutually_exclusive_group()
        view.add_argument('--json', action='store_true', help='标准输出为单份 JSON（默认）')
        view.add_argument('--text', action='store_true', help='终端交付单')
        sub.add_argument('--progress', choices=('auto', 'bar', 'events', 'off'), default='auto',
                         help='进度写入标准错误，events 为 JSON Lines')
        if name == 'locate':
            sub.add_argument('--chapter', required=True, help='原目录标签或明确的卷话，例如 第29话、卷03')
        if name not in ('plan', 'run'):
            continue
        # Leave unspecified options unset so existing plans cannot absorb new flags.
        group = sub.add_argument_group('只在创建任务时指定')
        group.add_argument('--input', type=library_path)
        group.add_argument('--from-job', type=library_path, help='复用已有 manga pipeline 目录，沿用处理参数')
        group.add_argument('--selection', type=library_path)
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
        except (Problem, ValueError, KeyError, OSError) as exc:
            data = enrich({**classify(exc, 'status').outcome(), 'job': str(path.parent),
                           'state': 'unreadable'}, stage='status')
        if args.title and title_key(args.title) not in title_key(data.get('title', '')):
            continue
        data.setdefault('job', str(path.parent))
        row = {k: data[k] for k in ('task_id', 'job', 'title', 'state', 'stage', 'done', 'total', 'unit',
                                     'reply', 'next_action', 'report', 'reading_page', 'usb_released',
                                     'heartbeat_at') if k in data}
        if data.get('error'):
            row['error'] = {k: data['error'][k] for k in ('code', 'category', 'stage', 'message', 'retryable')}
        row['volumes'] = {fmt: r['count'] for fmt, r in data.get('receipts', {}).items()}
        items.append(row)
        if len(items) == args.limit:
            break
    failures = sum(bool(row.get('error')) for row in items)
    reply = f'列出 {len(items)} 项任务。' if items else '没有找到匹配的任务。'
    if failures:
        reply += f'其中 {failures} 项需要处理。'
    return dict(schema_version=1, state='completed', exit_code=0, tasks=items, reply=reply)


def show(data):
    if 'tasks' in data:
        print(data['reply'])
        for item in data['tasks']:
            print(f"{STATES.get(item['state'], '状态不可读')}  {item.get('title', '')}  {item['job']}")
            if item.get('error'):
                print(f"  {item['error']['code']}  {item['reply']}")
        return
    print(f"{STATES.get(data['state'], data['state'])}  {data.get('title', '')}  {data.get('task_id', '')}".rstrip())
    if data.get('error'):
        error = data['error']
        print(f"{error['code']}  {data['reply']}")
        if error['code'] == 'CHAPTER_AMBIGUOUS':
            candidates = error.get('context', {}).get('candidates', [])
            if candidates:
                print('候选项  ' + '、'.join(candidates))
    elif data.get('stage'):
        label = LABELS.get(data['stage'], data['stage'])
        print(f"{label}  {data.get('done', 0)}/{data['total']} {data.get('unit', '')}" if data.get('total') else label)
    for target, receipt in data.get('receipts', {}).items():
        count = '' if data.get('error') else f"{receipt['count']} 册  "
        print(f"✓ {target}  {count}{receipt['path']}")
    for edition, row in data.get('locations', {}).items():
        match = data['matches'][edition]
        note = '（合并项起点）' if match['kind'] == 'range' else ''
        print(f"{edition}  {match['label']}{note}  第 {row['volume']} 册  目录第 {row['entry']} 项  {row['file']}"
              + (f"  第 {row['page']} 页" if 'page' in row else ''))
    if data.get('reading_page'):
        print('阅读目录  ' + data['reading_page'])
    if data.get('usb_released') and not data.get('error'):
        print('✓ 本任务的 USB 步骤已结束')
    if data.get('tags') and not data.get('error'):
        print('账号标签已核对提交记录及成员总数。设备界面待确认。')
    if data.get('next_action') and not data.get('error'):
        print('→ ' + data['next_action']['message'])
    if data.get('report'):
        print('▤ ' + data['report'])


def main(argv):
    args = None
    try:
        args = parser().parse_args(argv)
        job = args.job.resolve() if hasattr(args, 'job') else None
        mode = getattr(args, 'progress', 'off')
        if mode == 'auto':
            mode = 'bar' if sys.stderr.isatty() else 'off'
        if args.action == 'explain':
            data = explain(args.code)
        elif args.action == 'list':
            data = list_tasks(args)
        elif args.action == 'watch':
            data = watch(job, mode)
        elif args.action in ('status', 'locate'):
            data = snapshot(job)
            if args.action == 'locate':
                data = enrich(locate(data, args.chapter), stage='locate')
        else:
            from .runner import execute
            data = execute(job, args.action, options(args), mode)
    except (Exception, KeyboardInterrupt) as exc:
        lookup = argv and argv[0] == 'explain'
        problem = None if lookup else storage.check()
        stage = {'locate': 'locate', 'status': 'status', 'watch': 'status'}.get(args.action, 'cli') if args else 'cli'
        data = enrich(problem or {'schema_version': 1, **classify(exc, stage).outcome()}, stage=stage)
    if (args and args.text) or (args is None and '--text' in argv and '--json' not in argv):
        if args and args.action == 'explain':
            print(data['reply'])
        else:
            show(data)
    else:
        print(json.dumps({key: value for key, value in data.items() if key != 'index'}, ensure_ascii=False))
    return data['exit_code']
