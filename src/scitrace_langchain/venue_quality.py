"""Versioned venue signals, never an inferred paper-quality certification."""
from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


FILTERS = {'all', 'ccf_a', 'ccf_ab', 'ccf_abc', 'scie', 'jcr_q1', 'jcr_q12', 'cas_1', 'cas_12'}
RANKS = {'CCF': {'A', 'B', 'C'}, 'SCIE': {'indexed'}, 'JCR': {'Q1', 'Q2', 'Q3', 'Q4'}, 'CAS': {'1', '2', '3', '4'}}


def name_key(value):
    return ' '.join(re.findall(r'[a-z0-9\u3400-\u9fff]+', str(value).casefold().replace('&', ' and ')))


def validate_entries(entries):
    if not isinstance(entries, list) or not 1 <= len(entries) <= 50000:
        raise ValueError('等级目录每次应包含 1–50000 条记录')
    cleaned = []
    allowed = {'scheme', 'venue', 'aliases', 'issns', 'publication_type', 'rank', 'year', 'category', 'edition', 'source_url', 'checked_at',
               'release_year','official_url','bibliography_url','acronym','publisher','source_locator','source_record','identifier_warnings'}
    for item in entries:
        if not isinstance(item, dict) or set(item) - allowed:
            raise ValueError('等级记录包含不支持的字段')
        scheme = item.get('scheme')
        if not isinstance(scheme,str) or scheme not in RANKS or not isinstance(item.get('rank'),str) or item['rank'] not in RANKS[scheme]:
            raise ValueError('等级体系或级别无效；SCI 收录请使用 SCIE/indexed，分区请区分 JCR 和 CAS')
        for key in ('venue', 'edition', 'source_url', 'checked_at'):
            if not isinstance(item.get(key), str) or not 1 <= len(item[key].strip()) <= 500:
                raise ValueError('等级目录必须包含名称、版本、来源 URL 和核对日期')
        if not name_key(item['venue']) or item.get('publication_type') not in {'journal', 'conference'}:
            raise ValueError('等级记录的渠道名称或类型无效')
        if scheme != 'CCF' and item['publication_type'] != 'journal':
            raise ValueError('SCIE/JCR/CAS 只用于期刊记录')
        if 'source_record' in item:
            record=item['source_record']
            if not isinstance(record,dict) or len(record)>80 or any(not isinstance(k,str) or not 1<=len(k)<=200 or not isinstance(v,str) or len(v)>4000 for k,v in record.items()):
                raise ValueError('原始来源记录必须是有界的文本字段对象')
        if 'identifier_warnings' in item:
            warnings=item['identifier_warnings']
            if not isinstance(warnings,list) or len(warnings)>8 or any(not isinstance(w,dict) or set(w)!={'field','value','reason'} or any(not isinstance(v,str) or len(v)>100 for v in w.values()) for w in warnings):
                raise ValueError('ISSN 核对标记格式无效')
        if type(item.get('year')) is not int or not 1900 <= item['year'] <= 2100:
            raise ValueError('等级目录需指定 1900–2100 年的目录/指标年份')
        category = item.get('category', '')
        if not isinstance(category, str) or len(category) > 200 or (scheme in {'JCR', 'CAS'} and not category.strip()):
            raise ValueError('JCR/CAS 分区需要明确学科类别（CAS 请注明大类或小类）')
        try:
            stamp = date.fromisoformat(item['checked_at'])
            source = urlsplit(item['source_url'])
            valid_source = source.scheme == 'https' and source.hostname and not source.username and not source.password
        except ValueError:
            valid_source = False
        if not valid_source or stamp > date.today():
            raise ValueError('来源必须是 HTTPS URL，核对日期必须有效且不晚于今天')
        if 'release_year' in item and (type(item['release_year']) is not int or not 1900 <= item['release_year'] <= 2101):
            raise ValueError('发布年份无效；它与指标年份分开保存')
        for key in ('official_url','bibliography_url','acronym','publisher','source_locator'):
            if key in item and (not isinstance(item[key],str) or len(item[key])>1000):raise ValueError('渠道元数据字段无效')
        for key in ('official_url','bibliography_url'):
            if item.get(key):
                try:
                    link=urlsplit(item[key])
                    if len(item[key])>1000 or link.scheme not in {'http','https'} or not link.hostname or link.username or link.password:raise ValueError()
                except (ValueError,TypeError):raise ValueError('渠道链接必须是无凭据的 HTTP/HTTPS URL') from None
        if any('REPLACE WITH' in str(item.get(k,'')) for k in ('venue','category','edition')):
            raise ValueError('格式示例中的占位字段必须替换为真实数据')
        aliases, issns = item.get('aliases', []), item.get('issns', [])
        if not isinstance(aliases, list) or len(aliases) > 15 or any(not isinstance(a, str) or not 2 <= len(a.strip()) <= 300 or not name_key(a) for a in aliases):
            raise ValueError('每条目录最多 15 个完整名称别名')
        if not isinstance(issns, list) or len(issns) > 8 or any(not isinstance(i, str) or not re.fullmatch(r'\d{4}-\d{3}[\dXx]', i) for i in issns):
            raise ValueError('ISSN 格式应为 1234-567X')
        cleaned.append({**item, 'venue': item['venue'].strip(), 'aliases': aliases, 'issns': [i.upper() for i in issns], 'category': category.strip()})
    return cleaned


class VenueQuality:
    """Compatibility facade; comparisons now use normalized, indexed SQLite tables."""
    def __init__(self, store):
        from .venue_database import VenueDatabase
        self.store=store
        self.database=VenueDatabase(store)

    def catalogs(self):
        return [self.database.catalog(c['id']) for c in self.database.summaries(False)]

    def summaries(self):
        return self.database.summaries()

    def import_catalog(self,title,entries,*,import_metadata=None,preserve_distinct_identities=False):
        if not isinstance(title,str) or not 1<=len(title.strip())<=150:
            raise ValueError('目录名称需要 1–150 字符')
        entries=validate_entries(entries)
        if len(json.dumps(entries,ensure_ascii=False).encode())>80_000_000:
            raise ValueError('展开后的等级目录过大，请拆分后导入')
        return self.database.import_catalog(title.strip(),entries,metadata=import_metadata,preserve_distinct_identities=preserve_distinct_identities)

    def signals(self,paper,catalogs=None,*,year=None,category=''):
        ids=[c['id'] for c in catalogs] if catalogs is not None else None
        return self.database.compare(paper,year=year,category=category,catalog_ids=ids)['signals']


def accepts(signals, quality_filter):
    if quality_filter not in FILTERS:
        raise ValueError('不支持的等级筛选')
    if quality_filter == 'all':
        return True
    scheme, allowed = {
        'ccf_a': ('CCF', {'A'}), 'ccf_ab': ('CCF', {'A', 'B'}), 'ccf_abc': ('CCF', {'A', 'B', 'C'}),
        'scie': ('SCIE', {'indexed'}), 'jcr_q1': ('JCR', {'Q1'}), 'jcr_q12': ('JCR', {'Q1', 'Q2'}),
        'cas_1': ('CAS', {'1'}), 'cas_12': ('CAS', {'1', '2'})}[quality_filter]
    rows = [s for s in signals if s['scheme'] == scheme]
    # With no explicit category, all matched categories must pass (conservative).
    return bool(rows) and all(s['status'] == 'matched_catalog' and s['rank'] in allowed for s in rows)
