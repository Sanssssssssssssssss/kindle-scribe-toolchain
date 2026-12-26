"""Offline progress and PDF reading pages."""
from collections import defaultdict
from html import escape
from pathlib import Path
from uuid import uuid4

from kindletool.library.coverage import labels

STATES = {'completed': '✓ 已完成', 'planned': '◇ 已规划', 'running': '▶ 正在执行',
          'waiting_for_input': '！需要确认', 'waiting_for_device': '！需要设备',
          'retryable': '↻ 等待重试', 'blocked': '■ 已暂停', 'failed': '× 未完成'}
EDITION = {'pdf': '电脑 PDF', 'native': 'Scribe 分册', 'usb': 'USB 回读', 'tags': '标签回执'}


def text(value):
    return escape(str(value))


def link(path, name):
    return f'<a href="{text(Path(path).resolve().as_uri())}">{text(name)}</a>'


def write_html(path, page):
    temp = path.with_suffix('.' + uuid4().hex + '.tmp')
    temp.write_text(page, encoding='utf-8')
    temp.replace(path)


def reading_html(title, receipt, rows):
    chapters = defaultdict(list)
    for name, row in rows.items():
        unit, values = labels(name)
        numbers = ' '.join(sorted(values)) if unit == 'chapter' else ''
        href = Path(row['file']).as_uri() + '#page=' + str(row['page'])
        chapters[row['volume']].append(
            f'<a href="{text(href)}" data-chapters="{text(numbers)}">'
            f'<strong>{text(name)}</strong><small>第 {row["page"]} 页</small></a>')
    nav, sections = [], []
    for volume, entries in chapters.items():
        nav.append(f'<a href="#v{volume}">第 {volume:02d} 册</a>')
        file = receipt['files'][volume - 1]
        sections.append(f'<section id="v{volume}"><header><h2>第 {volume:02d} 册</h2>'
                        f'{link(file, "打开 PDF ↗")}</header><div>{"".join(entries)}</div></section>')
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{text(title)} · 阅读目录</title><style>
body{{margin:0 auto;background:#f4f5ef;color:#173630;max-width:980px;padding:24px 4%;
font:16px/1.6 "Segoe UI","Microsoft YaHei",sans-serif;overflow-wrap:anywhere}}
h1,h2{{line-height:1.3;margin:0}}h1{{font-size:clamp(24px,5vw,40px)}}h2{{font-size:20px}}
nav,header,form{{display:flex;gap:12px;align-items:center;flex-wrap:wrap}}header{{justify-content:space-between}}
section{{padding:18px;margin:18px 0;background:white;border-radius:14px}}
div{{display:grid;gap:8px;grid-template-columns:repeat(auto-fill,minmax(min(100%,140px),1fr));margin-top:12px}}
a{{color:#00634d}}div a{{display:flex;flex-direction:column;padding:10px;background:#f1f6f3;
border-radius:8px;text-decoration:none}}div a:visited{{color:#87424f}}
div a:hover,div a:focus{{outline:2px solid #00634d}}small,output{{color:#506860;font-size:14px}}
input,button{{padding:7px;border-radius:7px;font:inherit;border:1px solid #00634d}}
input{{width:8em}}button{{background:#00634d;color:white;cursor:pointer}}[hidden]{{display:none}}
</style></head><body id="top"><main><h1>{text(title)}</h1>
<p>{len(chapters)} 册　·　{receipt['pages']:,} 页　·　{len(rows)} 个书签</p>
<form hidden><label for="number">跳到第几话</label>
<input type="number" min="0" id="number" step="any" placeholder="如 12.5" required>
<button>打开书签</button><output for="number"></output></form>
<p><small>合并话从该组首页开始。若阅读器忽略跳页链接，请用书签或下方页码定位。</small></p>
<nav>{''.join(nav)}</nav>{''.join(sections)}<a href="#top">回顶部 ↑</a></main>""" + """
<script>
const form=document.querySelector('form'), input=form.querySelector('input'), result=form.querySelector('output');
const entries=Array.from(document.querySelectorAll('a[data-chapters]')).filter(a=>a.dataset.chapters);
form.hidden=!entries.length;
function findBookmark(){
  const n=String(input.valueAsNumber);
  const matches=entries.filter(a=>a.dataset.chapters.split(' ').includes(n));
  const unique=matches.filter(a=>a.dataset.chapters===n);
  const hits=unique.length?unique:matches;
  result.textContent=!input.value?'':hits.length===1?hits[0].querySelector('strong').textContent:
    hits.length?'有多个书签，请在下方选择':'没有匹配的话号';
  return hits.length===1?hits[0]:null;
}
input.addEventListener('input',findBookmark);
form.addEventListener('submit',event=>{event.preventDefault();const hit=findBookmark();if(hit)location.href=hit.href});
</script></body></html>"""


def write_report(path, data, label):
    refresh = ''
    if data['state'] == 'running':
        refresh = '<meta http-equiv="refresh" content="5">'
    sections = []
    if data.get('error'):
        error, action = data['error'], data['next_action']
        owner = '需要你处理' if action['owner'] == 'user' else '助手下一步'
        sections.append(f'<aside role="alert"><b>{text(error["message"])}</b>'
                        f'<p>{owner}　{text(action["message"])}</p>'
                        f'<small>错误码　<code>{text(error["code"])}</code></small></aside>')
    elif data.get('next_action'):
        sections.append(f'<p>→ {text(data["next_action"]["message"])}</p>')
    if data.get('usb_released'):
        sections.append('<p class="ok">✓ 本任务的 USB 步骤已结束</p>')
    if 'free_bytes' in data:
        sections.append(f'<p>设备可用 {data["free_bytes"] / 2**30:.2f} GiB　'
                        f'已归档移出 {data.get("archived", 0)} 册</p>')
    if data.get('reading_page') and 'pdf' in data['receipts']:
        sections.append('<div>' + link(data['reading_page'], '打开 PDF 阅读目录 ↗') + '</div>')
    for target, receipt in data['receipts'].items():
        name = EDITION[target]
        sections.append(f'<div>✓ {name}　{receipt["count"]} 册　{receipt["pages"]} 页　'
                        + link(receipt['path'], '查看校验记录') + '</div>')
        if target in ('pdf', 'native'):
            sections.extend(link(file, Path(file).name) for file in receipt['files'])
    for item in data.get('tags', []):
        sections.append(f'<p>{text(item["name"])}　提交 {item["submitted"]} 本，'
                        f'账号总数 {item["account_count"]}，设备界面待确认</p>')
    if data.get('index_file') and data['receipts'].keys() & {'pdf', 'native'}:
        sections.append('<div>' + link(data['index_file'], '各版目录索引') + '</div>')
    if data.get('backups'):
        sections.append('<div>已移出文件的备份</div>')
        sections.extend(link(root, Path(original).name) for original, root in data['backups'].items())
    count = data['total']
    progress = ''
    if count:
        progress = (f'<progress max="{count}" value="{data["done"]}"></progress>'
                    f'<p>{data["done"]} / {count} {text(data["unit"])}</p>')
    elif refresh:
        progress = '<progress></progress>'
    mode = data.get('engine') or '关闭'
    title = data.get('title', '准备任务')
    details = '' if data.get('format') == 'archive' else f'　超分 {text(mode)}'
    page = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">{refresh}
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{text(title)} · Kindle Scribe</title>
<style>
body{{background:#f4f5ef;color:#173630;font:16px/1.7 "Segoe UI","Microsoft YaHei",sans-serif;margin:0}}
main{{max-width:760px;margin:6vh auto;padding:24px}}article{{padding:24px;border-radius:16px;background:white}}
h1{{line-height:1.2;font-size:30px}}h2{{font-size:20px;margin:0 0 12px}}progress{{width:100%;accent-color:#007459}}
div{{padding-top:12px;margin:12px 0 6px;border-top:1px solid #dfe7e1}}
a,.ok{{color:#00634d}}a{{display:inline-block;margin-right:14px;overflow-wrap:anywhere;max-width:100%}}
aside{{background:#fff1d8;border-radius:8px;padding:15px;overflow-wrap:anywhere}}small{{color:#506860}}p{{margin:8px 0}}
</style></head><body><main><small>KINDLE SCRIBE　/　任务 {text(data['task_id'][:8])}{details}</small>
<h1>{text(title)}</h1><article><h2>{STATES[data['state']]}　{text(label)}</h2>
{progress}{''.join(sections)}</article><p><small>心跳 {text(data['heartbeat_at'])}　上次进展 {text(data['last_progress_at'])}</small></p>
<small>{'每 5 秒刷新。心跳停更时用 task status 确认是否中断。' if refresh else '此页显示本次任务保存的结果。'}</small></main></body></html>"""
    write_html(path, page)
