"""Explicit JSON/CSV ingestion. No inferred ranking, spreadsheet execution or URL fetch."""
import csv
import io
import json

from .venue_quality import validate_entries

MAX_BYTES=10_000_000


def read_catalog(filename,text,*,title='',defaults=None):
    if not isinstance(text,str) or len(text.encode('utf-8'))>MAX_BYTES:raise ValueError('目录文件最多 10 MB')
    defaults=defaults or {}
    if not isinstance(defaults,dict):raise ValueError('目录默认字段需为对象')
    if filename.lower().endswith('.json'):
        try:value=json.loads(text.lstrip('\ufeff'))
        except (ValueError,RecursionError):raise ValueError('目录 JSON 格式无效') from None
        if not isinstance(value,dict) or not isinstance(value.get('entries'),list):raise ValueError('目录 JSON 需要 title 和 entries')
        embedded=value.get('defaults',{})
        if not isinstance(embedded,dict):raise ValueError('defaults 必须为对象')
        defaults={**defaults,**embedded};rows=value['entries'];title=title or value.get('title','')
    elif filename.lower().endswith('.csv'):
        # Canonical column names; do not guess positional mappings for proprietary exports.
        stream=io.StringIO(text.lstrip('\ufeff'),newline='')
        reader=csv.DictReader(stream)
        if not reader.fieldnames or 'venue' not in reader.fieldnames:raise ValueError('CSV 需要 venue 列；请先将导出字段映射为提供的标准列名')
        rows=[]
        try:
            for i,row in enumerate(reader,2):
                if i>50001:raise ValueError('目录每次最多 50000 条')
                if None in row:raise ValueError(f'CSV 第 {i} 行列数不正确')
                e={k:v.strip() for k,v in row.items() if v is not None and v.strip()}
                for key in ('year','release_year'):
                    if key in e:
                        try:e[key]=int(e[key])
                        except ValueError:raise ValueError(f'CSV 第 {i} 行年份无效') from None
                for key in ('aliases','issns'):
                    if key in e:e[key]=[v.strip() for v in e[key].split('|') if v.strip()]
                rows.append(e)
        except csv.Error:raise ValueError('CSV 解析失败，请按模板保存为 UTF-8') from None
        title=title or filename
    else:raise ValueError('仅支持 UTF-8 JSON 或 CSV 目录文件')
    if not isinstance(title,str) or not 1<=len(title.strip())<=150:raise ValueError('目录名称需要 1–150 字符')
    expanded=[]
    for i,row in enumerate(rows,1):
        if not isinstance(row,dict):raise ValueError(f'第 {i} 条目录记录不是对象')
        try:expanded.extend(validate_entries([{**defaults,**row}]))
        except ValueError as exc:raise ValueError(f'第 {i} 条记录：{exc}') from None
        if len(expanded)>50000:raise ValueError('目录每次最多 50000 条')
    if not expanded:raise ValueError('目录不能为空')
    return title.strip(),expanded
