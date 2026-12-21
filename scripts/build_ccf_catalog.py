"""Extract the fixed public CCF 2026 PDF; pdfplumber is an optional developer dependency.

Download URL and SHA are pinned below. This script never downloads automatically.
Usage: python scripts/build_ccf_catalog.py --pdf /path/ccf2026.pdf
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

SHA='271b630b576bf8a4f802e767f5694caded93680e22b3a19bef7902591c45c1d3'
SOURCE='https://www.ccf.org.cn/Academic_Evaluation/By_category/'
MIRROR='https://ai.ucas.ac.cn/index.php/zh-cn/jxjy/fzpy1/7675-ccf-2026?fid=lwspU6LSnbE%2FIHR13wtFZA%3D%3D&task=down'


def extract(path):
    import pdfplumber
    if hashlib.sha256(path.read_bytes()).hexdigest()!=SHA:
        raise ValueError('Source PDF differs from the pinned university mirror; review before updating the parser')
    kind=category=rank='';entries=[];groups=Counter();last={}
    clean=lambda s:' '.join((s or '').split())
    with pdfplumber.open(path) as pdf:
        if len(pdf.pages)!=72:raise ValueError('Unexpected source page count')
        for n,page in enumerate(pdf.pages[1:],2):
            text=page.extract_text(x_tolerance=1) or ''
            if '中国计算机学会推荐国际学术' in text:
                kind='journal' if '中国计算机学会推荐国际学术期刊' in text else 'conference'
                m=re.search(r'[（(]([^）)\n]+)[）)]',text)
                if not m:raise ValueError(f'Missing category on page {n}')
                category=m.group(1)
            m=re.search(r'[一二三]、\s*([ABC])\s*类',text)
            if m:rank=m.group(1)
            tables=page.find_tables({'text_x_tolerance':1})
            if len(tables)!=1:raise ValueError(f'Expected one table on page {n}')
            for row in tables[0].extract(x_tolerance=1):
                if not row or not re.fullmatch(r'\d+',str(row[0]).strip()):continue
                if len(row)!=5 or not all((kind,category,rank)):raise ValueError(f'Invalid table row on page {n}')
                g=(kind,category,rank);number=int(row[0])
                if number!=last.get(g,0)+1:raise ValueError(f'Nonconsecutive table rows {g}: {number}')
                last[g]=number
                rawname=clean(row[2]);name=re.split(r'[（(]原\s*',rawname)[0].strip()
                abbr=re.split(r'[（(]原\s*',clean(row[1]))[0].strip().replace('- ','')
                aliases=[]
                if len(abbr)>=2 and abbr.casefold()!=name.casefold():aliases.append(abbr)
                entry={'scheme':'CCF','venue':name,'aliases':aliases,'issns':[],
                    'acronym':abbr,'publisher':clean(row[3]),'official_url':'',
                    'bibliography_url':re.sub(r'\s+','',row[4] or ''),'publication_type':kind,
                    'rank':rank,'year':2026,'release_year':2026,'category':category,
                    'edition':'CCF 第七版（2026），国科大公开附件快照',
                    'source_url':SOURCE,'checked_at':'2026-10-19','source_locator':f'PDF page {n}, row {number}'}
                entries.append(entry);groups[kind]+=1
    if len(entries)!=681 or groups!={'journal':295,'conference':386} or len(last)!=60:
        raise ValueError(f'Unexpected extraction counts: {len(entries)}, {groups}, groups={len(last)}')
    return {'title':'CCF 第七版 2026：681 条期刊与会议评价记录',
        'scope':'Extracted from the CCF document mirrored by UCAS, 10 subject areas. Venue recommendation only; no inferred SCIE/JCR data, ISSNs or publisher/conference homepages. CCF conference guidance applies to Full/Regular papers; article subtype is not inferred.',
        'source_url':SOURCE,'source_document_url':MIRROR,'source_document_sha256':SHA,
        'mirror_page':'https://ai.ucas.ac.cn/index.php/zh-cn/jxjy/fzpy1/7675-ccf-2026',
        'extraction':{'pages':72,'records':681,'journals':295,'conferences':386,'groups':60,
            'method':'pdfplumber ruled tables, x_tolerance=1, consecutive row checks; selected pages visually checked'},
        'entries':entries}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pdf',type=Path,required=True)
    parser.add_argument('--output',type=Path,default=Path(__file__).resolve().parents[1]/'src/scitrace_langchain/data/ccf_2026.json')
    args=parser.parse_args();value=extract(args.pdf)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'records':len(value['entries']),'output':str(args.output.resolve())}))
