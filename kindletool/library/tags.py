"""Match an Amazon Content Library export to the USB catalog by item ID."""

from collections import Counter, defaultdict
from html import unescape
import json
from pathlib import Path
from time import sleep
import unicodedata
from urllib.parse import quote
from kindletool.paths import SITE


def add_tag_commands(subparsers):
    tags = subparsers.add_parser('tags', help='按设备书目和亚马逊标签数据做归类对账')
    actions = tags.add_subparsers(dest='tag_action', required=True)
    local = actions.add_parser('local', help='核对并清理已归档原生书的标签关联')
    local.add_argument('local_action', choices=('status', 'sync'))
    local.add_argument('--apply', action='store_true')
    plan = actions.add_parser('plan', help='列出云端已确认没有标签的书籍及建议标签')
    plan.add_argument('snapshot', type=Path, help='内容库导出的 JSON，含书籍编号和 collections')
    account = actions.add_parser('account-page', help='生成使用亚马逊网页会话的只读书目导出页')
    account.add_argument('--output', type=Path, help='本地导出页保存位置')
    cloud = actions.add_parser('account', help='从命令行管理亚马逊账号收藏夹')
    cloud_actions = cloud.add_subparsers(dest='account_action', required=True)
    for name, help_text in (('login', '打开一次亚马逊登录'), ('list', '按书名查账号书目'),
                            ('plan', '预览按系列归类'), ('apply', '执行已保存计划并回读')):
        command = cloud_actions.add_parser(name, help=help_text)
        command.add_argument('--site', choices=('uk', 'us', 'jp'), default=SITE, help='亚马逊站点，默认英国站')
        if name == 'list':
            command.add_argument('--match', default='', help='按书名筛选')
            command.add_argument('--unclassified', action='store_true', help='只显示已确认没有标签的书')
        if name == 'plan':
            command.add_argument('--out', type=Path, help='保存可执行的计划')
            command.add_argument('--limit', type=int, default=0, help='最多规划几本，0 表示全部')
        if name == 'apply':
            command.add_argument('plan', type=Path)


def account_page(output):
    script = Path(__file__).with_name('amazon_tag_export.js').read_text(encoding='utf-8')
    bookmark = 'javascript:' + quote(script, safe='')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(f'''<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kindle 账号书目导出</title>
<style>
body {{ max-width: 42rem; margin: 3rem auto; padding: 0 1.25rem; line-height: 1.7; font-family: system-ui, sans-serif; }}
h1 {{ line-height: 1.3; }}
li + li {{ margin-top: .8rem; }}
.bookmark {{ display: inline-block; padding: .3em .8em; color: white; background: #214336; border-radius: .3em; }}
</style>
<main>
<h1>Kindle 账号书目导出</h1>
<ol>
<li>把 <a class="bookmark" href="{bookmark}">导出 Kindle 书目</a> 拖到浏览器书签栏。</li>
<li>打开注册这台 Kindle 的站点并登录。
<a target="_blank" rel="noopener" href="https://www.amazon.com/hz/mycd/digital-console/contentlist/pdocs/dateDsc/">Amazon.com</a>、
<a target="_blank" rel="noopener" href="https://www.amazon.co.uk/hz/mycd/digital-console/contentlist/pdocs/dateDsc/">Amazon.co.uk</a>、
<a target="_blank" rel="noopener" href="https://www.amazon.co.jp/hz/mycd/digital-console/contentlist/pdocs/dateDsc/">Amazon.co.jp</a>。</li>
<li>内容库加载完后，点一次书签。<code>kindle-account-library.json</code> 会保存到浏览器的下载目录。</li>
</ol>
<p>导出只读取书名、亚马逊编号和可见标签。登录凭据留在亚马逊页面。</p>
</main>
</html>
''', encoding='utf-8')
    return output.resolve()


def plan_tags(catalog, snapshot):
    if isinstance(snapshot, list):
        items = snapshot
    elif isinstance(snapshot, dict) and isinstance(snapshot.get('items'), list):
        items = snapshot['items']
    else:
        raise ValueError('请提供书籍数组，或含 items 数组的内容库 JSON。')
    if any(not isinstance(item, dict) for item in items):
        raise ValueError('内容库 JSON 的每条书籍记录都必须是对象。')

    by_id = defaultdict(list)
    for item in items:
        amazon_id = item.get('asin') or item.get('amazon_id')
        if isinstance(amazon_id, str) and amazon_id.strip():
            by_id[amazon_id.strip().upper()].append(item)

    groups = defaultdict(list)
    checks = []
    counts = Counter()
    series = catalog['collections']
    rows = [(name, entry) for name, entries in series.items() for entry in entries]
    rows.extend((None, entry) for entry in catalog['standalone'])
    for name, entry in rows:
        amazon_id = entry.get('amazon_id')
        detail = {'title': entry['title'], 'device_path': entry['path']}
        if not amazon_id:
            counts['no_device_cloud_id'] += 1
            continue
        detail['amazon_id'] = amazon_id
        candidates = by_id.get(amazon_id, [])
        if len(candidates) != 1:
            reason = 'account_id_ambiguous' if candidates else 'account_id_missing'
        elif not isinstance(candidates[0].get('collections'), list):
            reason = 'membership_missing'
        elif candidates[0]['collections']:
            counts['already_tagged'] += 1
            continue
        elif not name:
            reason = 'series_unknown'
        else:
            groups[name].append(detail)
            counts['confirmed_untagged_with_series'] += 1
            continue
        counts[reason] += 1
        checks.append({**detail, 'reason': reason})

    return {'account_entries': len(items), 'counts': dict(counts),
            'suggested_additions': dict(groups), 'needs_review': checks}


def normalize_label(value):
    return unicodedata.normalize('NFC', unescape(value)).strip().casefold()


def account_plan(inventory, snapshot, login, limit):
    if limit < 0:
        raise ValueError('--limit 必须是零或正整数。')
    report = plan_tags(inventory, snapshot)
    groups = {}
    remaining = limit or report['counts'].get('confirmed_untagged_with_series', 0)
    for name, rows in report['suggested_additions'].items():
        if remaining == 0:
            break
        groups[name] = [row['amazon_id'] for row in rows[:remaining]]
        remaining -= len(groups[name])
    plan = {'schema': 'kindletool-account-plan/v1', 'site': snapshot['site'], 'login': login, 'groups': groups}
    return report, plan


def index_books(snapshot):
    by_id = defaultdict(list)
    for book in snapshot['items']:
        by_id[book['asin']].append(book)
    return by_id


def collection_match(collections, name):
    matches = [item for item in collections if normalize_label(item['name']) == normalize_label(name)]
    if len(matches) > 1:
        raise ValueError(f'发现多个同名收藏夹 {name}，请先核对。')
    return matches[0]['collectionId'] if matches else None


def create_account_collection(client, name):
    from kindletool.library.amazon import AccountError

    problem = None
    try:
        item = client.create_collection(name)
        if isinstance(item, dict):
            cid = item.get('collectionId')
            label = item.get('name') or item.get('collectionName') or name
            if isinstance(cid, str) and cid and isinstance(label, str) and normalize_label(label) == normalize_label(name):
                return cid
    except AccountError as error:
        problem = error
    # Search can lag a successful create. Check again before any resubmission.
    for delay in (0, 1, 3):
        if delay:
            sleep(delay)
        cid = collection_match(client.collections(name), name)
        if cid:
            return cid
    raise problem or AccountError(f'创建后还读不到收藏夹 {name}，请先重新预览。')


def has_collection(book, cid, name):
    tags = book.get('collections') or []
    return cid in tags or any(normalize_label(tag) == normalize_label(name) for tag in tags)


def checked_groups(plan, site, login):
    if (not isinstance(plan, dict) or plan.get('schema') != 'kindletool-account-plan/v1'
            or plan.get('site') != site or plan.get('login') != login):
        raise ValueError('计划不属于当前登录，请重新生成预览。')
    groups = plan.get('groups')
    if not isinstance(groups, dict):
        raise ValueError('归类计划格式错误。')
    seen = set()
    for name, ids in groups.items():
        if (not isinstance(name, str) or not name.strip() or not isinstance(ids, list) or not ids
                or any(not isinstance(key, str) or not key or key in seen for key in ids)
                or len(ids) != len(set(ids))):
            raise ValueError('归类计划含无效或重复的书目编号。')
        seen.update(ids)
    return groups


def apply_account_plan(client, login, plan):
    from kindletool.library.amazon import AccountError

    groups = checked_groups(plan, client.origin.removeprefix('https://'), login)
    current = index_books(client.snapshot())
    collections = client.collections()
    attempted, already, review = [], [], []
    problem = None
    for name, ids in groups.items():
        pending = []
        try:
            cid = collection_match(collections, name)
            for asin in ids:
                matches = current.get(asin, [])
                if len(matches) == 1 and has_collection(matches[0], cid, name):
                    already.append(asin)
                elif len(matches) == 1 and matches[0]['collections'] == []:
                    pending.append(matches[0])
                else:
                    review.append({'asin': asin, 'reason': '书目缺失、重复或标签状态已变化'})
            if not pending:
                continue
            if not cid:
                cid = create_account_collection(client, name)
                collections.append({'name': name, 'collectionId': cid})
            for start in range(0, len(pending), 25):
                batch = pending[start:start + 25]
                attempted.extend((book['asin'], cid, name) for book in batch)
                client.add_books(cid, batch)
        except ValueError as error:
            problem = str(error)
            break

    confirmed = []
    if attempted:
        try:
            for delay in (0, 1.5):
                if delay:
                    sleep(delay)
                fresh = index_books(client.snapshot())
                confirmed = []
                for asin, cid, name in attempted:
                    matches = fresh.get(asin, [])
                    if len(matches) == 1 and has_collection(matches[0], cid, name):
                        confirmed.append(asin)
                if len(confirmed) == len(attempted):
                    break
        except AccountError as error:
            problem = problem or str(error)
    requested = {asin for ids in groups.values() for asin in ids}
    touched = {asin for asin, _, _ in attempted}
    unverified = sorted(touched - set(confirmed))
    not_run = sorted(requested - touched - set(already) - {row['asin'] for row in review})
    return {'requested': sum(map(len, groups.values())), 'confirmed': confirmed, 'already_tagged': already,
            'needs_review': review, 'unverified': unverified, 'not_run': not_run, 'error': problem}


def run_account(args, catalog):
    from kindletool.library.amazon import SITES, session

    if args.account_action == 'plan' and args.limit < 0:
        raise ValueError('--limit 必须是零或正整数。')
    with session(args.site, interactive=args.account_action == 'login') as (client, login):
        if args.account_action == 'login':
            result = {'site': SITES[args.site], 'authorized': True}
        elif args.account_action == 'apply':
            result = apply_account_plan(client, login, json.loads(args.plan.read_text(encoding='utf-8-sig')))
        else:
            snapshot = client.snapshot()
            if args.account_action == 'list':
                matches = [row for row in snapshot['items'] if args.match.casefold() in row['title'].casefold()
                           and (not args.unclassified or row['collections'] == [])]
                result = {**snapshot, 'items': matches, 'matched': len(matches), 'account_items': len(snapshot['items'])}
            else:
                inventory = json.loads(catalog.read_text(encoding='utf-8-sig'))
                result, plan = account_plan(inventory, snapshot, login, args.limit)
                result.update(site=snapshot['site'], failures=snapshot['failures'], planned_groups=plan['groups'])
                if args.out and plan['groups']:
                    with args.out.open('x', encoding='utf-8') as stream:
                        json.dump(plan, stream, ensure_ascii=False, indent=2)
                    result['plan_file'] = str(args.out.resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(any(result.get(key) for key in ('error', 'unverified', 'not_run', 'needs_review') if args.account_action == 'apply'))


def run_tags(args, catalog):
    if args.tag_action == 'local':
        from kindletool.library.local_tags import run
        result = run(catalog.parent.parent, args.local_action, args.apply)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(bool(result.get('pending')))
    if args.tag_action == 'account-page':
        print(account_page(args.output or catalog.parent / 'Kindle账号书目导出.html'))
        return 0
    if args.tag_action == 'account':
        return run_account(args, catalog)
    if not catalog.is_file():
        raise ValueError('请先用 catalog 生成 Kindle 设备书目。')
    inventory = json.loads(catalog.read_text(encoding='utf-8-sig'))
    snapshot = json.loads(args.snapshot.read_text(encoding='utf-8-sig'))
    print(json.dumps(plan_tags(inventory, snapshot), ensure_ascii=False, indent=2))
    return 0
