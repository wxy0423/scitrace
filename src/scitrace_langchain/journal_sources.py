"""Local adapters for explicitly supplied MJL/JCR exports. No implicit network access.

Original bytes stay in the caller. Only normalized assertions and import receipts
are persisted. XLSX is read as bounded OOXML; formulas and external links are not
evaluated. A JCR quartile never implies SCIE membership.
"""
from __future__ import annotations

import csv
import hashlib
import io
import posixpath
import re
import zipfile
from xml.etree import ElementTree as ET

from .documents import digest
from .venue_quality import validate_entries

MAX_BYTES=8_000_000
FIELDS={
    'venue':('期刊完整名称',('venue','journal name','journal title','title','期刊名称','刊名')),
    'issn':('ISSN',('issn','print issn','p-issn')),
    'eissn':('eISSN',('eissn','e-issn','electronic issn','online issn')),
    'category':('学科类别',('category','categories','web of science categories','学科类别','学科')),
    'rank':('JIF 分区（Q1–Q4）',('jif quartile','jif quartiles','jcr quartile','quartile','分区','jcr分区')),
    'index':('收录索引',('web of science index','web of science indices','wos index','index','indexes','edition','收录索引')),
    'publisher':('出版者',('publisher','publisher name','出版者','出版社')),
    'year':('目录／指标年份',('year','jcr year','jif year','指标年份','年份')),
    'official_url':('期刊官网（可不选）',('journal url','official url','official_url','期刊官网')),
}
SOURCES=[
    {'id':'mjl_scie','title':'SCI / SCIE 名单（Master Journal List）','url':'https://mjl.clarivate.com/collection-list-downloads',
     'help_url':'https://mjl.clarivate.com/help-center','scope':'导入明确标注 SCIE 的期刊，或由用户确认只含 SCIE 的导出名单；不从 JCR 分区推断收录。'},
    {'id':'jcr','title':'JCR 学科分区（JIF Quartile）','url':'https://jcr.clarivate.com/',
     'help_url':'https://developer.clarivate.com/apis/wos-journal','scope':'使用机构可导出的 JIF 学科分区；指标年与发布年分开填写。官方 Journals API 需另购许可，本入口不使用 DeepSeek Key。'},
]


def _xml(data):
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():raise ValueError('不支持包含 DTD 或实体定义的 Excel XML')
    try:return ET.fromstring(data)
    except ET.ParseError:raise ValueError('Excel XML 无效') from None


def _xlsx(data,sheet):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            files=z.infolist()
            if len(files)>10000 or sum(f.file_size for f in files)>60_000_000:raise ValueError('Excel 解压后超过 60 MB 或文件数过多')
            if len({f.filename for f in files})!=len(files):raise ValueError('Excel ZIP 存在重复路径')
            ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
            rels={r.attrib['Id']:r.attrib for r in _xml(z.read('xl/_rels/workbook.xml.rels'))}
            book=_xml(z.read('xl/workbook.xml'))
            sheets={s.attrib['name']:s.attrib.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id') for s in book.findall('s:sheets/s:sheet',ns)}
            selected=sheet or next(iter(sheets),'')
            if selected not in sheets:raise ValueError('请选择文件中存在的工作表')
            rel=rels.get(sheets[selected],{})
            path=posixpath.normpath(posixpath.join('xl',rel.get('Target',''))) if not rel.get('Target','').startswith('/') else rel['Target'].lstrip('/')
            if rel.get('TargetMode')=='External' or not path.startswith('xl/') or path not in z.namelist():raise ValueError('工作表路径无效或指向外部资源')
            shared=[]
            if 'xl/sharedStrings.xml' in z.namelist():
                shared=[''.join(t.text or '' for t in n.findall('.//s:t',ns)) for n in _xml(z.read('xl/sharedStrings.xml')).findall('s:si',ns)]
            root=_xml(z.read(path));rows=[]
            for row in root.findall('s:sheetData/s:row',ns):
                if len(rows)>50030:raise ValueError('目录最多 50000 行数据，表头最多在前 30 行')
                # Preserve physical row numbers, including omitted empty rows.
                number=int(row.attrib.get('r',len(rows)+1))
                if not len(rows)<number<=50031:raise ValueError('Excel 行号无效或超出上限')
                rows.extend([[] for _ in range(number-len(rows))]);values=rows[-1]
                for cell in row.findall('s:c',ns):
                    match=re.fullmatch(r'([A-Z]{1,3})\d+',cell.attrib.get('r',''))
                    if not match:raise ValueError('Excel 单元格地址无效')
                    col=0
                    for ch in match[1]:col=col*26+ord(ch)-64
                    if col>80:raise ValueError('目录最多 80 列，请删除无关列后导入')
                    while len(values)<col:values.append('')
                    val=cell.find('s:v',ns);text=val.text or '' if val is not None else ''
                    if cell.find('s:f',ns) is not None:text='=FORMULA_NOT_IMPORTED'
                    elif cell.attrib.get('t')=='s':text=shared[int(text)]
                    elif cell.attrib.get('t')=='inlineStr':text=''.join(t.text or '' for t in cell.findall('.//s:t',ns))
                    values[col-1]=text
            return rows,{'sheets':list(sheets),'sheet':selected,'encoding':'OOXML'}
    except (zipfile.BadZipFile,KeyError,IndexError,TypeError,ET.ParseError):raise ValueError('无法读取 Excel，请另存为 XLSX 或 UTF-8 CSV') from None


def table(filename,data,*,sheet='',header_row=1):
    if not isinstance(data,bytes) or not 1<=len(data)<=MAX_BYTES:raise ValueError('原始目录文件需为 1 字节至 8 MB')
    if type(header_row) is not int or not 1<=header_row<=30:raise ValueError('表头行号需在 1–30 之间')
    if filename.lower().endswith('.xlsx'):rows,meta=_xlsx(data,sheet)
    elif filename.lower().endswith(('.csv','.tsv')):
        try:text=data.decode('utf-8-sig');encoding='UTF-8'
        except UnicodeDecodeError:
            try:text=data.decode('gb18030');encoding='GB18030'
            except UnicodeDecodeError:raise ValueError('CSV 编码无法识别，请另存为 UTF-8') from None
        try:delimiter=csv.Sniffer().sniff(text[:8192],delimiters=',;\t').delimiter
        except csv.Error:delimiter='\t' if filename.lower().endswith('.tsv') else ','
        try:
            rows=[];row_lines=[];last_line=0
            reader=csv.reader(io.StringIO(text,newline=''),delimiter=delimiter)
            for row in reader:
                if len(rows)>50030:raise ValueError('目录最多 50000 行数据')
                rows.append(row);row_lines.append(last_line+1);last_line=reader.line_num
        except csv.Error:raise ValueError('CSV 解析失败，请检查引号和分隔符') from None
        meta={'sheets':[],'sheet':'','encoding':encoding,'delimiter':delimiter}
    else:raise ValueError('原始目录支持 CSV / TSV / XLSX；旧 XLS 请先另存为 XLSX')
    if filename.lower().endswith('.xlsx'):row_lines=list(range(1,len(rows)+1))
    # Recognize a native JCR export by its own banner AND the journal schema.
    # Only known framing is removed; unknown footers remain errors.
    native=bool(rows and len(rows[0])==1 and rows[0][0].startswith('Journal Data Filtered By:'))
    if native:
        candidates=[n for n,r in enumerate(rows[:30]) if {'Journal name','Category','JIF Quartile'}<=set(r)]
        if len(candidates)!=1:raise ValueError('JCR 原始导出未找到唯一有效表头')
        detected=candidates[0]+1
        if header_row not in {1,detected}:raise ValueError(f'JCR 表头在第 {row_lines[detected-1]} 行，请使用自动识别或正确行号')
        header_row=detected;banner=rows[0][0]
        year=re.search(r'Selected JCR Year:\s*(\d{4})\b',banner)
        metric_years={int(m[1]) for h in rows[header_row-1] if (m:=re.fullmatch(r'(\d{4}) (?:JIF|JCI)',h.strip()))}
        if not year or not metric_years or metric_years!={int(year[1])}:raise ValueError('JCR 筛选说明与 JIF/JCI 指标年份不一致')
        meta.update(format='clarivate_jcr_csv',source_year=int(year[1]),source_filter=banner,
            normalization={'footer_records':0,'trailing_empty_cells':0})
    meta.setdefault('format','mapped_table');meta['header_row']=row_lines[header_row-1] if len(rows)>=header_row else header_row
    if len(rows)<header_row:raise ValueError('表头行不存在')
    headers=[str(c).strip() for c in rows[header_row-1]]
    while headers and not headers[-1]:headers.pop()
    if not 1<=len(headers)<=80 or any(not h or len(h)>200 for h in headers) or len(set(headers))!=len(headers):raise ValueError('表头需为 1–80 个非空、不重复的列名')
    values=[];footer_seen=False
    for offset,row in enumerate(rows[header_row:],header_row):
        number=row_lines[offset]
        if not any(str(c).strip() for c in row):continue
        if native and len(row)==1 and (row[0].startswith('Copyright (c) ') or row[0].startswith('By exporting the selected data;')):
            meta['normalization']['footer_records']+=1;footer_seen=True;continue
        if native and footer_seen:raise ValueError(f'第 {number} 行在 JCR 尾注之后仍有未知内容')
        if len(row)>len(headers) and any(str(c).strip() for c in row[len(headers):]):raise ValueError(f'第 {number} 行有超出表头的内容')
        if native:
            if len(row)<len(headers):raise ValueError(f'第 {number} 行列数不正确，不会当作尾注跳过')
            meta['normalization']['trailing_empty_cells']+=max(0,len(row)-len(headers))
        if any(len(str(c))>4000 for c in row):raise ValueError(f'第 {number} 行单元格过长')
        values.append((number,{h:str(row[i]).strip() if i<len(row) else '' for i,h in enumerate(headers)}))
        if len(values)>50000:raise ValueError('目录最多 50000 条数据')
    if not values:raise ValueError('表头之后没有数据')
    key=lambda s:re.sub(r'[\s_\-]+','',s.casefold())
    suggestions={}
    for field,(_,aliases) in FIELDS.items():
        found=[h for h in headers if key(h) in {key(a) for a in aliases}]
        if len(found)==1:suggestions[field]=found[0]
    return {'headers':headers,'rows':values,'mapping':suggestions,'file_sha256':hashlib.sha256(data).hexdigest(),**meta}


def inspect(filename,data,**options):
    parsed=table(filename,data,**options)
    return {k:v for k,v in parsed.items() if k!='rows'}|{'row_count':len(parsed['rows']),
        'sample':[{'line':n,'values':r} for n,r in parsed['rows'][:5]],
        'fields':[{'id':k,'label':v[0]} for k,v in FIELDS.items()]}


def _issns(value):
    if not value or value.upper() in {'N/A','NA','N.A.','-'}:return []
    result=[]
    for token in re.split(r'[;|,\s]+',value):
        token=token.upper()
        if re.fullmatch(r'\d{7}[\dX]',token):token=token[:4]+'-'+token[4:]
        if not re.fullmatch(r'\d{4}-\d{3}[\dX]',token):raise ValueError('ISSN 格式无效；请保留前导零')
        result.append(token)
    return result


def issn_checksum_valid(value):
    digits=value.replace('-','').upper()
    return bool(re.fullmatch(r'\d{7}[\dX]',digits)) and sum((8-i)*(10 if c=='X' else int(c)) for i,c in enumerate(digits))%11==0


def prepare(filename,data,*,profile,mapping,defaults,title='',sheet='',header_row=1,scie_only=False):
    if profile not in {'mjl_scie','jcr'}:raise ValueError('请选择 MJL SCIE 或 JCR 数据来源')
    parsed=table(filename,data,sheet=sheet,header_row=header_row)
    if not isinstance(mapping,dict) or set(mapping)-set(FIELDS):raise ValueError('字段映射包含不支持的字段')
    mapping={k:v for k,v in mapping.items() if v}
    if any(v not in parsed['headers'] for v in mapping.values()):raise ValueError('映射的列不存在')
    if len(set(mapping.values()))!=len(mapping):raise ValueError('同一列不能映射到多个字段')
    if 'venue' not in mapping:raise ValueError('请映射期刊名称列')
    if profile=='jcr' and not {'category','rank'}<=mapping.keys():raise ValueError('JCR 需要映射学科和 JIF 分区列；不使用最佳分区或 JCI 分区代替')
    if profile=='mjl_scie' and 'index' not in mapping and not scie_only:raise ValueError('请映射收录索引列，或明确确认文件只包含 SCIE 期刊')
    title=(title or filename).strip()
    if not 1<=len(title)<=150:raise ValueError('目录名称需为 1–150 字符')
    scheme='SCIE' if profile=='mjl_scie' else 'JCR'
    defaults={**defaults,'scheme':scheme,'publication_type':'journal'}
    native=parsed['format']=='clarivate_jcr_csv'
    if native:
        if profile!='jcr':raise ValueError('识别到 JCR 原始导出，请选择 JCR 数据类型')
        if defaults.get('year',parsed['source_year'])!=parsed['source_year']:raise ValueError('填写的年份与导出文件的 JCR 指标年份不一致')
        defaults['year']=parsed['source_year']
    # Validate provenance/year metadata even when all source rows will be excluded.
    probe={**defaults,'venue':'Import validation only','rank':'indexed' if scheme=='SCIE' else 'Q1','category':'validation'}
    if 'year' in mapping:probe.setdefault('year',1900)
    validate_entries([probe])
    entries=[];errors=[];excluded=[];warnings=[];valid_rows=0
    for line,row in parsed['rows']:
        try:
            vals={k:row[v] for k,v in mapping.items()}
            if any(v.startswith('=') for v in vals.values()):raise ValueError('映射字段含公式，请改为已核对的文本值')
            if profile=='mjl_scie' and 'index' in mapping:
                index=vals['index']
                if not index:raise ValueError('收录索引为空，不能判定 SCIE')
                if not re.search(r'\bSCIE\b|Science Citation Index Expanded',index,re.I):
                    excluded.append({'line':line,'reason':'源记录未明确标注 SCIE','venue':vals['venue']});continue
            entry={**defaults,'venue':vals['venue'],'rank':'indexed' if scheme=='SCIE' else vals['rank'].upper(),
                'category':vals.get('category',''),'issns':list(dict.fromkeys(_issns(vals.get('issn',''))+_issns(vals.get('eissn','')))),
                'source_locator':f'{filename}'+(f' / {parsed["sheet"]}' if parsed['sheet'] else '')+f' / row {line}'}
            if native:
                entry['source_record']=dict(row)
                invalid=[{'field':k,'value':v,'reason':'checksum_invalid'} for k in ('ISSN','eISSN') for v in _issns(row.get(k,'')) if not issn_checksum_valid(v)]
                if invalid:
                    entry['identifier_warnings']=invalid
                    entry['issns']=[v for v in entry['issns'] if issn_checksum_valid(v)]
                    if not entry['issns']:raise ValueError('所有提供的 ISSN 校验位均不通过，请核对后导入')
                    warnings.extend({'line':line,**v} for v in invalid)
            for key in ('publisher','official_url'):
                if vals.get(key):entry[key]=vals[key]
            if vals.get('year'):
                if not re.fullmatch(r'\d{4}(?:\.0)?',vals['year']):raise ValueError('年份无效')
                entry['year']=int(float(vals['year']))
                if native and entry['year']!=parsed['source_year']:raise ValueError('行年份与 JCR 导出指标年份不一致')
            if scheme=='JCR' and re.search(r'[;|]',entry['category']):raise ValueError('一行只能对应一个学科与分区；请将多学科记录拆行，不能只取最佳分区')
            # MJL uses | for multiple WoS categories. Each category is its own
            # assertion; keeping the joined label breaks exact category filters
            # and can exceed the per-category limit for interdisciplinary titles.
            categories=list(dict.fromkeys(c.strip() for c in entry['category'].split('|') if c.strip())) if scheme=='SCIE' else [entry['category']]
            normalized=validate_entries([{**entry,'category':c} for c in (categories or [''])])
            if len(entries)+len(normalized)>50000:raise ValueError('拆分学科后的记录超过 50000 条，请分批导入')
            entries.extend(normalized);valid_rows+=1
        except ValueError as exc:errors.append({'line':line,'error':str(exc)})
    receipt={'profile':profile,'filename':filename,'file_sha256':parsed['file_sha256'],'sheet':parsed['sheet'],
        'header_row':parsed['header_row'],'mapping':mapping,'scie_only_confirmed':scie_only,'title':title,'defaults':defaults,
        **{k:parsed[k] for k in ('format','source_year','source_filter','normalization') if k in parsed}}
    preview_sha256=digest({'receipt':receipt,'entries':entries,'errors':errors,'excluded':excluded})
    return {'title':title,'entries':entries,'receipt':receipt,'preview_sha256':preview_sha256,
        'total_rows':len(parsed['rows']),'valid_rows':valid_rows,'rating_count':len(entries),'error_count':len(errors),'excluded_count':len(excluded),
        'errors':errors[:20],'excluded':excluded[:20],'sample':entries[:10],
        'warning_count':len(warnings),'warnings':warnings[:20],
        'can_import':bool(entries) and not errors,
        'scope':'用户提供目录，未独立核验；来源地址不代表系统已向官方验证。'}


def preview(*args,**kwargs):
    return {k:v for k,v in prepare(*args,**kwargs).items() if k!='entries'}


def commit(store,filename,data,*,preview_sha256,**options):
    result=prepare(filename,data,**options)
    if preview_sha256!=result['preview_sha256']:raise ValueError('文件或导入配置已变化，请重新预览')
    if not result['can_import']:raise ValueError('目录存在无效行或没有可导入记录，请修正后重新预览')
    from .venue_quality import VenueQuality
    return VenueQuality(store).import_catalog(result['title'],result['entries'],import_metadata={'source_import':result['receipt']},
        preserve_distinct_identities=result['receipt']['format']=='clarivate_jcr_csv')


def prepare_batch(files,*,defaults,title=''):
    """One atomic catalog for a bounded collection of native JCR CSV exports."""
    if not isinstance(files,list) or not 1<=len(files)<=50:raise ValueError('每批选择 1–50 份 JCR CSV')
    if sum(len(data) for _,data in files)>MAX_BYTES:raise ValueError('批量 JCR 文件合计最多 8 MB')
    files=sorted(files,key=lambda f:(f[0],hashlib.sha256(f[1]).hexdigest()))
    if len({name for name,_ in files})!=len(files):raise ValueError('批量导入文件名不能重复')
    results=[];years=set()
    for name,data in files:
        info=inspect(name,data)
        if info['format']!='clarivate_jcr_csv':raise ValueError(f'{name} 不是带筛选说明的 JCR 原始 CSV，请使用单文件字段映射')
        years.add(info['source_year'])
        results.append(prepare(name,data,profile='jcr',mapping=info['mapping'],defaults=defaults,title=title or 'JCR native batch'))
    if len(years)!=1:raise ValueError('一批 JCR 文件的指标年份必须一致')
    title=title.strip() or f'JCR {next(iter(years))} 原始导出合并目录'
    if not 1<=len(title)<=150:raise ValueError('目录名称需要 1–150 字符')
    entries=[e for r in results for e in r['entries']]
    if len(entries)>50000:raise ValueError('批量目录最多 50000 条评价')
    from .venue_quality import name_key
    groups={};conflicts=[];duplicates=0
    for e in entries:
        key=(name_key(e['venue']),e['year'],name_key(e['category']))
        if key in groups:
            old=groups[key]
            if old['rank']!=e['rank'] or (old['issns'] and e['issns'] and not set(old['issns']).intersection(e['issns'])):
                conflicts.append({'venue':e['venue'],'category':e['category'],'sources':[old['source_locator'],e['source_locator']]})
            else:duplicates+=1
        else:groups[key]=e
    receipt={'format':'clarivate_jcr_batch','source_year':next(iter(years)),'title':title,
        'files':[r['receipt'] for r in results],
        'identity_policy':'Distinct same-name, disjoint-ISSN identities remain separate; name-only matches are ambiguous.',
        'scope':'Original export observations preserved; repeated observations are not collapsed into best quartiles.'}
    errors=[{'file':r['receipt']['filename'],**e} for r in results for e in r['errors']]
    total_errors=sum(r['error_count'] for r in results)
    warnings=[{'file':r['receipt']['filename'],**w} for r in results for w in r['warnings']]
    return {'title':title,'entries':entries,'receipt':receipt,
        'preview_sha256':digest({'receipt':receipt,'entries':entries,'errors':errors,'conflicts':conflicts}),
        'file_count':len(files),'total_rows':sum(r['total_rows'] for r in results),'valid_rows':sum(r['valid_rows'] for r in results),
        'rating_count':len(entries),'error_count':total_errors,'errors':errors[:20],
        'conflict_count':len(conflicts),'conflicts':conflicts[:20],'duplicate_observations':duplicates,
        'warning_count':sum(r['warning_count'] for r in results),'warnings':warnings[:20],
        'sample':entries[:10],'can_import':bool(entries) and not total_errors and not conflicts}


def preview_batch(*args,**kwargs):
    return {k:v for k,v in prepare_batch(*args,**kwargs).items() if k!='entries'}


def commit_batch(store,files,*,preview_sha256,**options):
    result=prepare_batch(files,**options)
    if result['preview_sha256']!=preview_sha256:raise ValueError('文件或配置变化，请重新预览批量目录')
    if not result['can_import']:raise ValueError('批量目录存在错误或冲突，本次未导入任何文件')
    from .venue_quality import VenueQuality
    return VenueQuality(store).import_catalog(result['title'],result['entries'],import_metadata={'source_import':result['receipt']},preserve_distinct_identities=True)
