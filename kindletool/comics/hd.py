"""Remove a redundant KindleGen HD container only when every source JPEG survives."""
from collections import Counter
from hashlib import sha256
import mmap
from pathlib import Path
import struct
import sys
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from kindletool.comics.direction import inspect
from kindletool.paths import TOOLS


def require(condition, message):
    if not condition:
        raise ValueError('Unsupported KindleGen HD layout: ' + message)


def jpeg_id(data):
    data = data.rstrip(b'\0')
    require(data.startswith(b'\xff\xd8') and data.endswith(b'\xff\xd9'), 'invalid JPEG')
    return sha256(data).digest()


def compact_hd(package, limit):
    """Preserve resource indexes, putting CRES originals in their ordinary image slots."""
    sys.path.insert(0, str(TOOLS / 'kcc-13.0.4'))
    from kindlecomicconverter.dualmetafix import del_exth

    package = Path(package)
    book = package.with_suffix('.mobi')
    size = book.stat().st_size
    if size <= limit:
        return None
    before = inspect(book)
    headers = before['headers']
    require(len(headers) == 2 and len(headers[0].get(536, [])) == 1 and 536 not in headers[1],
            'expected a single HD container. Reduce --max-pages or split the input chapter')
    offsets = before['record_offsets'] + [size]
    require(all(a < b for a, b in zip(offsets, offsets[1:])), 'record offsets')
    with ZipFile(package) as z:
        images = [k for k in z.namelist() if k.startswith('OEBPS/') and '/Images/' in k]
        require(images and all(k.lower().endswith(('.jpg', '.jpeg')) for k in images), 'non-JPEG images')
        wanted = Counter(jpeg_id(z.read(k)) for k in images)
    with NamedTemporaryFile(dir=book.parent, suffix='.mobi', delete=False) as stream:
        output = Path(stream.name)
    try:
        with book.open('rb') as src, mmap.mmap(src.fileno(), 0, access=mmap.ACCESS_READ) as data:
            def record(i):
                return data[offsets[i]:offsets[i + 1]]

            def tag(i):
                return data[offsets[i]:offsets[i] + 4]

            count = len(offsets) - 1
            starts = [i for i in range(count) if tag(i) == b'CONT' and record(i) != b'CONTBOUNDARY']
            require(len(starts) == 1, 'container count')
            start = starts[0]
            require(2 < start < count - 3 and record(start - 1) == b'BOUNDARY'
                    and record(count - 2) == b'CONTBOUNDARY' and record(count - 1) == b'\xe9\x8e\r\n'
                    and tag(count - 3) == b'kind' and tag(start - 2) in (b'DATP', b'FCIS'), 'boundaries')
            header = record(0)
            first = struct.unpack_from('>I', header, 108)[0]
            flags = struct.unpack_from('>I', header, 128)[0]
            require(flags == 0x4850 and 0 < first < start - 1, 'header flags')
            patched = bytearray(del_exth(header, 536))
            struct.pack_into('>I', patched, 128, flags & ~0x4000)
            replacements = {}
            for i in range(start + 1, count - 3):
                if record(i) == b'\xa0' * 4:
                    continue
                index = first + i - start - 1
                require(tag(i) == b'CRES' and index < start - 1 and tag(index)[:2] == b'\xff\xd8',
                        'image reference')
                replacements[index] = i
            require(replacements, 'empty HD container')
            # Drop the extra BOUNDARY and HD records. Preserve the trailing Palm EOF.
            head = bytearray(data[:78])
            struct.pack_into('>I', head, 68, 2 * start + 1)
            struct.pack_into('>H', head, 76, start)
            table = bytearray(8 * start + 2)
            with output.open('wb') as dst:
                dst.write(head)
                dst.write(table)
                for i in range(start):
                    uid = 2 * start if i == start - 1 else struct.unpack_from('>I', data, 82 + i * 8)[0]
                    struct.pack_into('>II', table, i * 8, dst.tell(), uid)
                    if i == 0:
                        raw = patched
                    elif i == start - 1:
                        raw = record(count - 1)
                    elif i in replacements:
                        raw = record(replacements[i])[12:]
                    else:
                        raw = record(i)
                    if raw[:2] == b'\xff\xd8':
                        wanted[jpeg_id(raw)] -= 1
                    dst.write(raw)
                dst.seek(78)
                dst.write(table)
        require(not +wanted, 'a source JPEG would be lost')
        after = inspect(output)
        require(after['id'] == before['id'] and after['directions'] == before['directions']
                and len(after['record_offsets']) == start, 'document identity or direction')
        for old, new in zip(headers, after['headers'], strict=True):
            expected = {k: [v['value'] for v in items] for k, items in old.items() if k != 536}
            require(expected == {k: [v['value'] for v in items] for k, items in new.items()}, 'metadata')
        if output.stat().st_size > limit:
            raise ValueError('Book still exceeds the requested limit. Split this chapter or lower --max-pages.')
        output.replace(book)
        return {'before_bytes': size, 'bytes': book.stat().st_size,
                'restored_images': len(replacements), 'verified_jpegs': len(images)}
    finally:
        output.unlink(missing_ok=True)
