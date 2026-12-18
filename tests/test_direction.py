"""Direction changes must preserve the original file and all native page bytes."""

from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from kindletool.comics.direction import digest, inspect, patch


IDENTITY = b'11111111-1111-4111-8111-111111111111'


def sample(mode=b'horizontal-rl'):
    def header(version):
        data = bytearray(512)
        data[16:20] = b'MOBI'
        struct.pack_into('>I', data, 20, 264)
        struct.pack_into('>I', data, 36, version)
        fields = [(113, IDENTITY), (501, b'PDOC'), (123, b'comic'),
                  (525, mode), (527, b'rtl')]
        if version == 6:
            fields.append((121, struct.pack('>I', 1)))
        records = b''.join(struct.pack('>II', key, len(value) + 8) + value for key, value in fields)
        metadata = b'EXTH' + struct.pack('>II', len(records) + 12, len(fields)) + records
        data[280:280 + len(metadata)] = metadata
        return bytes(data)
    table_end = 78 + 3 * 8
    pdb = bytearray(table_end)
    struct.pack_into('>H', pdb, 76, 3)
    for index in range(3):
        struct.pack_into('>I', pdb, 78 + index * 8, table_end + 512 * index)
    return bytes(pdb) + header(6) + header(8) + b'Unchanged image and page resources.' * 10


class DirectionTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'original.mobi'
        self.target = self.root / 'updated.mobi'
        self.original = sample()
        self.source.write_bytes(self.original)

    def test_only_direction_changes_and_original_is_retained(self):
        result = patch(self.source, self.target, 'ltr', digest(self.source))
        self.assertEqual(self.source.read_bytes(), self.original)
        body_offset = 78 + 3 * 8 + 2 * 512
        self.assertEqual(self.target.read_bytes()[body_offset:], self.original[body_offset:])
        metadata = inspect(self.target)
        self.assertEqual(metadata['id'], IDENTITY.decode())
        self.assertEqual(metadata['directions'], ['ltr', 'ltr'])
        self.assertEqual(self.target.stat().st_size, len(self.original))
        self.assertTrue(result['content_outside_direction_fields_unchanged'])

    def test_changed_source_is_rejected_before_output(self):
        with self.assertRaisesRegex(ValueError, 'checksum changed'):
            patch(self.source, self.target, 'ltr', '0' * 64)
        self.assertFalse(self.target.exists())

    def test_existing_output_is_never_overwritten(self):
        self.target.write_bytes(b'Preserve this file.')
        with self.assertRaisesRegex(ValueError, 'new output'):
            patch(self.source, self.target, 'ltr', digest(self.source))
        self.assertEqual(self.target.read_bytes(), b'Preserve this file.')

    def test_unsupported_metadata_is_rejected_before_output(self):
        self.source.write_bytes(sample(b'vertical-rl'))
        with self.assertRaisesRegex(ValueError, 'Unsupported'):
            patch(self.source, self.target, 'ltr', digest(self.source))
        self.assertFalse(self.target.exists())
