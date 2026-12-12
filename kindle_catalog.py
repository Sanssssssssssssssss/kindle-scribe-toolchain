"""Build a title catalog from a complete MTP inventory."""

from collections import defaultdict
import json
import locale
from pathlib import Path, PurePosixPath
import re
import unicodedata
from tempfile import NamedTemporaryFile


CLOUD_SUFFIX = re.compile(r'_([A-Z0-9]{10}|[A-Z0-9]{32})$')
NUMBERED = re.compile(r'^(?:第\s*)?(?:[話话卷冊册]\s*)?\d')


def natural_key(title):
    return [int(part) if part.isdecimal() else locale.strxfrm(part.casefold())
            for part in re.split(r'(\d+)', title)]


def comic_order_key(label):
    label = unicodedata.normalize('NFKC', label).strip()
    if any(word in label for word in ('番外', '特典', '附錄', '附录', '同人', '塗鴉', '涂鸦')):
        category = 2
    elif re.match(r'^(?:第\s*)?[卷巻冊册]\s*\d', label):
        category = 0
    elif re.match(r'^(?:第\s*)?(?:[話话]\s*)?\d', label):
        category = 1
    else:
        category = 2
    return category, natural_key(label)


def book_title(book):
    title = PurePosixPath(book['path']).stem
    cloud = CLOUD_SUFFIX.search(title) if book['area'] == 'downloads' else None
    return (title[:cloud.start()], cloud[1]) if cloud else (title, None)


def write_catalog(raw, directory):
    inventory = json.loads(raw)
    if inventory['book_count'] != len(inventory['books']):
        raise ValueError('盘点不完整，请运行 device inventory --limit 0。')

    locale.setlocale(locale.LC_COLLATE, 'zh-CN')
    groups = defaultdict(list)
    standalone = []
    dictionaries = []
    for book in inventory['books']:
        title, amazon_id = book_title(book)
        entry = {'title': title, 'path': book['path'], 'bytes': book['bytes']}
        if amazon_id:
            entry['amazon_id'] = amazon_id
        if book['area'] == 'dictionaries' or ('oxford' in title.casefold() and 'dictionary' in title.casefold()):
            dictionaries.append(entry)
        else:
            prefix, delimiter, suffix = title.partition(' - ')
            if delimiter and prefix and suffix:
                groups[prefix].append((suffix, entry))
            else:
                standalone.append(entry)

    series = {}
    for name, rows in groups.items():
        if len(rows) > 1 and any(NUMBERED.match(suffix) for suffix, _ in rows):
            rows.sort(key=lambda row: comic_order_key(row[0]))
            series[name] = [entry for _, entry in rows]
        else:
            standalone.extend(entry for _, entry in rows)
    series = dict(sorted(series.items(), key=lambda pair: natural_key(pair[0])))
    standalone.sort(key=lambda book: natural_key(book['title']))
    dictionaries.sort(key=lambda book: natural_key(book['title']))
    arranged = sum(map(len, series.values()))
    catalog = {'device': inventory['device'], 'entries': inventory['book_count'],
               'collections': series, 'standalone': standalone, 'dictionaries': dictionaries}

    lines = ['# Kindle Scribe 书库目录', '',
             f'按 USB 盘点的文件名整理。{arranged} 项归入 {len(series)} 个同名系列，'
             f'另有 {len(standalone)} 项单本与 {len(dictionaries)} 项词典。', '',
             '系列按书名排列，每个系列内按卷号和话号排列。页内目录保存在电脑上。', '', '## 系列']
    for name, rows in series.items():
        lines.extend(('', f'### {name}（{len(rows)} 项）', ''))
        lines.extend(f'{number}. {book["title"]}' for number, book in enumerate(rows, 1))
    for label, rows in (('单本', standalone), ('词典', dictionaries)):
        if rows:
            lines.extend(('', f'## {label}', ''))
            lines.extend(f'{number}. {book["title"]}' for number, book in enumerate(rows, 1))

    directory.mkdir(exist_ok=True)
    for name, contents in (('按书名整理.md', '\n'.join(lines) + '\n'),
                           ('collections.json', json.dumps(catalog, ensure_ascii=False, indent=2) + '\n')):
        with NamedTemporaryFile(mode='w', dir=directory, encoding='utf-8', delete=False) as stream:
            staging = Path(stream.name)
            stream.write(contents)
        staging.replace(directory / name)
    return directory / '按书名整理.md'
