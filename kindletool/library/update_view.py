"""Offline view of the last explicitly requested library comparison."""
from html import escape
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

STATES = {'updates': '后续可补', 'gaps': '中间缺项', 'current': '未见更新',
          'behind': '目录落后', 'failed': '查询失败', 'unmatched': '待核对'}


def spans(numbers):
    runs = []
    for text in numbers:
        n = Decimal(text)
        if runs and '.' not in text and '.' not in runs[-1][-1] and n == Decimal(runs[-1][-1]) + 1:
            runs[-1][-1] = text
        else:
            runs.append([text, text])
    return '、'.join(a if a == b else f'{a}–{b}' for a, b in runs)


def describe(row):
    unit = '话' if row['unit'] == 'chapter' else '卷'
    end = str(row.get('local', '？')) + unit
    if row.get('inferred'):
        end += '（据文件名）'
    if row.get('code'):
        other = row.get('other_latest')
        online = other + ('卷' if unit == '话' else '话') if other else '—'
        note = row['message']
        if row.get('last_success'):
            note += ' 上次成功查询 ' + row['last_success']
        return end, online, note
    detail = []
    if row['available']:
        detail.append('可补 ' + spans(row['available']))
    if row['missing']:
        detail.append('缺 ' + spans(row['missing']))
    if row.get('uncertain'):
        detail.append('合并范围内待核实 ' + spans(row['uncertain']))
    if row['since_last']:
        detail.append('上次查询后新发现 ' + spans(row['since_last']))
    if row.get('previews'):
        detail.append('另有 ' + spans(row['previews']) + ' 标作试读')
    if row.get('unnumbered_ending'):
        detail.append('另有未编号最终话，请核实')
    if row['state'] == 'behind' and not detail:
        detail.append('该目录落后于本机，检查版本')
    return end, row['latest'] + unit, '　'.join(detail) or '—'


def summary(data):
    if data.get('documents_excluded') and not data.get('total'):
        return f"本次只匹配到 {data['documents_excluded']} 组本地文档，已跳过漫画查新"
    if data.get('paused') and not data.get('checked'):
        return '本次匹配的系列均已暂停查询'
    return '　'.join(f'{text} {data["counts"][key]}' for key, text in STATES.items()
                     if data['counts'].get(key)) or '暂无可查的本机漫画'


def display(data):
    if 'rows' not in data:
        print(data.get('reply') or data.get('message') or data.get('error', {}).get('detail', ''))
        return
    print(data['checked_at'], '　', summary(data), '　暂停', data['paused'])
    if data.get('paused_titles'):
        print('已暂停　' + '、'.join(data['paused_titles']))
    if data['warnings']:
        print(f"有 {len(data['warnings'])} 份本地记录无法读取，请查看查询 JSON。")
    for row in data['rows']:
        if (row['state'] != 'current' or row.get('previews') or row.get('unnumbered_ending')
                or row.get('uncertain')):
            local, online, note = describe(row)
            print(f" • {STATES[row['state']]}  {row['title']}  {local} → {online}  {note}")
    print(data['report'])


def write_page(data):
    sections = []
    for state, heading in STATES.items():
        count = data['counts'].get(state)
        if not count:
            continue
        sections.append(f'<section><h2>{heading}　{count}</h2>')
        for row in data['rows']:
            if row['state'] != state:
                continue
            values = (row['title'], *describe(row))
            sections.append('<div class="line">' + ''.join('<span>' + escape(v) + '</span>' for v in values)
                            + '</div>')
        sections.append('</section>')
    html = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>漫画更新 · Kindle Scribe</title><style>
body{margin:0 auto;padding:28px 4%;max-width:1040px;background:#f5f6f0;color:#192f32;font:16px/1.65 'Segoe UI','Microsoft YaHei',sans-serif}
h1,h2{margin:0}h2{font-size:18px;color:#056355}section{margin:18px 0;padding:18px;background:white;border-radius:14px}
small{color:#526565}.line{display:grid;grid-template-columns:2fr 1.1fr .8fr 2fr;gap:12px;padding:10px 0;border-bottom:1px solid #e5e8e6;overflow-wrap:anywhere}
.line span:first-child{font-weight:600}.line span:last-child{color:#755028}
@media(max-width:690px){.line{grid-template-columns:1fr 1fr}.line span:first-child,.line span:last-child{grid-column:span 2}}
</style></head><body><h1>漫画更新</h1>"""
    html += (f'<small>{escape(data["checked_at"])}　检查 {data["checked"]} 套　暂停 {data["paused"]} 套</small>'
             f'<p>{summary(data)}</p><small>从左到右依次是作品、本机进度、所查目录进度、待补范围。'
             '按同一单位比较正篇，含半话。可补范围包含以往未收录的内容。仅在手动查询时刷新。</small>')
    if data['warnings']:
        html += f'<details><summary>{len(data["warnings"])} 条本地记录需要核对</summary><ul>'
        html += ''.join(f'<li>{escape(warning)}</li>' for warning in data['warnings']) + '</ul></details>'
    if data.get('paused_titles'):
        html += '<details><summary>已暂停查询</summary>' + escape('、'.join(data['paused_titles'])) + '</details>'
    path = Path(data['report'])
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.' + uuid4().hex + '.tmp')
    temp.write_text(html + ''.join(sections) + '</body></html>', encoding='utf-8')
    temp.replace(path)
