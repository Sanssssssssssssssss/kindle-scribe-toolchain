"""Move library records while preserving reader identity and archive integrity."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from kindletool import paths
from kindletool.library import local_tags, registry
from kindletool.library.reading import ReadingQueue, content_hash


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(data, bytes):
        data = json.dumps(data, ensure_ascii=False).encode('utf-8')
    path.write_bytes(data)
    return data


class LibraryRelocation(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.old, self.new = base / 'old', base / '新书库'
        self.enterContext(patch.object(paths, 'ROOT', self.new))
        self.enterContext(patch.object(paths, 'LIBRARY_ROOTS', (self.old,)))
        self.reading = self.new / 'reading'
        self.state = self.reading / 'state.json'
        self.device = Mock(side_effect=AssertionError('unexpected reader access'))

    def queue(self):
        return ReadingQueue(self.new, self.reading, self.device, self.fail, self.fail)

    def test_local_request_reuses_copied_files_even_if_old_source_remains(self):
        source = Path('inbox') / '星港.pdf'
        staged = Path('reading/staged/job/星港.pdf')
        put(self.old / source, b'stale')
        put(self.new / source, b'current')
        put(self.new / staged, b'prepared')
        outside = self.old.parent / 'old-other/inbox/another.pdf'
        row = dict(title='星港', status='ready_local', delivery='local_only',
                   source_file=str(self.old / source), staged_file=str(self.old / staged),
                   source_candidates=[str(self.old / source), str(outside)],
                   source_sha256=content_hash(self.new / source), staged_sha256=content_hash(self.new / staged))
        original = put(self.state, dict(want=[row], finished=[]))
        queue = self.queue()
        self.assertEqual(self.state.read_bytes(), original)
        item = queue.state['want'][0]
        self.assertEqual(item['source_candidates'], [str(self.new / source), str(outside)])
        self.assertEqual(item['source_file'], str(self.new / source))
        self.assertEqual(item['staged_file'], str(self.new / staged))
        queue.deliver(item)
        self.assertEqual((item['status'], item['delivery']), ('ready_local', 'local_only'))
        self.device.assert_not_called()

    def test_moved_archive_matches_same_reader_book_and_rechecks_sidecar(self):
        device_path = 'documents/KindleTool/星港/01.mobi'
        backup = Path('recovery/20260101T000000-abc12345')
        current = self.new / backup
        book = put(current / 'book.mobi', b'book')
        notes = put(current / '1.dat', b'notes')
        entries = [dict(path=device_path, file='book.mobi', sha256=sha256(book).hexdigest()),
                   dict(path='documents/KindleTool/星港/01.sdr/data', file='1.dat',
                        sha256=sha256(notes).hexdigest())]
        proof = put(current / 'backup.json', dict(device='reader', files=entries))
        removed = dict(status='removed', path=device_path, backup_id=backup.name, backup=str(self.old / backup))
        original = put(self.state, dict(want=[], finished=[dict(device_id='reader', books=[removed])]))
        record = self.new / 'catalog/本地合订本标签.json'
        output = Path('ready/星港/合订整理/01.mobi')
        saved = put(record, dict(books=[dict(id='native', collection_ids=['shelf'], file=str(self.old / output),
                                             sha256=entries[0]['sha256'], archive=str(self.old / backup))]))
        restored = self.queue().state['finished'][0]['books'][0]
        self.assertEqual(restored, {**removed, 'backup': str(current)})
        data = registry.load(record)
        self.assertEqual(data['books'][0]['file'], str(self.new / output))
        self.assertEqual(data['books'][0]['archive'], str(current))
        self.assertEqual(local_tags.archived_books(self.new, data), {'native': str(current)})
        self.assertEqual((self.state.read_bytes(), record.read_bytes(), (current / 'backup.json').read_bytes()),
                         (original, saved, proof))
        put(current / '1.dat', b'corrupt')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            local_tags.archived_books(self.new, data)
        self.device.assert_not_called()
