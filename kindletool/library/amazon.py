"""Use an isolated, user-authorized Edge session for the Kindle Content Library."""

from contextlib import contextmanager, suppress
from html import unescape
import json
import msvcrt
import os
from pathlib import Path
import sys
from time import sleep
from uuid import uuid4


SITES = {'uk': 'www.amazon.co.uk', 'us': 'www.amazon.com', 'jp': 'www.amazon.co.jp'}
CONTENT = '/hz/mycd/digital-console/contentlist/pdocs/dateDsc/'
PAGE_SIZE = 50
OWNERSHIP = (('KindlePDoc', 'pdocs', 'Desktop'), ('Ebook', 'booksAll', 'LargeDesktop'))
PROFILE_ROOT = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'KindleTool' / 'Amazon'
from kindletool.paths import TOOLS

DEPENDENCIES = TOOLS / 'kindle-account-python'

REQUEST = r"""({origin, path, form}) => {
    if (location.origin !== origin || !location.pathname.startsWith('/hz/mycd/')) {
        return path ? {status: 0} : false;
    }
    const candidates = [window.csrfToken, window.csrfToken?.csrfToken, window.mycdConfig?.csrfToken,
        document.querySelector('input[name="csrfToken"]')?.value];
    let token = candidates.find(value => typeof value === 'string' && value.length);
    if (!token) {
        for (const script of document.scripts) {
            token = script.textContent.match(/\bcsrfToken["']?\s*[:=]\s*["']([^"']+)["']/)?.[1];
            if (token) break;
        }
    }
    if (!path || !token) return path ? {status: 0} : Boolean(token);
    const body = new URLSearchParams({clientId: 'MYCD_WebService', csrfToken: token, ...form});
    return fetch(path, {method: 'POST', body, credentials: 'same-origin', redirect: 'manual',
        cache: 'no-store', signal: AbortSignal.timeout(25000)})
        .then(async response => ({status: response.status, body: await response.text()}))
        .catch(() => ({status: -1}));
}"""


class AccountError(ValueError):
    pass


def playwright_api():
    if DEPENDENCIES.is_dir() and str(DEPENDENCIES) not in sys.path:
        sys.path.insert(0, str(DEPENDENCIES))
    try:
        from playwright import sync_api
    except ImportError as error:
        raise AccountError('缺少账号会话依赖，见 docs/kindle-account.md。') from error
    return sync_api


@contextmanager
def edge_page(profile, interactive):
    api = playwright_api()
    with api.sync_playwright() as playwright:
        try:
            context = playwright.chromium.launch_persistent_context(
                str(profile), channel='msedge', headless=not interactive, chromium_sandbox=True,
                args=['--disable-sync'], timeout=25000)
        except api.Error as error:
            raise AccountError('无法打开 KindleTool 的 Edge 会话，请确认 Edge 已安装且该登录窗口已关闭。') from error
        try:
            yield context.pages[0] if context.pages else context.new_page()
        except api.TimeoutError as error:
            raise AccountError('等待亚马逊内容库超时，请检查网络或重新运行账号登录。') from error
        except api.Error as error:
            raise AccountError('亚马逊内容库会话已关闭或网络请求中断。') from error
        finally:
            with suppress(api.Error):
                context.close()


@contextmanager
def session(site, interactive=False):
    profile = PROFILE_ROOT / site
    state = profile / 'login.json'
    if not interactive and not state.is_file():
        raise AccountError(f'该站点还没登录，请运行 python kindle.py tags account login --site {site}。')
    profile.mkdir(parents=True, exist_ok=True)
    with (profile / 'session.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise AccountError('该站点已有账号命令在运行。') from error
        origin = 'https://' + SITES[site]
        with edge_page(profile / 'Edge', interactive) as page:
            page.goto(origin + CONTENT, wait_until='domcontentloaded', timeout=25000)
            if interactive:
                print('请在打开的亚马逊窗口完成登录，登录成功后窗口会自动关闭。', file=sys.stderr, flush=True)
            try:
                page.wait_for_function(REQUEST, arg={'origin': origin}, timeout=300000 if interactive else 12000)
            except playwright_api().TimeoutError as error:
                raise AccountError(f'尚未打开已登录的内容库。请运行 python kindle.py tags account login --site {site}。') from error
            client = AmazonAccount(page, origin)
            if interactive:
                client.collections()
                login = str(uuid4())
                draft = state.with_suffix('.partial')
                draft.write_text(json.dumps({'login': login}), encoding='utf-8')
                draft.replace(state)
            else:
                login = json.loads(state.read_text(encoding='utf-8'))['login']
            yield client, login


def tags_of(row):
    tags = set()
    supplied = False
    for key in ('collectionList', 'collectionIds', 'collectionNames', 'collections'):
        entries = row.get(key)
        if not isinstance(entries, list):
            continue
        supplied = True
        for entry in entries:
            fields = (entry.get('collectionId'), entry.get('name'), entry.get('collectionName')) if isinstance(entry, dict) else (entry,)
            names = [unescape(field).strip() for field in fields if isinstance(field, str) and field.strip()]
            tags.update(names or ['[账号标记的收藏夹]'])
    count = row.get('collectionCount')
    if tags:
        return sorted(tags)
    if type(count) is int and count > 0:
        return ['[账号标记的收藏夹]']
    return [] if supplied or (type(count) is int and count == 0) else None


class AmazonAccount:
    def __init__(self, page, origin):
        self.page = page
        self.origin = origin

    def call(self, activity, parameters, *, collection=False):
        if collection:
            path = '/hz/mycd/ajax'
            form = {'data': json.dumps({'param': {activity: parameters}}, ensure_ascii=False)}
        else:
            path = '/hz/mycd/digital-console/ajax'
            form = {'activity': activity, 'activityInput': json.dumps(parameters, ensure_ascii=False)}
        response = self.page.evaluate(REQUEST, {'origin': self.origin, 'path': path, 'form': form})
        status = response['status']
        if status in (0, 401, 403):
            raise AccountError('亚马逊会话需要重新登录或验证。')
        if not 200 <= status < 300:
            detail = f'HTTP {status}' if status > 0 else '网络请求中断'
            raise AccountError(f'亚马逊内容库 {activity} 失败，{detail}。')
        try:
            try:
                body = json.loads(response['body'])
            except json.JSONDecodeError:
                body = json.loads(unescape(response['body']))
            payload = body.get(activity)
            if payload is None:
                payload = (body.get('G_DATA') or {}).get(activity)
            if isinstance(payload, dict):
                if payload.get('success') is not False:
                    return payload
                # The UK website returns valid ownership rows with success=false.
                if (activity == 'GetContentOwnershipData' and isinstance(payload.get('items'), list)
                        and type(payload.get('numberOfItems')) is int and payload['numberOfItems'] >= 0):
                    return payload
        except (json.JSONDecodeError, AttributeError):
            pass
        raise AccountError(f'亚马逊内容库没有返回有效的 {activity} 数据。')

    def pages(self, activity, get_params, *, collection=False):
        start = 0
        seen = set()
        for _ in range(200):
            payload = self.call(activity, get_params(start), collection=collection)
            rows = payload.get('items')
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise AccountError(f'亚马逊内容库的 {activity} 分页格式已变化。')
            total = payload.get('totalContentCount', payload.get('numberOfItems'))
            more = payload.get('hasMoreItems', payload.get('hasMore'))
            if not rows:
                if more is True or (type(total) is int and total > start):
                    raise AccountError(f'亚马逊内容库的 {activity} 分页不完整。')
                return
            key = tuple(str(row.get('asin') or row.get('collectionId') or row.get('title')) for row in rows)
            if key in seen:
                raise AccountError(f'亚马逊内容库的 {activity} 返回了重复页。')
            seen.add(key)
            yield from rows
            start += len(rows)
            if type(total) is int and total >= 0:
                if start >= total and more is not True:
                    return
            elif more is False or (more is not True and len(rows) < PAGE_SIZE):
                return
            sleep(0.15)
        raise AccountError(f'亚马逊内容库的 {activity} 分页超过限制。')

    def snapshot(self):
        items = []
        failures = {}
        for kind, category, surface in OWNERSHIP:
            def params(start):
                return {'contentType': kind, 'contentCategoryReference': category, 'itemStatusList': ['Active'],
                        'surfaceType': surface, 'fetchCriteria': {'sortOrder': 'DESCENDING', 'sortIndex': 'DATE',
                                                                  'startIndex': start, 'batchSize': PAGE_SIZE,
                                                                  'totalContentCount': -1}}
            try:
                rows = list(self.pages('GetContentOwnershipData', params))
            except AccountError as error:
                failures[kind] = str(error)
                continue
            for row in rows:
                asin = row.get('asin')
                if isinstance(asin, str) and asin.strip():
                    title = row.get('title') or row.get('displayTitle') or ''
                    items.append({'asin': asin.strip().upper(), 'title': unescape(str(title)),
                                  'kind': kind, 'collections': tags_of(row)})
        if len(failures) == len(OWNERSHIP):
            raise AccountError(next(iter(failures.values())))
        return {'site': self.origin.removeprefix('https://'), 'failures': failures, 'items': items}

    def collections(self, search=None):
        def params(start):
            fields = {'startIndex': start, 'batchSize': PAGE_SIZE, 'sortOrder': 'DESCENDING', 'sortIndex': 'MODIFIED_DATE'}
            if search:
                fields['searchPhrase'] = search
            return fields

        rows = list(self.pages('GetCollections', params, collection=True))
        if any(not (isinstance(row.get('name'), str) and isinstance(row.get('collectionId'), str)
                    and row['collectionId']) for row in rows):
            raise AccountError('亚马逊收藏夹列表缺少名称或编号。')
        return rows

    def create_collection(self, name):
        result = self.call('CreateCollection', {'collectionName': name}, collection=True)
        return result.get('newCollectionItem')

    def add_books(self, collection_id, books):
        self.call('AddContentToCollection', {'collectionList': [{'collectionId': collection_id}],
                   'contentList': [{'asin': book['asin']} for book in books],
                   'categoryList': [{'category': book['kind']} for book in books]}, collection=True)

    def add_local_books(self, collection_id, document_ids):
        for index, document_id in enumerate(document_ids):
            if index:
                sleep(2)
            self.add_books(collection_id, [{'asin': document_id, 'kind': 'KindlePDoc'}])

    def collection_content(self, collection_id):
        start = 0
        items = []
        while True:
            payload = self.call('GetCollectionContent', {
                'collectionId': collection_id, 'sortIndex': 'DATE', 'sortOrder': 'DESCENDING',
                'startIndex': start, 'batchSize': PAGE_SIZE, 'contentType': 'ALL',
                'itemStatusList': ['Active'], 'showHiddenContent': True, 'showSharedContent': True})
            rows = payload.get('items')
            if not isinstance(rows, list):
                raise AccountError('收藏夹没有返回有效成员。')
            items.extend(rows)
            if not payload.get('hasMoreItems'):
                return {'member_count': payload['numberOfItems'], 'items': items}
            start += PAGE_SIZE
            if start >= payload['numberOfItems']:
                return {'member_count': payload['numberOfItems'], 'items': items}

    def remove_personal_document_labels(self, document_id, collection_ids):
        if collection_ids:
            self.call('RemoveContentsFromCollection', {'contentMap': [{
                'asin': document_id, 'category': 'KindlePDoc', 'collectionId': collection_ids}]}, collection=True)

    def delete_personal_documents(self, document_ids):
        return self.call('DeleteContent', {'asinDetails': {
            document_id: {'category': 'KindlePDoc'} for document_id in document_ids}}, collection=True)
