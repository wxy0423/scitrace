"""Bounded local PDF/DOCX text extraction, original bytes and source locators."""
from __future__ import annotations

import hashlib
import io
from collections import Counter
from importlib.metadata import version
from pathlib import PurePosixPath
from zipfile import ZipFile, BadZipFile

MAX_BYTES=8_000_000
PARSER_VERSION='fulltext-v2'


def extract(filename,data):
    if not isinstance(filename,str) or '/' in filename or '\\' in filename or ':' in filename or len(filename)>180:
        raise ValueError('请提供普通文件名')
    if not isinstance(data,bytes) or not 1<=len(data)<=MAX_BYTES:raise ValueError('全文文件需在 1 字节至 8 MB 之间')
    suffix=PurePosixPath(filename).suffix.lower()
    units=[];warnings=[]
    try:
        if suffix=='.pdf':
            if not data.startswith(b'%PDF-'):raise ValueError('文件不是有效 PDF')
            from pypdf import PdfReader
            reader=PdfReader(io.BytesIO(data))
            if reader.is_encrypted:raise ValueError('请先提供未加密的 PDF')
            if not 1<=len(reader.pages)<=100:raise ValueError('每次支持 1–100 页 PDF，请拆分长文件')
            for n,page in enumerate(reader.pages,1):
                content=page.get_contents()
                if content is not None and len(content.get_data())>4_000_000:
                    raise ValueError('PDF 单页内容过大，请简化或拆分')
                raw=page.extract_text(extraction_mode='layout') or ''
                controls=Counter(c for c in raw if ord(c)<32 and c not in '\t\r\n' or ord(c)==127)
                # Some publisher PDFs map mathematical glyphs to C0 characters.
                # Mark them visibly as unknown; never infer the missing symbol
                # or relax document validation. Original PDF bytes stay intact.
                trace={}
                if controls:
                    trace={'text_normalization':{'policy':'replace_nontext_controls_with_U+FFFD',
                        'raw_text_sha256':hashlib.sha256(raw.encode()).hexdigest(),
                        'counts':{f'U+{ord(c):04X}':count for c,count in sorted(controls.items())}}}
                text=''.join('�' if c in controls else c for c in raw).strip()
                units.append({'kind':'page','number':n,'text':text,'status':'text_extracted' if text else 'no_extractable_text',**trace})
            engine='pypdf '+version('pypdf')
            warnings=['仅提取 PDF 文本层；图片、公式和表格结构未验证。双栏顺序需人工核对。',
                      '空白/无文本页可能需要 OCR，本版不执行 OCR。']
            replaced=sum(sum(u.get('text_normalization',{}).get('counts',{}).values()) for u in units)
            if replaced:
                warnings.append(f'PDF 文本层含 {replaced} 个不可打印控制字符，已替换为 �；这些位置的符号无法确认，请核对原始 PDF。逐页替换计数及原始提取文本哈希已保留，原文件未修改。')
        elif suffix=='.docx':
            with ZipFile(io.BytesIO(data)) as z:
                if len(z.infolist())>2000 or sum(i.file_size for i in z.infolist())>32_000_000:
                    raise ValueError('DOCX 解压体积或文件数量过大')
                if any(i.flag_bits&1 for i in z.infolist()) or 'word/document.xml' not in z.namelist():raise ValueError('文件不是可读取的 DOCX')
            from docx import Document
            from docx.table import Table
            doc=Document(io.BytesIO(data));paragraph=table=0
            for item in doc.iter_inner_content():
                if len(units)>=2000:raise ValueError('DOCX 内容单元超过 2000，请分节导入')
                if isinstance(item,Table):
                    table+=1
                    for n,row in enumerate(item.rows,1):
                        cells=[c.text.replace('\n',' / ') for c in row.cells]
                        units.append({'kind':'table_row','number':n,'table':table,'text':' | '.join(cells),'status':'text_extracted'})
                else:
                    paragraph+=1
                    units.append({'kind':'paragraph','number':paragraph,'text':item.text.strip(),'status':'text_extracted' if item.text.strip() else 'empty'})
            engine='python-docx '+version('python-docx')
            warnings=['DOCX 使用段落/表格行定位；没有可靠的固定页码。',
                      '页眉页脚、批注、修订、文本框、图片、嵌套表格及公式未完整解析；合并单元格需人工核对。']
        else:raise ValueError('全文入口支持 PDF 和 DOCX')
    except ImportError:raise ValueError('全文解析依赖尚未安装，请运行 start.ps1 -Setup') from None
    except ValueError:raise
    except Exception:raise ValueError('全文解析失败；没有使用占位文本替代，请检查文件或另存为文本') from None
    if not any(u['text'] for u in units):raise ValueError('没有可提取的正文文本；请先 OCR 或另存为文本')
    if len(units)>2000:raise ValueError('正文内容单元过多，请分节导入')
    if sum(len(u['text'].encode()) for u in units)>1_500_000:raise ValueError('提取正文过长，请分节导入')
    text=[];locations=[];line=1
    for u in units:
        label=f"PDF page {u['number']}" if u['kind']=='page' else f"DOCX table {u['table']} row {u['number']}" if u['kind']=='table_row' else f"DOCX paragraph {u['number']}"
        body=u['text'] or '[No extractable text in this unit]'
        block='# '+label+'\n'+body+'\n'
        count=len(block.splitlines())
        locations.append({k:v for k,v in u.items() if k!='text'}|{'start_line':line,'end_line':line+count-1})
        text.append(block);line+=count+1
    return {'text':'\n'.join(text),'units':units,'locations':locations,'warnings':warnings,'engine':engine,
            'parser_version':PARSER_VERSION,'reading_scope':'extracted_text_only','original_sha256':hashlib.sha256(data).hexdigest()}


def import_fulltext(store,filename,data,*,project_id=None,as_reference=True,acquisition=None,bibliography=None):
    from .projects import Projects
    projects=Projects(store)
    if project_id:projects.get(project_id)
    if not isinstance(data,bytes) or not 1<=len(data)<=MAX_BYTES:raise ValueError('全文文件最多 8 MB')
    import base64,json,os,subprocess,sys
    env=os.environ.copy();env.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
    for key in list(env):
        if any(word in key.upper() for word in ('KEY','TOKEN','SECRET','PASSWORD')):env.pop(key)
    try:
        result=subprocess.run([sys.executable,'-m','scitrace_langchain.fulltext_worker'],
            input=json.dumps({'filename':filename,'data':base64.b64encode(data).decode()}),
            text=True,encoding='utf-8',capture_output=True,env=env,timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        payload=json.loads(result.stdout) if result.returncode==0 else None
    except subprocess.TimeoutExpired:raise ValueError('全文解析达到 30 秒时限，请拆分或另存为文本') from None
    except (OSError,ValueError):raise ValueError('全文解析进程异常，请检查依赖或文件') from None
    if not isinstance(payload,dict):raise ValueError('全文解析进程未正常返回结果')
    if not payload.get('ok'):raise ValueError(payload.get('error','全文解析失败'))
    value=payload['value']
    if bibliography:
        # Bibliographic metadata is explicitly separate from extracted PDF pages.
        # Account for the added lines so source/page navigation remains exact.
        clean=lambda s:str(s or '').replace('\r',' ').replace('\n',' ')
        header=(f"# {clean(bibliography['title'])}\n\nDOI: {clean(bibliography['doi'])}\n"
            f"Authors: {clean('; '.join(bibliography.get('authors',[])))}\nYear: {clean(bibliography.get('year'))}\n"
            f"Venue: {clean(bibliography.get('venue'))}\nReading scope: extracted_text_only\n"
            "Bibliographic metadata from search provider; PDF pages below are separately extracted.\n\n")
        offset=len(header.splitlines())
        value['text']=header+value['text']
        value['locations']=[{**loc,'start_line':loc['start_line']+offset,'end_line':loc['end_line']+offset}
                            for loc in value['locations']]
        value['bibliography']={k:bibliography.get(k) for k in ('id','doi','title','authors','year','venue')}
    if acquisition:value['acquisition']=acquisition
    # Original files are local database blobs: no user-controlled filesystem writes.
    sha=value['original_sha256'];asset_id='asset_'+sha
    with store.connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS assets(id TEXT PRIMARY KEY, content BLOB)')
        db.execute('INSERT OR IGNORE INTO assets VALUES(?,?)',(asset_id,data))
    record=store.save('fulltext',{'filename':filename,'asset_id':asset_id,'project_id':project_id,'as_reference':as_reference,**value})
    source='fulltext/'+record['id']+'/'+filename+'.md'
    origin={'fulltext_id':record['id'],'asset_id':asset_id,'filename':filename,'original_sha256':sha,
            'parser_version':PARSER_VERSION,'reading_scope':value['reading_scope'],'locations':value['locations']}
    if acquisition:origin['acquisition']=acquisition
    snapshot=store.ingest([{'source':source,'text':value['text'],'origin':origin}])
    if project_id:
        projects.attach(project_id,record['id'],'fulltext')
        if as_reference:projects.attach(project_id,snapshot['snapshot_id'],'snapshot')
    return {'fulltext_id':record['id'],'source':source,**snapshot,'warnings':value['warnings'],
            'reading_scope':value['reading_scope'],'locations':value['locations']}


def original_bytes(store,ident):
    if not ident.startswith('fulltext_'):raise ValueError('需要全文记录 ID')
    record=store.get(ident)
    with store.connect() as db:row=db.execute('SELECT content FROM assets WHERE id=?',(record['asset_id'],)).fetchone()
    if row is None or hashlib.sha256(row[0]).hexdigest()!=record['original_sha256']:raise ValueError('原文件缺失或哈希不一致')
    return record,row[0]
