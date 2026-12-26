"""An offline bookshelf. User data appears in escaped text and attributes only."""
from pathlib import Path

from kindletool.library.coverage import identity
from kindletool.library.update_view import STATES
from kindletool.tasks.view import STATES as TASK_STATES, link, text

STATUS = {**STATES, 'document': '本地文档', 'paused': '已停查', 'unchecked': '未查新', 'stale': '待复查'}
QUEUE = {'waiting_for_source': '等素材', 'ready_local': '已在电脑准备', 'ready': '待传书',
         'needs_match': '需定位书名', 'waiting_for_device': '等设备', 'queued': '待处理',
         'waiting_for_download_removal': '待核对设备移除'}


def size(value):
    if value >= 2**30:
        return f'{value / 2**30:.2f} GiB'
    return f'{value / 2**20:.1f} MiB'


def display(data, details):
    if 'counts' not in data:
        print(data['error']['code'], data['reply'])
        return
    n = data['counts']
    print(f"本机 {n['series']} 套 · {n['files']} 个文件 · {size(n['bytes'])}"
          f"　未完成任务 {n['pending_tasks']}　队列 {n['queue']}")
    print('　'.join(f'{STATUS[k]} {v}' for k, v in n['updates'].items()))
    for row in data['series']:
        update = row['update']
        if details or update['state'] in ('updates', 'gaps'):
            print(row['title'], STATUS[update['state']], update.get('note', ''))
            for book in row['books']:
                print('  ', _label(book), book['file'])
            for page in row['reading_pages']:
                print('  ↗', page['path'])
    for task in data['tasks']:
        print('→', task['title'], task.get('code') or task['state'], task['job'])
    if data['warnings']:
        print(f"有 {len(data['warnings'])} 项需检查，见 {data['manifest']}")
    print(data['report'])


def _label(book):
    number = book['number']
    prefix = f"第 {str(number).removesuffix('.0')} 册 · " if number is not None else ''
    return prefix + book['title'] + ' · EPUB'


def _card(row):
    update = row['update']
    status = update['state']
    chapter = row['local'].get('chapter')
    volume = row['local'].get('volume')
    ends = ' · '.join(s for s in [f'第 {volume} 卷' if volume else '', f'第 {chapter} 话' if chapter else ''] if s)
    if row['inferred']:
        ends += '（含文件名推算）'
    pdf = any(s.lower().endswith('.pdf') for s in row['files'])
    modes = ['all', status]
    if any(p.lower().endswith('.epub') for p in row['files']):
        modes.append('epub')
    if status == 'document':
        ends = '已保存到本机'
    elif any(book['document'] for book in row['books']):
        modes.append('document')
    if pdf:
        modes.append('pdf')
    if status in ('updates', 'gaps'):
        modes.append('add')
    if status in ('stale', 'failed', 'unmatched', 'behind', 'unchecked'):
        modes.append('review')
    editions = ''.join(link(page['path'], '阅读目录 · ' + page['title']) for page in row['reading_pages'])
    labels = {book['file']: _label(book) for book in row['books']}
    book_links = ''.join(link(p, labels.get(p, Path(p).name)) for p in row['files'])
    if not ends and labels:
        ends = f'本机有 {len(labels)} 册 EPUB'
    search = ' '.join([row['title'], identity(row['title']), str(update.get('source_title', '')),
                       *(Path(p).name for p in row['files']), *labels.values(),
                       *(identity(book['title']) for book in row['books'])])
    note = update.get('note')
    detail = f'<p>{text(note)}</p>' if note and note != '—' else ''
    stamp = update.get('checked_at', '')[:10]
    return f"""<article data-modes="{' '.join(modes)}" data-name="{text(search)}">
<div class="status"><strong>{STATUS[status]}</strong><small>{text(stamp)}</small></div>
<h3>{text(row['title'])}</h3><small>{text(ends or '卷话待核对')}</small>{detail}
<div class="editions">{editions}</div>
<details><summary>{len(row['files'])} 个本机文件 · {size(row['bytes'])}</summary>{book_links}</details></article>"""


def _pending(data):
    rows = []
    for task in data['tasks']:
        state = TASK_STATES.get(task['state'], task['state'])
        title = link(task['report'], task['title']) if task.get('report') else text(task['title'])
        action = task.get('next_action') or {}
        rows.append(f'<li>{title}　{text(state)}　{text(task.get("code") or "")} '
                    f'{text(action.get("message", ""))}</li>')
    for row in data['queue']:
        kind = '想读' if row['kind'] == 'want' else '归档'
        status = ('本机已有同名 EPUB，请核对版本' if row.get('local_candidate')
                  else QUEUE.get(row['status'], row['status']))
        limit = ' · 仅本机' if row['local_only'] else ''
        rows.append(f'<li>{text(row["title"])}　{kind} · {text(status)}{limit}</li>')
    if data['warnings']:
        rows.append(f'<li>有 {len(data["warnings"])} 项记录需要检查，详见本机 JSON 中的 warnings。</li>')
    return '<aside><h2>任务与阅读队列</h2><ul>' + ''.join(rows) + '</ul></aside>' if rows else ''


def render(data):
    n = data['counts']
    label = '本机书架' + (' / ' + data['title'] if data['title'] else '')
    catalog = data.get('catalogue')
    all_books = link(catalog['report'], f"查看全部版本 · {catalog['files']} 个文件") if catalog else ''
    stamp = data['generated_at'][:16].replace('T', ' ')
    cards = ''.join(_card(row) for row in data['series'])
    hint = ('没有匹配的系列。' if data['title'] else '还没有已登记的本机书籍。将制作任务放在 reading/jobs 下，完成后重新生成书架。')
    if not cards:
        cards = '<p>' + hint + '</p>'
    return HEADER + f"""<header><small>KINDLE SCRIBE　/　{stamp}</small><h1>{text(label)}</h1>
<p>{n['series']} 套　·　PDF {n['pdf']} 册　·　原生分册 {n['native']} 本　·　EPUB {n.get('epub', 0)} 本　·　{size(n['bytes'])}</p>{all_books}</header>
{_pending(data)}<p class="hint">书架显示本机文件和最近一次手动查询。待复查表示本机范围、绑定或记录版本有变化。查新日期见各书。</p>
<div id="controls" hidden><input id="query" type="search" placeholder="搜索书名或译名" aria-label="搜索书名或译名">
<select id="scope" aria-label="筛选书籍"><option value="all">全部系列</option><option value="pdf">电脑 PDF</option>
<option value="epub">EPUB</option><option value="document">本地文档</option>
<option value="add">可补卷话</option><option value="review">待核对或复查</option>
<option value="paused">已停查</option></select><output aria-live="polite"></output></div>
<section>{cards}</section><footer>{link(data['manifest'], '本机 JSON')}　·　仅供本机使用，含个人书目和路径。</footer>""" + FOOTER


HEADER = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>本机书架 · Kindle Scribe</title><style>
*{box-sizing:border-box}body{background:#f4f5ef;color:#173630;margin:auto;max-width:1140px;
padding:32px 4%;font:16px/1.6 'Segoe UI','Microsoft YaHei',sans-serif;overflow-wrap:anywhere}
header{border-top:4px solid #076d5c;padding:20px 0 4px}h1{font-size:clamp(27px,4vw,40px);margin:4px 0;line-height:1.3}
h2,h3{font-size:19px;line-height:1.4;margin:9px 0}p{margin:6px 0}ul{margin:0;padding-left:20px}
small,footer,output,.hint{font-size:14px;color:#48625c}a,summary{color:#005b4e}
#controls,.status{display:flex;gap:12px;align-items:center;flex-wrap:wrap}.status{justify-content:space-between}
#controls{margin:20px 0}input,select{font:inherit;color:inherit;background:white;border:1px solid #74978a;
border-radius:10px;padding:9px 14px;max-width:100%}input{flex:1;min-width:min(220px,100%)}
section{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(290px,100%),1fr));gap:15px;align-items:start}
article,aside{background:white;border:1px solid #dee6dd;border-radius:15px;padding:19px}aside{margin:16px 0}
strong{font-size:14px;color:#47665c}article[data-modes~="add"] strong,article p{color:#9d4022}
article[data-modes~="add"]{border-top:3px solid #bd5d34}article a{display:block;padding:6px 0}
.editions a{margin:10px 0;background:#e5f3ec;padding:8px 12px;border-radius:7px;text-decoration:none}
.editions a:hover{text-decoration:underline}summary{cursor:pointer}details{border-top:1px solid #e6ebe1;
margin-top:13px;padding-top:10px;font-size:14px}footer{margin:24px 0} [hidden]{display:none!important}
</style></head><body><main>"""

FOOTER = """</main><script>
const controls=document.getElementById('controls'), field=document.getElementById('query'),
scope=document.getElementById('scope'), cards=Array.from(document.querySelectorAll('article'));
function key(value){return value.normalize('NFKC').replace(/\\s/g,'').toLowerCase()}
function show(){
  const term=key(field.value).replace(/^[《〈「『]+|[》〉」』]+$/g,'');
  let count=0;
  for(const card of cards){
    card.hidden=!key(card.dataset.name).includes(term)||!card.dataset.modes.split(' ').includes(scope.value);
    if(!card.hidden)count++;
  }
  document.querySelector('output').textContent=count?'显示 '+count+' 套':'没有匹配的系列';
}
controls.hidden=!cards.length;
field.addEventListener('input',show);scope.addEventListener('change',show);show();
</script></body></html>"""
