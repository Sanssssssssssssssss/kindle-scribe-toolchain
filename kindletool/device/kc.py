"""Plan, submit and verify Kindle collection jobs using the KC++ protocol."""

import argparse
from collections import defaultdict
from contextlib import contextmanager, redirect_stdout
from hashlib import sha256
import json
import msvcrt
from pathlib import Path, PurePosixPath
from subprocess import TimeoutExpired
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile


CODE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE_ROOT))
from kindletool.paths import ROOT, TOOLS
KC = TOOLS / 'kc-ivy'
if not (KC / 'plugin' / 'protocol.py').is_file():
    raise SystemExit('本机缺少 KC++ 1.0.30 源码，请参照 docs/kindle-kc.md 恢复依赖。')
sys.path[:0] = [str(KC), str(CODE_ROOT)]

from plugin.install import FILES, VERSION
from plugin.ledger import validate_receipt
from plugin.mtp import MTPStore, install_mtp, mtp_launchers
from plugin.planner import Catalog, intent, plan, request
from plugin.probe import prepare_probe
from plugin.protocol import Invalid, canonical, digest, validate
from plugin.transport import read

from kindletool.device.mtp import DeviceError, WindowsMTP
from kindletool.device.kc_link import NativeKindle, SSHKindle


EDIT = 'KC执行收藏夹任务-MTP.sh'
REFRESH = 'KC刷新收藏夹-MTP.sh'
PROBE = 'KC验证编辑能力-MTP.sh'


class Store(MTPStore):
    def snapshot(self, scan_new=False):
        # This workflow only uses IDs already indexed by the Kindle.
        return super().snapshot(scan_new=False)

    def transfer_record(self):
        return ROOT / 'reading' / 'kc-transfers' / (digest(self.device) + '.json')


def store_for(driver, expected=None):
    return Store(manager_for(driver), expected)


def manager_for(driver):
    return SimpleNamespace(is_device_present=True, connected_device=driver)


@contextmanager
def connected_driver(args):
    with (ROOT / '.device.lock').open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        if getattr(args, 'ssh', None):
            yield SSHKindle(args.ssh, args.ssh_config)
            return
        device = NativeKindle(None)
        device.startup()
        try:
            if device.wpd_error:
                raise ValueError(str(device.wpd_error))
            matches = [entry for entry in device.wpd.enumerate_devices() if 'vid_1949' in entry.casefold()]
            if len(matches) != 1:
                raise ValueError(f'USB 检测到 {len(matches)} 台 Kindle，请连接一台并启用文件传输。')
            WindowsMTP.open(device, matches[0], None)
            yield device
        finally:
            device.shutdown()


def inventory_path(book):
    location = book.get('location') or ''
    if not location.startswith('/mnt/us/documents/'):
        return None
    path = PurePosixPath(location)
    if '..' in path.parts:
        return None
    return path.relative_to('/mnt/us').as_posix()


def unclassified(snapshot, mount=None):
    catalog = Catalog(snapshot)
    books = []
    for book in snapshot['books']:
        path = inventory_path(book)
        if book['collection_count'] != 0 or catalog.book_collections[book['uuid']]:
            continue
        present = None if mount is None else bool(path and (mount / path).is_file())
        books.append({'uuid': book['uuid'], 'title': book['title'], 'path': path, 'local_file': present})
    return books


def series_plan(snapshot, inventory, mount=None, assignments=()):
    source = defaultdict(set)
    for name, books in inventory['collections'].items():
        for book in books:
            source[book['path']].add(name)
    candidates = {book['uuid']: book for book in unclassified(snapshot, mount)}
    grouped = defaultdict(list)
    unknown = []
    if assignments:
        used = set()
        for book_id, name in assignments:
            if book_id not in candidates or book_id in used or not name.strip():
                raise Invalid('指定的书需要存在于当前未归类清单，每个 UUID 只填一次。')
            grouped[name.strip()].append(candidates[book_id])
            used.add(book_id)
    else:
        for book in candidates.values():
            matches = source.get(book['path'], set())
            if len(matches) == 1 and book['local_file'] is not False:
                grouped[next(iter(matches))].append(book)
            else:
                unknown.append(book)

    shelves = defaultdict(list)
    for collection in snapshot['collections']:
        shelves[collection['name'].casefold()].append(collection['uuid'])
    operations, scope, ambiguous = [], [], []
    planned_series = {}
    for name, books in grouped.items():
        matches = shelves[name.casefold()]
        if len(matches) > 1:
            ambiguous.append(name)
            continue
        if matches:
            collection = matches[0]
            scope.append(collection)
        else:
            collection = str(uuid4())
            operations.append(intent('create_collection', collection, {'name': name}))
        operations.append(intent('add_members', collection, {'members': [book['uuid'] for book in books]}))
        planned_series[name] = len(books)
    preview = plan(snapshot, operations, scope, library_for(snapshot))
    report = {'snapshot_id': snapshot['snapshot_id'], 'series': planned_series,
              'unmatched': unknown, 'ambiguous_collections': ambiguous, 'blockers': preview.data['blockers'],
              'operations': len(preview.data['operations'])}
    return preview, report


def library_for(snapshot):
    return snapshot['mapping']['calibre_library_uuid'] or 'kindletool-series'


def resources():
    return {'runtime/' + name: (KC / 'device' / name).read_bytes().replace(b'\r\n', b'\n')
            if name.endswith(('.sh', '.sql')) else (KC / 'device' / name).read_bytes() for name in FILES}


def make_bundle(output):
    files = resources()
    with ZipFile(output, 'x', ZIP_DEFLATED) as bundle:
        for name, payload in files.items():
            bundle.writestr(f'kc-sync/runtime/{VERSION}/{name.split("/")[-1]}', payload)
        for name, payload in mtp_launchers(files).items():
            bundle.writestr(name, payload)
        bundle.write(KC / 'LICENSE', 'KC-ivy-LICENSE.txt')
    return {'bundle': str(output.resolve()), 'runtime': VERSION, 'upstream': 'kc-ivy 1.0.30'}


def launcher(driver, name):
    path = PurePosixPath('documents', name)
    with driver.get_mtp_file_by_name(None, *path.parts) as stream:
        installed = stream.read()
    if installed != mtp_launchers(resources())[str(path)]:
        raise Invalid('设备端入口与当前 KC 运行包不一致，请核对已授权的 KC 安装。')
    return path


def receipt(store, task_id):
    job_id = str(UUID(task_id))
    task = store.path(f'inbox/{job_id}.json')
    result = store.path(f'results/{job_id}.json')
    if result.is_file():
        job = read(task)
        if job['device'] != store.device or job['job_id'] != job_id:
            raise Invalid('回执和当前设备任务不匹配。')
        states = validate_receipt(job, read(result))
        counts = dict.fromkeys(('confirmed', 'pending', 'conflict', 'failed', 'not_run'), 0)
        for row in states.values():
            counts[row['status']] += 1
        state = 'confirmed' if counts['confirmed'] == len(states) else 'needs_attention'
        return {'job_id': job_id, 'state': state, 'receipt': counts, 'operations': list(states.values())}
    staged = store.path(f'mtp-inbox/{job_id}.json')
    marker = store.path(f'mtp-inbox/{job_id}.ready')
    state = 'not_found'
    if task.exists():
        state = 'queued'
    elif staged.exists() or marker.exists():
        state = 'transfer_incomplete'
        if staged.is_file() and marker.is_file():
            expected = sha256(staged.read_bytes()).hexdigest().encode('ascii')
            if marker.read_bytes() in (expected + b' edit\n', expected + b' probe\n'):
                state = 'staged'
    return {'job_id': job_id, 'state': state}


def submit(args, store, job, probe=False):
    driver = store.fs.driver
    entry = launcher(driver, PROBE if probe else EDIT) if args.run else None
    marker = store.send_probe(job) if probe else store.send(job)
    result = {'job_id': job['job_id'], 'staging_path': marker,
              'state': 'staged' if marker.endswith('.ready') else 'queued'}
    if entry is None:
        result['device_entry'] = PROBE if probe else EDIT
        return result
    try:
        # Only these upstream launchers are accepted; never pass a caller's command to SSH.
        driver.remote(f"sh '{entry}'", timeout=180)
    except (OSError, TimeoutExpired, Invalid) as error:
        result['execution_error'] = str(error)
    try:
        fresh = store_for(SSHKindle(args.ssh, args.ssh_config), store.device)
        result.update(receipt(fresh, job['job_id']))
    except (OSError, TimeoutExpired, Invalid) as error:
        result['receipt_error'] = str(error)
    return result


def main():
    parser = argparse.ArgumentParser(prog='kindle.py kc', description='管理 Kindle 原生收藏夹')
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('bundle', help='在电脑上生成社区 KC 运行包').add_argument('output', type=Path)
    commands.add_parser('install', help='通过 USB 把 KC 运行文件放到有授权启动器的 Kindle')
    for name, help_text in (('status', '读取 KC 快照和未归类条目'), ('plan', '预览按系列添加标签'),
                            ('queue', '向设备提交已预览的任务'), ('result', '校验设备原生回执'),
                            ('probe', '提交社区提供的设备能力测试'), ('refresh', '通过 SSH 运行已安装的刷新入口')):
        command = commands.add_parser(name, help=help_text)
        command.add_argument('--ssh', metavar='HOST', help='已配置、已信任的 Kindle SSH 主机')
        command.add_argument('--ssh-config', type=Path, help='使用单独的 OpenSSH 配置文件')
        if name == 'plan':
            command.add_argument('--snapshot', type=Path, help='用已有的 KC 导出快照离线预览')
            command.add_argument('--catalog', type=Path, default=ROOT / 'catalog' / 'collections.json')
            command.add_argument('--out', type=Path, help='保存可提交的任务 JSON')
            command.add_argument('--assign', nargs=2, action='append', default=[], metavar=('UUID', '收藏夹'),
                                 help='只处理指定 UUID 和收藏夹，可重复指定多本书')
        if name in ('queue', 'probe'):
            command.add_argument('request' if name == 'queue' else 'book', type=Path if name == 'queue' else str)
            command.add_argument('--run', action='store_true', help='提交后通过 SSH 执行设备端入口')
        if name == 'result':
            command.add_argument('job_id')
    args = parser.parse_args()
    ssh = getattr(args, 'ssh', None)

    def preview(snapshot, mount=None):
        planned, report = series_plan(snapshot, read(args.catalog), mount, args.assign)
        if args.out and planned.ready and planned.data['operations']:
            job = request(planned, snapshot, planned.data['inputs_digest'])
            with args.out.open('xb') as stream:
                stream.write(canonical(job))
            report.update(job_id=job['job_id'], request_file=str(args.out.resolve()))
        return report

    try:
        with redirect_stdout(sys.stderr):
            if args.action == 'bundle':
                output = make_bundle(args.output)
            elif getattr(args, 'ssh_config', None) and not ssh:
                raise ValueError('--ssh-config 需要同时指定 --ssh。')
            elif args.action == 'plan' and args.snapshot:
                if args.ssh:
                    raise ValueError('离线快照和 SSH 只能选一个。')
                output = preview(validate(read(args.snapshot)))
            elif (args.action == 'refresh' or getattr(args, 'run', False)) and not ssh:
                raise ValueError('远程运行桌面命令需要已授权的 Kindle SSH。USB 可提交任务。')
            else:
                with connected_driver(args) as driver:
                    if args.action == 'install':
                        output = {'message': install_mtp(manager_for(driver), resources())}
                    elif args.action == 'refresh':
                        output = refresh(args, driver)
                    else:
                        output = run_on_device(args, store_for(driver), preview)
        print(json.dumps(output, ensure_ascii=False, indent=2))
        if getattr(args, 'run', False):
            return 0 if output.get('state') == 'confirmed' else 1
        return 0
    except (DeviceError, OSError, ValueError, TimeoutExpired) as error:
        parser.exit(1, str(error) + '\n')


def refresh(args, driver):
    entry = launcher(driver, REFRESH)
    try:
        with driver.get_mtp_file_by_name(None, 'kc-sync', 'snapshots', 'latest.json') as stream:
            before = stream.read()
    except FileNotFoundError:
        before = None
    driver.remote(f"sh '{entry}'", timeout=180)
    store = store_for(SSHKindle(args.ssh, args.ssh_config))
    snapshot = store.snapshot()
    if before == store.path('snapshots/latest.json').read_bytes():
        raise Invalid('KC 没有发布新快照，请检查设备端刷新日志。')
    return {'snapshot_id': snapshot['snapshot_id']}


def run_on_device(args, store, preview):
    if args.action == 'status':
        snap = store.snapshot()
        return {'device': store.device, 'firmware': snap['firmware'],
                'snapshot_id': snap['snapshot_id'], 'indexed_books': len(snap['books']),
                'capabilities': snap['capabilities'], 'unclassified': unclassified(snap, store.mount)}
    if args.action == 'plan':
        return preview(store.snapshot(), store.mount)
    if args.action == 'queue':
        job = validate(read(args.request))
        if job['schema'] != 'kc-edit-request/v1' or any(
                item['kind'] not in ('create_collection', 'add_members') for item in job['operations']):
            raise Invalid('这里只接受原生收藏夹的新增标签任务。')
        return submit(args, store, job)
    if args.action == 'probe':
        snap = store.snapshot()
        if args.book not in {book['uuid'] for book in unclassified(snap, store.mount) if book['local_file']}:
            raise Invalid('请选择设备上确实存在、当前未归类的测试书 UUID。')
        return submit(args, store, prepare_probe(snap, args.book, library_for(snap)), probe=True)
    return receipt(store, args.job_id)


if __name__ == '__main__':
    raise SystemExit(main())
