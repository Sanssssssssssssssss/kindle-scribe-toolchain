"""Portable, offline view of every edition in one Calibre snapshot."""
from html import escape


def render(groups, counts):
    options = ''.join(f'<option>{escape(fmt.upper())}</option>' for fmt in sorted(counts['formats']))
    shelves = ''.join(f'<section><h2>{escape(title)}</h2>{"".join(links)}</section>'
                      for title, links in groups.items())
    return f'''<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>我的书库 · 全部版本</title>
<style>
*{{box-sizing:border-box}}body{{background:#f6f5ef;color:#203732;font:16px/1.55 system-ui,sans-serif;
max-width:1040px;margin:0 auto;padding:28px 5%}}h1,h2{{font-family:Georgia,"Songti SC",serif}}
h1{{margin:0;font-size:2rem}}h2{{font-size:1.2rem;margin:32px 0 8px}}p,span,small{{color:#4b625d}}
nav{{position:sticky;top:0;display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:14px 0;
background:#f6f5ef;border-bottom:2px solid #315b51}}input,select{{font:inherit;padding:8px;
border:1px solid #b5c9c2;border-radius:6px;background:white;color:inherit}}input[type=search]{{flex:1;min-width:12rem}}
a{{display:grid;grid-template-columns:1fr auto;align-items:center;gap:3px 14px;text-decoration:none;
padding:14px 18px;background:white;color:#174e42;border-bottom:1px solid #dfe6e3;overflow-wrap:anywhere}}
a:hover,a:focus{{background:#e2efe8}}span{{font-size:.88rem}}small{{grid-column:2;grid-row:1/3}}
em{{color:#91441c;font-style:normal}}[hidden]{{display:none}}
@media(max-width:600px){{a{{display:flex;flex-direction:column;align-items:start}}}}
</style>
<header><h1>我的书库</h1><p>{counts['series']} 部作品 · {counts['files']} 个文件 · {counts['bytes']/2**30:.2f} GiB　点击书名打开原文件</p></header>
<nav><input id="query" type="search" aria-label="搜索" placeholder="搜索书名、作者或版本">
<select aria-label="格式" id="format"><option value="">全部格式</option>{options}</select>
<label><input type="checkbox" id="extra">仅另存版本 ({counts['unindexed']})</label>
<output aria-live="polite" id="count">{counts['files']} 个文件</output></nav>
<main>{shelves}</main>
<script>
const get=id=>document.getElementById(id);
function filter(){{
 const q=get("query").value.trim().toLowerCase(),fmt=get("format").value;
 let total=0;
 for(const shelf of document.querySelectorAll("section")){{
   const title=shelf.querySelector("h2").textContent;
   let n=0;
   for(const a of shelf.querySelectorAll("a")){{
     a.hidden=!(title+" "+a.textContent).toLowerCase().includes(q) ||
       (fmt && fmt!==a.dataset.format) || (get("extra").checked && a.dataset.extra!=="1");
     if(!a.hidden)n++;
   }}
   shelf.hidden=!n;
   total+=n;
 }}
 get("count").value=total?total+" 个文件":"没有匹配的书";
}}
document.querySelector("nav").addEventListener("input",filter);
</script></html>'''
