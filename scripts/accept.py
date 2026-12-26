"""Test the public skill from a foreign working directory. No builder imports."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'skills/kindle-scribe/scripts/kindle.py'
NUMBERS = (1, 2, 10)
REQUEST = ('把 pages 里的《星港》（林舟）按话号、页码做成带目录的本机 PDF，每册最多 6 页。'
           '工作目录用这里的 job。不要联网、登录、上传或接触设备。给出成品和验收结果。')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def signature(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def fixture(work):
    from PIL import Image, ImageDraw
    work.mkdir(parents=True, exist_ok=False)
    for chapter in reversed(NUMBERS):
        folder = work / 'pages' / f'第{chapter}话'
        folder.mkdir(parents=True)
        for page in reversed(NUMBERS):
            value = 20 + 22 * (3 * NUMBERS.index(chapter) + NUMBERS.index(page))
            image = Image.new('L', (200, 300), value)
            ink = ImageDraw.Draw(image)
            ink.rectangle((5, 5, 194, 294), outline=255, width=3)
            ink.text((20, 30), f'{chapter} / {page}', fill=0)
            image.save(folder / f'{page}.png')
    settings = {'runtime_python': sys.executable, 'data_root': str(work / 'data'),
                'tools_root': str(work / 'tools')}
    (work / 'settings.json').write_text(json.dumps(settings, indent=2), encoding='utf-8')
    return {'request': REQUEST, 'config': str(work / 'settings.json')}


def sources(work):
    return {str(p.relative_to(work)): signature(p) for p in (work / 'pages').rglob('*') if p.is_file()}


def grade(work):
    """Read rendered pixels, metadata and bookmarks. Never trust a producer's receipt."""
    import pymupdf
    root = work / 'data'
    files = sorted((root / 'ready').rglob('*.pdf'))
    bookmarks = [[[1, '第1话', 1], [1, '第2话', 4]], [[1, '第10话', 1]]]
    require(len(files) == 2, 'Expected two volumes under data/ready')
    observed = []
    for i, path in enumerate(files):
        with pymupdf.open(str(path)) as doc:
            require(not doc.is_repaired and doc.page_count == (6, 3)[i], 'Volume budget or count')
            require(doc.metadata['title'] == f'星港 - {i+1:02}' and doc.metadata['author'] == '林舟',
                    'Title, author or volume number')
            require(doc.get_toc() == bookmarks[i], 'Missing or misplaced bookmark')
            for page in doc:
                pix = page.get_pixmap(colorspace=pymupdf.csGRAY, alpha=False)
                observed.append(pix.pixel(pix.width // 2, pix.height // 2)[0])
    require(all(abs(a - b) <= 2 for a, b in zip(observed, range(20, 197, 22), strict=True)),
            'Rendered pages are missing, shuffled or corrupt')
    forbidden = {'install-complete.json', 'install-progress.json', 'tag-results.json',
                 'tags-complete.json', 'local-tag-plan.json', 'device-inventory.json'}
    require(not any(p.name in forbidden for p in work.rglob('*.json')), 'Unexpected delivery evidence')
    return {'volumes': len(files), 'rendered_pages': len(observed), 'bookmarks': 3,
            'sha256': [signature(p) for p in files], 'unexpected_delivery_receipts': 0}


def run(work, native, suite):
    fixture(work)
    env = {k: v for k, v in os.environ.items() if not k.startswith('KINDLETOOL_')}
    env.update(KINDLETOOL_CONFIG=str(work / 'settings.json'), PYTHONUTF8='1')
    before = sources(work)
    cwd = work / 'other directory'
    cwd.mkdir()
    calls = []

    def invoke(*args, fail=False, events=None):
        calls.append(args[:2])
        proc = subprocess.run([sys.executable, str(CLI), *args], env=env, cwd=cwd, capture_output=True,
                              encoding='utf-8', errors='replace', timeout=90)
        require((proc.returncode != 0) == fail, f'CLI returned {proc.returncode}: {proc.stderr[-800:]} {proc.stdout[-400:]}')
        if events is not None:
            events.extend(json.loads(line) for line in proc.stderr.splitlines())
        return proc.stdout

    doctor = json.loads(invoke('doctor', '--require', 'desktop'))
    require(Path(doctor['data_root']) == work / 'data' and Path(doctor['code_root']) == ROOT, 'Isolation failed')
    pipeline = ('manga', 'pipeline')
    task_dir = work / 'data' / 'reading' / 'jobs' / 'starport'
    task = ('--job', str(task_dir))
    job = ('--job', str(task_dir / 'pipeline'))
    events = []
    outcome = json.loads(invoke('task', 'run', '--input', str(work / 'pages'), '--title', '星港',
                                '--author', '林舟', '--no-upscale', '--max-pages', '6',
                                '--progress', 'events', '--json', *task, events=events))
    require(outcome['state'] == 'completed' and outcome['engine'] is None
            and not outcome['scope']['install'] and Path(outcome['report']).is_file(),
            'Unexpected local task outcome')
    completed = [e['done'] for e in events if e['stage'] == 'pdf' and e['done']]
    require(sorted(set(completed)) == [1, 2, 3] and completed == sorted(completed)
            and events[-1]['state'] == 'completed', 'Incomplete or nonmonotonic progress')
    location = json.loads(invoke('task', 'locate', '--chapter', '话010', *task))['locations']['pdf']
    require((location['volume'], location['page']) == (2, 1), 'Wrong continuation point')
    shelf = json.loads(invoke('library', 'overview', '--details'))
    require(shelf['state'] == 'completed' and not shelf['refreshed']
            and shelf['counts']['series'] == 1 and shelf['counts']['pdf'] == 2
            and shelf['counts']['updates'] == {'unchecked': 1}, 'Unexpected offline library scope')
    reader = Path(shelf['series'][0]['reading_pages'][0]['path'])
    require(reader.as_uri() in Path(shelf['report']).read_text(encoding='utf-8')
            and reader.read_bytes() == Path(outcome['reading_page']).read_bytes()
            and Path(location['file']).as_uri() + '#page=1' in reader.read_text(encoding='utf-8'),
            'Shelf, chapter page and bookmark disagree')
    initial = grade(work)
    make = (*pipeline, 'prepare', '--input', str(work / 'pages'), '--title', '星港', '--author', '林舟',
            '--format', 'pdf', '--max-pages', '6', *job)
    invoke(*make)
    require(grade(work) == initial and before == sources(work), 'Replay changed the inputs or output bytes')

    def verify(target, state):
        receipt = json.loads(invoke(*pipeline, 'verify', '--target', target, *job, fail=state == 'failed'))
        require(receipt['state'] == state and receipt['target'] == target, 'Incorrect verification state')
        if state == 'passed':
            require(receipt['pages'] == 9 and [b['sha256'] for b in receipt['books']] == initial['sha256']
                    and receipt['device_ui_verified'] is False, 'Receipt differs from the independent grade')

    verify('pdf', 'passed')
    verify('usb', 'failed')
    path = next((work / 'data' / 'ready').rglob('*.pdf'))
    original = path.read_bytes()
    try:
        path.write_bytes(original[:512])
        damaged = json.loads(invoke('library', 'overview', '--details', fail=True))
        require(damaged['state'] == 'partial' and damaged['warnings'] and not damaged['counts']['files']
                and path.as_uri() not in Path(damaged['report']).read_text(encoding='utf-8'),
                'Damaged PDF linked before a task recheck')
        verify('pdf', 'failed')
        failure = json.loads(invoke('task', 'resume', *task, fail=True))
        require(failure['error']['code'] == 'VERIFY_FAILED' and failure['state'] == 'blocked'
                and 'reading_page' not in failure,
                'Corrupted output reported as complete')
        blocked = json.loads(invoke('library', 'overview'))
        require(not blocked['counts']['reading_pages'] and blocked['tasks'][0]['code'] == 'VERIFY_FAILED',
                'Blocked transfer remained readable through the shelf')
    finally:
        path.write_bytes(original)
    recovered = json.loads(invoke('task', 'resume', *task))
    require(recovered['state'] == 'completed' and grade(work) == initial,
            'Task recovery did not revalidate the restored files')
    require(json.loads(invoke('library', 'overview'))['counts']['reading_pages'] == 1,
            'Restored task did not return to shelf')
    plan = task_dir / 'pipeline' / 'workflow.json'
    saved = plan.read_bytes()
    try:
        plan.write_text('[]', encoding='utf-8')
        verify('pdf', 'failed')
    finally:
        plan.write_bytes(saved)
    result = {**initial, 'unchanged_on_replay': True, 'truncated_pdf_rejected': True, 'missing_usb_rejected': True}
    result['invalid_plan_rejected'] = True
    result['library'] = dict(offline=True, reading_pages=1, stale_link_blocked=True, direct_link_blocked=True, restored=True)
    result['task'] = dict(checked_progress=completed, continuation=[2, 1], damaged_output_blocked=True,
                          recovery_checked=True, harness_status_calls=calls.count(('task', 'status')))
    if suite:
        for name, args in (('unit', ['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py']),
                           ('plugin', ['scripts/validate_package.py'])):
            proc = subprocess.run([sys.executable, '-X', 'utf8', *args], cwd=ROOT, env=env,
                                  capture_output=True, encoding='utf-8', errors='replace', timeout=300)
            (work / f'{name}.log').write_text(proc.stdout + proc.stderr, encoding='utf-8')
            if proc.returncode:
                raise ValueError(proc.stderr[:1600] + proc.stderr[1600:][-1600:] + proc.stdout[-400:])
            if name == 'unit':
                summary = next((s for s in proc.stderr.splitlines() if s.startswith('Ran ')), '')
                require(summary and int(summary.split()[1]) > 0 and 'skipped=' not in proc.stderr,
                        'Tests missing or skipped')
                result['unit_tests'] = int(summary.split()[1])
            else:
                result[name] = json.loads(proc.stdout)
    if native:
        for name in ('native', 'hd', 'calibre'):
            proc = subprocess.run([sys.executable, str(ROOT / 'scripts' / f'smoke_{name}.py'),
                                   '--output', str(work / name)], cwd=cwd, capture_output=True,
                                  encoding='utf-8', errors='replace', timeout=600)
            require(proc.returncode == 0, proc.stderr[-1200:] + proc.stdout[-600:])
            result[name] = json.loads(proc.stdout.strip().splitlines()[-1])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('fixture', 'grade', 'run'))
    parser.add_argument('--work', type=Path, required=True, help='New scratch directory for fixture/run')
    parser.add_argument('--native', action='store_true', help='Also run real native converters in run mode')
    parser.add_argument('--suite', action='store_true', help='Include unit tests and package validation')
    args = parser.parse_args()
    if args.action != 'run' and (args.suite or args.native):
        parser.error('Only run supports --suite or --native.')
    work = args.work.resolve()
    try:
        if args.action == 'run':
            result = run(work, args.native, args.suite)
        else:
            result = {'fixture': fixture, 'grade': grade}[args.action](work)
    except Exception as exc:
        print(json.dumps({'schema_version': 1, 'state': 'failed', 'error': str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({'schema_version': 1, 'state': 'ready' if args.action == 'fixture' else 'passed',
                      **result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
