"""Coordinate existing converters and proof checks without granting new delivery scope."""
from collections import deque
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from kindletool.comics.bundles import read_json, write_json
from kindletool.comics.verification import verify
from kindletool.comics.workflow import read_profile
from kindletool.paths import CODE_ROOT, ROOT, SITE, relocate
from .errors import Problem, classify
from .issues import ISSUES
from .editions import edition_books, index_books
from .navigation import write_reading_page
from .progress import Reporter, exclusive, now, stream_events


def checksum(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def validate(options):
    archive = options.get('archive_only')
    if archive and (not options.get('remove') or
                    set(options) - {'archive_only', 'remove', 'cleanup_tags', 'device_id'}):
        raise Problem('INVALID_OPTIONS', '仅归档任务需要旧书路径和设备 ID，不能组合制作或传书参数。')
    if (options.get('format', 'pdf') == 'pdf' and options.get('install')
            or (options.get('tags') or options.get('remove') or options.get('device_id'))
            and not (options.get('install') or archive)
            or options.get('cleanup_tags') and not options.get('remove')
            or options.get('remove') and not options.get('device_id')):
        raise Problem('INVALID_OPTIONS', '传书需 native 或 both 和 --install。换书还需 --device-id，清理标签需 --remove。')
    paths = options.get('remove', [])
    if (len({p.casefold() for p in paths}) != len(paths)
            or any(not p.startswith('documents/') or '\\' in p or
                   any(x in ('', '.', '..') for x in p.split('/')) for p in paths)):
        raise Problem('INVALID_OPTIONS', '使用盘点中不重复的 documents/ 完整文件路径。')
    if min(options.get(k, 1) for k in ('workers', 'max_pages', 'max_mib')) < 1:
        raise Problem('INVALID_OPTIONS', '并发数和分册预算必须为正数。')
    if archive:
        return
    if 'from_job' in options:
        if set(options) - {'from_job', 'format', 'workers', 'install', 'tags', 'remove', 'device_id', 'cleanup_tags'}:
            raise Problem('PLAN_CONFLICT', '--from-job 沿用原计划的处理参数。')
    elif not all(options.get(k) for k in ('input', 'title', 'author')):
        missing = ['--' + k for k in ('input', 'title', 'author') if not options.get(k)]
        raise Problem('INVALID_OPTIONS', '补齐参数，或用 --from-job 复用已有计划。', missing_options=missing)
    for field in ('input', 'selection'):
        if field in options and not Path(options[field]).exists():
            raise Problem('INPUT_MISSING', field=field, path=options[field])
    if options.get('format') != 'native' and options.get('crop'):
        raise Problem('INVALID_OPTIONS', 'PDF 需要 --crop 0。')


def invoke(work, action, report, extra=()):
    """Drain the worker as it runs. stdout of the parent remains a single result."""
    command = [sys.executable, '-u', str(CODE_ROOT / 'kindle.py'), 'manga', 'pipeline',
               action, '--job', str(work), *extra]
    env = {**os.environ, 'KINDLETOOL_TASK_EVENTS': '1', 'PYTHONIOENCODING': 'utf-8'}
    if action == 'install':
        env['KINDLETOOL_EXPECT_DEVICE'] = report.data['device_id']
    converted = {int(p.parent.name) for p in (work / 'chapters').glob('*/conversion.json')
                 if p.parent.name.isdecimal()} if action == 'build' else set()
    diagnostics = deque(maxlen=6)
    failure = None
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                          text=True, encoding='utf-8', errors='replace') as process:
        try:
            for line in process.stdout:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    diagnostics.append(line.strip()[:400])
                else:
                    if isinstance(row, dict):
                        issue = row.get('task_failure') or row.get('error')
                        if isinstance(issue, dict) and issue.get('code') in ISSUES:
                            failure = issue
                        else:
                            stream_events(report, row, converted)
            if process.wait():
                if action == 'install' and diagnostics and (not failure or failure['code'] == 'DEVICE_IO'):
                    # The USB worker can launch a Calibre subprocess. Its diagnostics
                    # carry the actual failure, while CalledProcessError only has an exit code.
                    detailed = classify(ValueError('\n'.join(diagnostics)), 'usb')
                    if detailed.code != 'DEVICE_IO':
                        raise detailed
                if failure:
                    raise Problem(failure['code'], failure.get('detail', ''), **(failure.get('context') or {}))
                raise ValueError('\n'.join(diagnostics) or f'{action} returned {process.returncode}')
        except BaseException:
            if process.poll() is None:
                process.terminate()
            raise


def prepare(work, options, report):
    if options.get('archive_only'):
        return {'series': '归档移出', 'chapters': [], 'source_hash': checksum(options), 'upscale': False}
    if 'from_job' not in options:
        extra = []
        for key in ('input', 'selection', 'title', 'profile', 'direction', 'crop', 'max_pages', 'max_mib', 'engine'):
            if key in options:
                extra.extend(['--' + key.replace('_', '-'), str(options[key])])
        for author in options['author']:
            extra.extend(['--author', author])
        if options.get('upscale'):
            extra.append('--upscale')
        invoke(work, 'plan', report, extra)
    elif not (work / 'workflow.json').is_file():
        raise Problem('TASK_MISSING', '没有找到原 pipeline 计划。')
    profile = read_profile(work)
    if profile['crop'] and options.get('format') != 'native':
        raise Problem('INVALID_OPTIONS', '这个计划已指定裁切，无法导出 PDF。')
    return profile


def verify_stage(report, work, target):
    report.stage('verify_' + target)
    try:
        proof = verify(work, target)
        if proof['state'] != 'passed' or proof['source_hash'] != report.data['source_hash']:
            raise Problem('VERIFY_FAILED')
    except Exception:
        # A previous receipt must not be shown as current after a failed recheck.
        dependent = {'native': ('native', 'usb', 'tags'), 'usb': ('usb', 'tags')}.get(target, (target,))
        for name in dependent:
            report.data['receipts'].pop(name, None)
        if 'tags' in dependent:
            report.data.pop('tags', None)
        raise
    path = report.job / ('verify-' + target + '.json')
    write_json(path, proof)
    record = {'path': str(path), 'count': len(proof['books']), 'pages': proof['pages'],
              'files': [b['file'] for b in proof['books']]}
    if target == 'pdf':
        record['sizes'] = [Path(file).stat().st_size for file in record['files']]
    report.emit(receipts={**report.data['receipts'], target: record})
    return proof


def deliver(report, work, profile, options):
    from .delivery import device_steps, account_steps
    formats = 'archive' if options.get('archive_only') else options.get('format', 'pdf')
    for edition in ('pdf', 'native'):
        if formats not in (edition, 'both'):
            continue
        existing = 'desktop.json' if edition == 'pdf' else 'build-complete.json'
        if edition not in report.data['receipts'] and not (work / existing).is_file():
            report.stage(edition, len(profile['chapters']), '章')
            invoke(work, 'pdf' if edition == 'pdf' else 'build', report,
                   ['--workers', str(options.get('workers', 2))])
        verify_stage(report, work, edition)
        path = report.job / 'reading-index.json'
        index = read_json(path) if path.exists() else {}
        index[edition] = index_books(edition_books(work, edition), edition)
        write_json(path, index)
        report.emit(index_file=str(path))
        if edition == 'pdf':
            page = write_reading_page(report.data, report.job / 'reading-index.html', root=ROOT)
            report.emit(reading_page=str(page))
    if options.get('install') or options.get('archive_only'):
        if not report.data.get('usb_released'):
            device_steps(report, work, options, invoke, verify_stage)
        elif options.get('install'):
            verify_stage(report, work, 'usb')
        account_steps(report, work, options, invoke, verify_stage)
    report.stage('done', state='completed', exit_code=0, next_action=None, error=None)


def execute(job, action, options, mode):
    plan_path = job / 'task-plan.json'
    new = not plan_path.is_file()
    if new:
        if action == 'resume' or (action == 'run' and not options):
            raise Problem('TASK_MISSING')
        validate(options)
        if 'input' in options and job.is_relative_to(Path(options['input'])):
            raise Problem('INVALID_OPTIONS', '任务目录需放在输入目录之外。')
        job.mkdir(parents=True, exist_ok=True)
    with exclusive(job / '.task.lock'):
        if new:
            if any(p.name != '.task.lock' for p in job.iterdir()):
                raise Problem('PLAN_CONFLICT', '新任务需要空目录。')
            work = Path(options.get('from_job', job / 'pipeline'))
            plan = {'schema_version': 1, 'task_id': uuid4().hex, 'options': options,
                    'home': str(ROOT), 'site': SITE, 'work': str(work)}
            write_json(plan_path, plan)
            data = {'schema_version': 1, 'task_id': plan['task_id'], 'plan_hash': checksum(plan),
                    'job': str(job), 'pipeline_job': str(work), 'started_at': now(), 'receipts': {},
                    'usb_released': False, 'device_ui_verified': False, 'attempts': 0}
        else:
            try:
                plan = read_json(plan_path, raw=True)
                data = read_json(job / 'status.json', raw=True)
            except (ValueError, FileNotFoundError) as exc:
                raise Problem('TASK_RECORD_INVALID') from exc
            if (not isinstance(plan, dict) or not isinstance(plan.get('options'), dict)
                    or not {'home', 'site', 'task_id', 'work'} <= plan.keys()
                    or not isinstance(data, dict) or not isinstance(data.get('receipts'), dict)
                    or not {'job', 'task_id', 'plan_hash', 'pipeline_job', 'attempts'} <= data.keys()):
                raise Problem('TASK_RECORD_INVALID')
            if options or action == 'plan' or data['plan_hash'] != checksum(plan):
                raise Problem('PLAN_CONFLICT')
            plan, data = relocate(plan), relocate(data)
            if (plan['home'] != str(ROOT) or plan['site'] != SITE or data['job'] != str(job)
                    or plan['task_id'] != data['task_id'] or plan['work'] != data['pipeline_job']):
                raise Problem('PLAN_CONFLICT')
            options = plan['options']
            validate(options)
            work = Path(plan['work'])
        # A resumed job publishes a reading link only after rechecking this run.
        data.pop('reading_page', None)
        data.update(state='running', error=None, next_action=None, exit_code=0,
                    attempts=data['attempts'] + 1, stage='plan', done=0, total=0, unit='')
        with Reporter(job, data, mode) as report:
            try:
                report.emit()
                if 'source_hash' not in data or options.get('archive_only'):
                    profile = prepare(work, options, report)
                else:
                    profile = read_profile(work)
                    if data['source_hash'] != profile['source_hash']:
                        raise Problem('INPUT_CHANGED')
                report.emit(source_hash=profile['source_hash'], title=profile['series'],
                            chapters=len(profile['chapters']), format=('archive' if options.get('archive_only')
                                                                       else options.get('format', 'pdf')),
                            processing={key: profile.get(key) for key in
                                        ('direction', 'profile', 'crop', 'upscale', 'max_pages', 'max_bytes')},
                            engine=profile.get('engine', 'waifu2x') if profile['upscale'] else None,
                            scope={'install': bool(options.get('install')), 'tags': bool(options.get('tags')),
                                   'remove': options.get('remove', []),
                                   'cleanup_tags': bool(options.get('cleanup_tags'))})
                if action == 'plan':
                    report.emit(state='planned', next_action={'owner': 'agent', 'action': 'run',
                                                             'message': '使用 task run --job 执行已保存的计划。'})
                else:
                    deliver(report, work, profile, options)
            except (Exception, KeyboardInterrupt) as exc:
                if data['stage'] == 'plan':
                    data['receipts'] = {}
                report.emit(**classify(exc, data['stage']).outcome())
        return data
