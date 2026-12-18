"""Read artifacts and receipts without contacting a device or an account."""
from pathlib import Path

from kindletool.comics.bundles import read_json
from kindletool.comics.direction import inspect
from kindletool.comics.workflow import (IMAGES, check_inputs, checked_build, checked_install,
                                        read_profile)


def native_books(job, profile):
    finish = read_json(job / 'build-complete.json')
    if not finish.get('results_sha256') or finish.get('source_hash') != profile['source_hash']:
        raise ValueError('The completion receipt is not bound to this plan.')
    books = checked_build(job, profile, verify_files=True)
    offset = 0
    for book in books:
        count = len(book['source_books'])
        chapters = profile['chapters'][offset:offset+count]
        offset += count
        path = Path(book['file'])
        metadata = inspect(path)
        if (not count or book['native_chapters'] != [c['label'] for c in chapters]
                or book['authors'] != profile['authors'] or not book.get('cover_sha256')
                or metadata['id'] != book['id'] or set(metadata['directions']) != {profile['direction']}
                or path.stat().st_size != book['bytes'] or book['bytes'] > profile['max_bytes']
                or not 0 < book['pages'] <= profile['max_pages']):
            raise ValueError('Native metadata, scope or budget differs from the plan.')
        if (all(Path(c['files'][0]['file']).suffix.lower() in IMAGES for c in chapters)
                and book['pages'] != sum(len(c['files']) for c in chapters)):
            raise ValueError('Native page count differs from the original images.')
    return books


def tag_evidence(job, books):
    complete = read_json(job / 'tags-complete.json')
    results = read_json(job / 'tag-results.json')
    assignment = read_json(job / 'local-tag-plan.json')
    plan = assignment['groups']
    expected = {b['id'] for b in books}
    registry = assignment['books']
    if (len(registry) != len(books) or {b['id']: b['sha256'] for b in registry}
            != {b['id']: b['sha256'] for b in books}):
        raise ValueError('Tag assignments refer to a different build.')
    for book in registry:
        if set(book['collection_ids']) != {key for key, ids in plan.items() if book['id'] in ids}:
            raise ValueError('The series tag assignment changed.')
    if (complete.get('state') != 'account_associations_verified' or complete['books'] != len(books)
            or len(results) != len(plan) or complete['collections'] != len(plan)
            or {r['collection_id'] for r in results} != set(plan)
            or {doc for members in plan.values() for doc in members} != expected):
        raise ValueError('The account receipt does not cover these books.')
    for row in results:
        ids = row['document_ids']
        if (not row['account_associations_verified'] or len(ids) != len(set(ids))
                or set(ids) != set(plan[row['collection_id']])
                or row['account_member_count'] < len(set(ids))):
            raise ValueError('Incomplete tag evidence.')


def verify(job, target):
    job = Path(job)
    profile = read_profile(job)
    legacy_order = check_inputs(profile, legacy_readback=target == 'native')
    if target == 'pdf':
        from kindletool.comics.desktop import verify_pdf
        books = verify_pdf(job, profile)
    else:
        books = native_books(job, profile)
    if target in ('usb', 'tags'):
        checked_install(job)
    if target == 'tags':
        tag_evidence(job, books)
    return {'schema_version': 1, 'state': 'passed', 'target': target,
            'legacy_page_order_unverified': legacy_order,
            'source_hash': profile['source_hash'], 'series': profile['series'],
            'chapters': len(profile['chapters']), 'pages': sum(b['pages'] for b in books),
            'books': [{k: b[k] for k in ('title', 'file', 'sha256', 'pages')} for b in books],
            'usb_receipts_checked': target in ('usb', 'tags'), 'account_receipts_checked': target == 'tags',
            'device_ui_verified': False, 'live_device_accessed': False, 'live_account_accessed': False}
