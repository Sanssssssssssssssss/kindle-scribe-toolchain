"""Check series on demand through the configured plugin CLI, without fetching pages."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from kindletool.comics.bundles import read_json, write_json
from kindletool.library.coverage import collect, compare, fingerprint, identity, import_native, labels, matching_files
from kindletool.library.reading import title_key
from kindletool.paths import CODE_ROOT, ROOT
from kindletool.tasks.errors import Problem, classify, enrich
from kindletool.tasks.progress import exclusive

MESSAGES = {
    'NO_LOCAL_RANGE': '缺本地卷话信息，请核对分册。',
    'AMBIGUOUS': '有多个同名结果，请指定来源。',
    'NO_MATCH': '未找到同名作品，请核对别名。',
    'NO_GROUP': '原分组不存在，请重选分组。',
    'EDITION_CHANGED': '来源作品名已变，请核对版本。',
    'UNIT_MISMATCH': '卷与话无法直接比较，请核对目录。',
    'INCOMPLETE': '目录条目数有变化或返回不全，稍后再查。',
    'DUPLICATE_ENTRY': '目录返回了重复的章节或分组，请稍后复查。',
    'INVALID_SNAPSHOT': '上次查询记录损坏，请核对本机 seen.json。',
    'SOURCE_ERROR': '目录查询失败，稍后再查。',
    'TIMEOUT': '目录响应超时，稍后再查。',
    'INVALID_RESPONSE': '目录数据无法识别，保留上次结果。',
}
FAILED = {'TIMEOUT', 'SOURCE_ERROR', 'INCOMPLETE', 'DUPLICATE_ENTRY', 'INVALID_RESPONSE'}


class CatalogError(Exception):
    def __init__(self, code, **detail):
        self.code, self.detail = code, detail
        super().__init__(code)


def catalog(*args):
    """The public adapter owns connectivity. Persist no raw responses or account data."""
    try:
        proc = subprocess.run([sys.executable, str(CODE_ROOT / 'kindle.py'), 'manga', *args],
                              capture_output=True, encoding='utf-8', errors='replace', timeout=90,
                              env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    except subprocess.TimeoutExpired as exc:
        raise CatalogError('TIMEOUT') from exc
    if proc.returncode:
        raise CatalogError('SOURCE_ERROR')
    try:
        return json.loads(proc.stdout)
    except ValueError as exc:
        raise CatalogError('INVALID_RESPONSE') from exc


def choose(title, binding, cached, query):
    source = binding.get('source') or cached.get('source')
    if not source:
        results = query('search', title)
        if not isinstance(results, list):
            raise CatalogError('INVALID_RESPONSE')
        matches = {r['path_word'] for r in results if title_key(r['name']) == title_key(title)}
        if len(matches) != 1:
            raise CatalogError('AMBIGUOUS' if matches else 'NO_MATCH',
                               candidates=[{'title': r['name'], 'source': r['path_word']} for r in results[:5]])
        source = matches.pop()
    if not re.fullmatch(r'[\w][\w.-]*', source):
        raise CatalogError('INVALID_RESPONSE')
    return source


def inspect_series(item, binding, cached, query=catalog):
    title = item['title']
    unit = binding.get('unit') or ('chapter' if item['units'].get('chapter') else 'volume')
    local = item['units'].get(unit)
    row = dict(title=title, unit=unit, files=len(item['files']), inferred=unit in item['inferred'],
               local_fingerprint=fingerprint(item),
               binding={k: binding[k] for k in ('source', 'group', 'unit') if binding.get(k)})
    try:
        if not local:
            raise CatalogError('NO_LOCAL_RANGE')
        row['local'] = max(local, key=Decimal)
        if not isinstance(cached, dict) or (cached and (
                not isinstance(cached.get('coverage'), list)
                or not all(isinstance(n, str) for n in cached['coverage'])
                or not isinstance(cached.get('checked_at'), str))):
            raise CatalogError('INVALID_SNAPSHOT')
        source = choose(title, binding, cached, query)
        row['source'] = source
        meta = query('source', 'comic', source, '--json')
        expected_title = cached.get('source_title') if binding.get('source') else title
        if (meta['path_word'] != source
                or (expected_title and title_key(meta['name']) != title_key(expected_title))):
            raise CatalogError('EDITION_CHANGED')
        row['source_title'] = meta['name']
        groups = {i['path_word']: i for i in meta['groups']}
        if len(groups) != len(meta['groups']):
            raise CatalogError('DUPLICATE_ENTRY')
        selected = binding.get('group')
        if not selected:
            selected = 'tankobon' if unit == 'volume' and 'tankobon' in groups else 'default'
        if selected not in groups:
            raise CatalogError('NO_GROUP', groups=list(groups))
        row['group'] = selected
        count = groups[selected]['count']
        if not re.fullmatch(r'[0-9]+', str(count)):
            raise CatalogError('INVALID_RESPONSE')
        expected = int(count)
        chapters = query('source', 'chapters', source, '--group', selected, '--json')
        if not isinstance(chapters, list) or not chapters or len(chapters) != expected:
            raise CatalogError('INCOMPLETE', expected=expected)
        remote, other, previews = set(), set(), set()
        ids, numbered = set(), set()
        has_ending = False
        for chapter in chapters:
            name = chapter['name'].strip()
            if not name:
                raise CatalogError('INVALID_RESPONSE')
            chapter_id = chapter.get('uuid') or chapter.get('id')
            if chapter_id:
                if chapter_id in ids:
                    raise CatalogError('DUPLICATE_ENTRY')
                ids.add(chapter_id)
            label_unit, values = labels(name)
            if label_unit == unit:
                # A duplicated page can have the expected length and still omit chapters.
                interval = frozenset(values)
                if interval in numbered:
                    raise CatalogError('DUPLICATE_ENTRY')
                numbered.add(interval)
                remote.update(values)
            else:
                other.update(values)
                if unit == 'chapter' and re.fullmatch(r'最[终終][话話]', name):
                    has_ending = True
                if name.endswith(('试看', '試看', '试读', '試讀')):
                    preview_unit, numbers = labels(name[:-2])
                    if preview_unit == unit:
                        previews.update(numbers)
        if not remote:
            raise CatalogError('UNIT_MISMATCH', other_latest=max(other, key=Decimal) if other else None,
                               examples=[ch['name'] for ch in chapters[:2]])
        previous = None
        if all(cached.get(k) == row[k] for k in ('source', 'group', 'unit')):
            previous = set(cached['coverage'])
            row['previous_check'] = cached['checked_at']
        row.update(compare(local, remote, previous, exact=not row['inferred'],
                           ranges=item.get('ranges', {}).get(unit, ())))
        if has_ending:
            row['unnumbered_ending'] = True
        if previews - remote:
            row['previews'] = sorted(previews - remote, key=Decimal)
        record = dict(source=source, source_title=meta['name'], group=selected, unit=unit,
                      coverage=sorted(remote, key=Decimal),
                      checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
        return row, record
    except (CatalogError, TypeError, ValueError, AttributeError, KeyError, OSError, IndexError, OverflowError) as exc:
        error = exc if isinstance(exc, CatalogError) else CatalogError('INVALID_RESPONSE')
        row.update(state='failed' if error.code in FAILED else 'unmatched', code=error.code,
                   message=MESSAGES[error.code], **error.detail)
        if isinstance(cached, dict) and isinstance(cached.get('checked_at'), str):
            row['last_success'] = cached['checked_at']
        return row, None


def latest_rows(store):
    """Recover the disposable per-series cache from surviving reports if necessary."""
    records = {}
    try:
        saved = read_json(store / 'latest.json')
        if isinstance(saved, dict):
            for key, entry in saved.items():
                if (isinstance(entry, dict) and isinstance(entry.get('checked_at'), str)
                        and isinstance(entry.get('row'), dict) and isinstance(entry['row'].get('title'), str)
                        and identity(entry['row']['title']) == key):
                    records[key] = entry
            if len(saved) == len(records):
                return records
    except (OSError, ValueError):
        pass
    # Only fill absent entries. An older report cannot displace a retained result.
    recovered = {}
    for filename in ('library.json', 'filtered.json'):
        try:
            report = read_json(store / filename)
            checked_at = report['checked_at']
            stamp = datetime.fromisoformat(checked_at).timestamp()
            for row in report['rows']:
                if not isinstance(row, dict) or not isinstance(row.get('title'), str):
                    continue
                key = identity(row['title'])
                if key not in recovered or stamp >= recovered[key][0]:
                    recovered[key] = (stamp, dict(checked_at=checked_at, row=row))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            continue
    for key, (_, entry) in recovered.items():
        records.setdefault(key, entry)
    return records


def check(root, store, bindings, title=None, workers=2, query=catalog, progress=None):
    from kindletool.library.update_view import write_page
    local, warnings = collect(root)
    if title is not None:
        key_filter = identity(title)
        if not key_filter:
            raise Problem('INVALID_OPTIONS', '请指定有效的本机漫画名称。')
        selected = matching_files(local, title)
        # Check whole series only. A document hit in a mixed series must stay offline.
        local = {key: dict(item, document_only=(item['files'] & selected) <= item['documents'])
                 for key, item in local.items() if item['files'] & selected}
        if not local:
            raise Problem('BOOK_NOT_FOUND', '找不到匹配的本地漫画。')
    # Standalone documents have no chapter sequence. Keep them off the public lookup path.
    documents = [k for k, item in local.items() if item.get('document_only')]
    for key in documents:
        del local[key]
    state_path = store / 'seen.json'
    seen = read_json(state_path) if state_path.is_file() else {}
    if not isinstance(seen, dict):
        raise Problem('VERIFY_FAILED', '请核对本地更新记录 seen.json。')
    rows = []
    targets = {k: v for k, v in local.items() if not bindings.get(k, {}).get('paused')}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(inspect_series, info, bindings.get(key, {}), seen.get(key, {}), query): key
                   for key, info in targets.items()}
        for future in as_completed(futures):
            key = futures[future]
            row, record = future.result()
            if record:
                seen[key] = record
            rows.append(row)
            if progress:
                progress(row, len(rows), len(targets))
    counts = dict(Counter(row['state'] for row in rows))
    code = 4 if counts.get('failed') else 2 if counts.get('unmatched') or warnings else 0
    rank = ['updates', 'gaps', 'failed', 'unmatched', 'behind', 'current']
    result = dict(schema_version=1, state='partial' if code else 'completed', exit_code=code,
                  checked_at=datetime.now().astimezone().isoformat(timespec='seconds'),
                  total=len(local), checked=len(rows), paused=len(local)-len(targets), counts=counts,
                  documents_excluded=len(documents),
                  paused_titles=sorted(item['title'] for k, item in local.items() if k not in targets),
                  warnings=warnings, rows=sorted(rows, key=lambda r: (rank.index(r['state']), r['title'])))
    prefix = 'filtered' if title else 'library'
    result['report'] = str(store / (prefix + '.html'))
    latest = latest_rows(store)
    for row in rows:
        latest[identity(row['title'])] = dict(checked_at=result['checked_at'], row=row)
    # A failed report write must not consume the last successful comparison.
    write_page(result)
    write_json(store / (prefix + '.json'), result)
    write_json(store / 'latest.json', latest)
    write_json(state_path, seen)
    return result


def load_bindings(store):
    path = store / 'bindings.json'
    try:
        data = read_json(path) if path.is_file() else {}
    except (OSError, ValueError) as exc:
        raise Problem('VERIFY_FAILED', '无法读取本机查询设置 bindings.json。') from exc
    if not isinstance(data, dict) or any(
            not isinstance(item, dict) or not isinstance(item.get('paused', False), bool)
            or item.get('unit') not in (None, 'volume', 'chapter')
            or any(not isinstance(item[key], str) or not re.fullmatch(r'[\w][\w.-]*', item[key])
                   for key in ('source', 'group') if key in item)
            for item in data.values()):
        raise Problem('VERIFY_FAILED', '请核对本机查询设置 bindings.json。')
    return data


def refresh(root, title=None, workers=2, progress=None):
    """Run one explicitly requested catalog check and publish its offline report."""
    if workers not in (1, 2, 3):
        raise Problem('INVALID_OPTIONS', '并发数应为 1、2 或 3。')
    store = root / 'reading' / 'updates'
    try:
        store.mkdir(parents=True, exist_ok=True)
        with exclusive(store / '.check.lock'):
            return check(root, store, load_bindings(store), title, workers, query=catalog, progress=progress)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise Problem('VERIFY_FAILED', '读取或写入本地更新记录失败。') from exc


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Problem('INVALID_OPTIONS', message)


def parser():
    top = Parser(prog='kindle.py updates', description='按需查本机漫画更新，只读取作品和目录信息。')
    actions = top.add_subparsers(dest='action', required=True)
    for name, desc in [('check', '即时查询'), ('last', '读取上一次全库报告，不联网'),
                       ('import', '核对旧合订本校验值并登记目录'),
                       ('bind', '指定准确的来源作品，可选分组和卷话'),
                       ('unbind', '恢复同名匹配'), ('pause', '暂停检查本书'), ('resume', '恢复检查本书')]:
        sub = actions.add_parser(name, help=desc, allow_abbrev=False)
        if name == 'import':
            sub.add_argument('--receipt', type=Path, required=True)
        elif name != 'last':
            sub.add_argument('--title', required=name != 'check')
        if name == 'check':
            sub.add_argument('--workers', type=int, choices=(1, 2, 3), default=2)
        if name == 'bind':
            sub.add_argument('--source', required=True, help='manga search 返回的 path_word')
            sub.add_argument('--group')
            sub.add_argument('--unit', choices=('volume', 'chapter'))
        output = sub.add_mutually_exclusive_group()
        output.add_argument('--text', action='store_true')
        output.add_argument('--json', action='store_true')
    return top


def configure(root, store, bindings, args):
    local, _ = collect(root)
    key = identity(args.title)
    if key not in local:
        raise Problem('BOOK_NOT_FOUND', '请指定本地漫画的完整系列名。')
    record = bindings.get(key, {})
    paused = record.get('paused', False)
    if args.action == 'bind':
        if not all(re.fullmatch(r'[\w][\w.-]*', value) for value in (args.source, args.group or 'default')):
            raise Problem('INVALID_OPTIONS', '请提供来源和分组标识。')
        record = {k: getattr(args, k) for k in ('source', 'group', 'unit') if getattr(args, k)}
    elif args.action == 'unbind':
        record = {}
    else:
        record['paused'] = args.action == 'pause'
    if args.action in ('unbind', 'bind') and paused:
        record['paused'] = True
    bindings[key] = record
    write_json(store / 'bindings.json', bindings)
    if args.action in ('unbind', 'bind'):
        seen = store / 'seen.json'
        if seen.is_file():
            cache = read_json(seen)
            cache.pop(key, None)
            write_json(seen, cache)
    return dict(schema_version=1, state='completed', exit_code=0, title=local[key]['title'],
                binding=record, message='已更新本机查询设置。')


def partial_feedback(counts, warnings, summary, *, open_failed=False):
    actions = []
    for key, n, retry, action, message in (
        ('local', len(warnings), 'after_fix', 'inspect_receipts', '条本地记录异常，先核对回执和文件。'),
        ('failed', counts.get('failed', 0), 'after_fix', 'review_failed', '套查询失败，按各套的错误码处理。'),
        ('unmatched', counts.get('unmatched', 0), 'after_fix', 'match_edition', '套缺少匹配，核对系列名和版本。'),
    ):
        if n:
            actions.append(dict(owner='agent', action=action, retry=retry, reason=key, count=n,
                                message=f'{n} {message}'))
    if open_failed:
        actions.append(dict(owner='user', action='open_report', retry='never', reason='viewer',
                            message='书架已生成，自动打开失败。请手动打开 report 中的文件。'))
    if not actions:
        return dict(reply=summary + '请查看报告中的待处理项。')
    return dict(reply=summary + ''.join(a['message'] for a in actions),
                next_action=actions[0], pending_actions=actions)


def main(argv):
    from kindletool.library.update_view import display
    args = None
    try:
        args = parser().parse_args(argv or ['check'])
        store = ROOT / 'reading' / 'updates'
        if args.action == 'last':
            path = store / 'library.json'
            if not path.is_file():
                raise Problem('TASK_MISSING', '请先运行 updates check。')
            result = read_json(path)
            if (not isinstance(result, dict) or not isinstance(result.get('rows'), list)
                    or result.get('exit_code') not in (0, 2, 4)
                    or result.get('state') not in ('completed', 'partial')
                    or not isinstance(result.get('counts'), dict)
                    or not isinstance(result.get('warnings'), list)
                    or not {'checked_at', 'report', 'paused', 'checked'} <= result.keys()
                    or result['checked'] != len(result['rows'])
                    or any(not isinstance(row, dict) or not isinstance(row.get('state'), str)
                           or not isinstance(row.get('title'), str) for row in result['rows'])
                    or Counter(row['state'] for row in result['rows']) != result['counts']):
                raise Problem('VERIFY_FAILED', '上次整库结果损坏，请核对 library.json。', reason='receipt')
        elif args.action == 'check':
            def progress(row, done, total):
                if args.text:
                    print(f'[{done}/{total}] {row["title"]}', file=sys.stderr, flush=True)
            result = refresh(ROOT, args.title, args.workers, progress)
        else:
            store.mkdir(parents=True, exist_ok=True)
            with exclusive(store / '.check.lock'):
                if args.action == 'import':
                    count = import_native(ROOT, store, args.receipt)
                    result = dict(schema_version=1, state='completed', exit_code=0, books=count,
                                  message=f'已核对并登记 {count} 本本地合订目录。')
                else:
                    result = configure(ROOT, store, load_bindings(store), args)
    except Problem as exc:
        result = dict(schema_version=1, **exc.outcome())
        if exc.code == 'TASK_BUSY':
            result['next_action'] = dict(owner='agent', action='wait', message='等当前书目查询结束后再试。')
        elif exc.code == 'BOOK_NOT_FOUND':
            result['next_action'] = dict(owner='agent', action='check_local_title', message='核对本机书库的完整系列名。')
        elif exc.code == 'TASK_MISSING':
            result['next_action'] = dict(owner='agent', action='request_check', message='如需联网查询，请先运行 updates check。')
        elif exc.code == 'VERIFY_FAILED':
            result['next_action'] = dict(owner='agent', action='inspect_receipts', message=exc.detail or '请核对本地查新记录。')
        elif exc.code == 'INVALID_OPTIONS':
            result['next_action'] = dict(owner='agent', action='correct_options', message='核对参数，请查看 updates --help。')
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        problem = classify(exc, 'updates')
        if problem.code == 'INTERNAL_ERROR':
            problem = Problem('VERIFY_FAILED', '读取或写入本地更新记录失败。')
        result = dict(schema_version=1, **problem.outcome())
    if result.get('error'):
        result = enrich(result, stage='updates')
    elif 'rows' in result:
        counts = result['counts']
        result['reply'] = (f"已查 {result['checked']} 套，{counts.get('updates', 0)} 套有更新，"
                           f"{counts.get('gaps', 0)} 套有缺章。")
        if result.get('documents_excluded'):
            result['reply'] += f"已跳过 {result['documents_excluded']} 组本地文档。"
        if result['state'] == 'partial':
            result.update(partial_feedback(counts, result['warnings'], result['reply']))
    if args and args.text:
        display(result)
    else:
        print(json.dumps(result, ensure_ascii=False))
    return result['exit_code']
