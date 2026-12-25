"""One self-contained progress page per task. No server, account or remote assets."""
from html import escape
from pathlib import Path
from uuid import uuid4

STATES = {'completed': '✓ 已完成', 'planned': '◇ 已规划', 'running': '▶ 正在执行',
          'waiting_for_input': '！需要确认', 'waiting_for_device': '！需要设备',
          'retryable': '↻ 可以续做', 'blocked': '■ 已暂停', 'failed': '× 未完成'}
EDITION = {'pdf': '电脑 PDF', 'native': 'Scribe 分册', 'usb': 'USB 回读', 'tags': '标签回执'}


def text(value):
    return escape(str(value))


def link(path, name):
    return f'<a href="{text(Path(path).resolve().as_uri())}">{text(name)}</a>'


def write_report(path, data, label):
    refresh = ''
    if data['state'] == 'running':
        refresh = '<meta http-equiv="refresh" content="5">'
    sections = []
    if data.get('error'):
        error, action = data['error'], data['next_action']
        sections.append(f'<aside><b>{text(error["code"])}</b><p>{text(error["detail"])}</p>'
                        f'<p>→ {text(action["message"])}</p></aside>')
    if data.get('usb_released'):
        sections.append('<p class="ok">✓ USB 操作已结束，可以拔线</p>')
    if 'free_bytes' in data:
        sections.append(f'<p>设备可用 {data["free_bytes"] / 2**30:.2f} GiB　'
                        f'已归档移出 {data.get("archived", 0)} 册</p>')
    for target, receipt in data['receipts'].items():
        name = EDITION[target]
        sections.append(f'<div>✓ {name}　{receipt["count"]} 册　{receipt["pages"]} 页　'
                        + link(receipt['path'], '查看校验记录') + '</div>')
        if target in ('pdf', 'native'):
            sections.extend(link(file, Path(file).name) for file in receipt['files'])
    for item in data.get('tags', []):
        sections.append(f'<p>{text(item["name"])}　提交 {item["submitted"]} 本，'
                        f'账号总数 {item["account_count"]}，设备界面待确认</p>')
    if data.get('index_file'):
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
aside{{background:#fff1d8;border-radius:8px;padding:15px}}small{{color:#506860}}p{{margin:8px 0}}
</style></head><body><main><small>KINDLE SCRIBE　/　任务 {text(data['task_id'][:8])}{details}</small>
<h1>{text(title)}</h1><article><h2>{STATES[data['state']]}　{text(label)}</h2>
{progress}{''.join(sections)}</article><p><small>心跳 {text(data['heartbeat_at'])}　上次进展 {text(data['last_progress_at'])}</small></p>
<small>{'每 5 秒刷新。心跳停更时用 task status 确认是否中断。' if refresh else '此页显示本次任务保存的结果。'}</small></main></body></html>"""
    temp = path.with_suffix('.' + uuid4().hex + '.tmp')
    temp.write_text(page, encoding='utf-8')
    temp.replace(path)
