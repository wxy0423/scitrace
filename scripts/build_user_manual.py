"""Generate the user manual and matching online/offline HTML."""
from html import escape
from pathlib import Path
from user_manual_details import SECTIONS, EDITION
ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.1.0"
CSS = """body{margin:0;background:#f4f7f7;color:#183735;font:16px/1.8 system-ui,'Microsoft YaHei',sans-serif}main{max-width:1020px;margin:auto;padding:32px 22px}header,section{background:white;border:1px solid #dce6e3;border-radius:12px;padding:28px;margin:18px 0}h1{font-size:30px}h2{font-size:23px}a{color:#14685b}nav{display:grid;grid-template-columns:1fr 1fr;gap:8px}pre{background:#eef4f2;padding:16px;white-space:pre-wrap;overflow-wrap:anywhere}table{border-collapse:collapse;width:100%}td,th{border:1px solid #d2ded9;padding:10px;text-align:left;vertical-align:top}.table{overflow:auto}section{scroll-margin-top:15px}@media(max-width:600px){nav{grid-template-columns:1fr}main{padding:10px}header,section{padding:18px}}@media print{body{background:white}main{padding:0}header,section{border:0}button{display:none}tr{break-inside:avoid}}"""
def build():
    md=[f"# SciTrace LangChain 用户说明书 · {VERSION}", "", EDITION, ""]
    html=[f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SciTrace LangChain 用户说明书</title><style>{CSS}</style></head><body><main><header id="top"><p>用户说明书 · {VERSION} · {EDITION}</p><h1>SciTrace LangChain</h1><p>科研资料、文档问答、论文搜集与文章审校。</p><p class="online"><a href="/">返回应用</a></p><button onclick="window.print()">打印 / 另存 PDF</button><nav>']
    for ident,title,_ in SECTIONS:
        md.append(f"- [{title}](#{ident})")
        html.append(f'<a href="#{ident}">{escape(title)}</a>')
    md.append('');html.append('</nav></header>')
    for ident,title,blocks in SECTIONS:
        md.extend([f'<a id="{ident}"></a>',f"\n## {title}\n"])
        html.append(f'<section id="{ident}"><h2>{escape(title)}</h2>')
        for kind,value,*extra in blocks:
            if kind=='p':
                md.extend([value,'']);html.append('<p>'+escape(value)+'</p>')
            elif kind=='steps':
                md.extend([*[f'{i}. {s}' for i,s in enumerate(value,1)],''])
                html.append('<ol>'+''.join('<li>'+escape(s)+'</li>' for s in value)+'</ol>')
            elif kind=='code':
                md.extend(['```powershell',value,'```','']);html.append('<pre><code>'+escape(value)+'</code></pre>')
            elif kind=='table':
                rows=extra[0];md.extend(['| '+' | '.join(value)+' |','| '+' | '.join(['---']*len(value))+' |',*['| '+' | '.join(row)+' |' for row in rows],''])
                html.append('<div class="table"><table><thead><tr>'+''.join('<th>'+escape(v)+'</th>' for v in value)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+escape(v)+'</td>' for v in row)+'</tr>' for row in rows)+'</tbody></table></div>')
            else:raise ValueError(kind)
        html.append('<p><a href="#top">返回目录</a></p></section>')
    html.append('</main></body></html>');web='\n'.join(html)
    (ROOT/'docs/USER_MANUAL.md').write_text('\n'.join(md),encoding='utf-8')
    (ROOT/'src/scitrace_langchain/static/help.html').write_text(web,encoding='utf-8')
    (ROOT/'docs/USER_MANUAL.html').write_text(web.replace('<p class="online"><a href="/">返回应用</a></p>','<p>离线说明书；应用地址以启动终端为准，默认 http://127.0.0.1:8770。</p>'),encoding='utf-8')
    print(f'Generated manual: {VERSION}, {len(SECTIONS)} sections')
if __name__=='__main__':build()
