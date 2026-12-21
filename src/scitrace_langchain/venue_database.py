"""Indexed, source-versioned venue lookup. No web fetch or model-based rank guesses."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re

from .documents import digest
from .store import now
from .venue_schema import SCHEMA


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def entry_hash(entries):
    # Keep compatibility with v0.11 catalog receipt hashes.
    return hashlib.sha256(json.dumps(entries, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class VenueDatabase:
    def __init__(self, store):
        self.store = store
        with store.connect() as db:
            db.executescript(SCHEMA)
        self._bootstrap()

    def _bootstrap(self):
        from .venue_quality import validate_entries
        path = Path(__file__).with_name('data') / 'ccf_2026.json'
        if path.exists():
            seed = json.loads(path.read_text(encoding='utf-8'))
            ident = 'builtin_ccf_2026_' + entry_hash(seed['entries'])[:12]
            with self.store.connect() as db:
                exists = db.execute('SELECT 1 FROM venue_catalogs WHERE id=?', (ident,)).fetchone()
            if not exists:
                self.import_catalog(seed['title'], validate_entries(seed['entries']),
                    provenance='official_catalog_university_mirror', catalog_id=ident,
                    metadata={k:v for k,v in seed.items() if k not in {'title','entries'}})
        # Existing immutable user catalogs are migrated once, without replacing records.
        with self.store.connect() as db:
            legacy = db.execute("SELECT r.id FROM records r LEFT JOIN venue_catalogs c ON c.id=r.id WHERE r.kind='venue_catalog' AND c.id IS NULL").fetchall()
        for row in legacy:
            value = self.store.get(row['id'])
            if value.get('entries'):
                self.import_catalog(value['title'], validate_entries(value['entries']), catalog_id=value['id'],
                    provenance='user_supplied_not_independently_verified', metadata={'migration':'v0.11 immutable catalog'}, legacy=True)

    def summaries(self, include_inactive=True):
        with self.store.connect() as db:
            rows = db.execute('SELECT * FROM venue_catalogs '+('' if include_inactive else 'WHERE active=1 ')+'ORDER BY created,id').fetchall()
        return [{**dict(r), 'active':bool(r['active']), 'metadata':json.loads(r['metadata'])} for r in rows]

    def active_ids(self):
        return [s['id'] for s in self.summaries(False)]

    def catalog(self, ident):
        with self.store.connect() as db:
            row = db.execute('SELECT * FROM venue_catalogs WHERE id=?',(ident,)).fetchone()
            if row is None:raise ValueError('渠道目录不存在')
            entries = db.execute('SELECT payload,sha256 FROM venue_ratings WHERE catalog_id=? ORDER BY ordinal',(ident,)).fetchall()
        values = [self._payload(r) for r in entries]
        if entry_hash(values) != row['sha256']:raise ValueError('目录内容哈希不一致')
        return {**dict(row), 'active':bool(row['active']), 'metadata':json.loads(row['metadata']), 'entries':values}

    @staticmethod
    def _payload(row):
        value = json.loads(row['payload'])
        if digest(value) != row['sha256']:raise ValueError('渠道数据库记录完整性核对失败')
        return value

    def import_catalog(self,title,entries,*,provenance='user_supplied_not_independently_verified',catalog_id=None,metadata=None,legacy=False,preserve_distinct_identities=False):
        from .venue_quality import name_key
        sha = entry_hash(entries)
        ident = catalog_id or 'venue_catalog_' + digest({'title':title,'entries':entries})[:28]
        metadata = dict(metadata or {})
        identity_warnings=[]
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM venue_catalogs WHERE id=?',(ident,)).fetchone()
            if existing:
                if existing['sha256'] != sha:raise ValueError('相同目录 ID 的内容不同，禁止覆盖历史')
                return {**dict(existing),'active':bool(existing['active']),'metadata':json.loads(existing['metadata']),'duplicate':True}
            # End this explicit transaction so Store._event can take the same write lock.
            db.commit()
            receipt = {'id':ident,'title':title,'sha256':sha,'entry_count':len(entries),'provenance':provenance,
                'scope':'Versioned venue assertions; not single-paper quality certification.'}
            self.store._event(db, 'venue_catalog_migration' if legacy else 'venue_catalog',
                {'id':ident,'payload_sha256':digest(receipt),'catalog_sha256':sha})
            # A concurrent idempotent importer may have completed while acquiring the lock.
            if db.execute('SELECT 1 FROM venue_catalogs WHERE id=?',(ident,)).fetchone():
                db.rollback()
                return {**self.catalog(ident),'duplicate':True}
            db.execute('INSERT INTO venue_catalogs VALUES(?,?,?,?,?,?,?,?)',
                (ident,title,sha,provenance,now(),len(entries),1,encoded(metadata)))
            if not legacy:
                db.execute('INSERT INTO records VALUES(?,?,?,?)',(ident,'venue_catalog',now(),encoded(receipt)))
            for ordinal,e in enumerate(entries):
                kind=e['publication_type'];key=name_key(e['venue']);issns=e.get('issns',[])
                by_id=set()
                if issns:
                    marks=','.join('?' for _ in issns)
                    by_id={r[0] for r in db.execute('SELECT DISTINCT i.venue_id FROM venue_identifiers i JOIN venues v ON v.id=i.venue_id WHERE v.kind=? AND i.scheme=\'ISSN\' AND i.value IN ('+marks+')',[kind,*issns])}
                if len(by_id)>1:raise ValueError('导入的 ISSN 指向多个渠道，请先处理标识符冲突；本次未写入')
                by_name=[r[0] for r in db.execute('SELECT id FROM venues WHERE kind=? AND name_key=?',(kind,key))]
                if by_id and by_name and not by_id.intersection(by_name):raise ValueError('ISSN 与完整名称指向不同渠道；本次未写入')
                vid=next(iter(by_id),None) or (by_name[0] if len(by_name)==1 else None)
                distinct=False
                if len(by_name)>1 and not by_id:
                    if preserve_distinct_identities and issns:distinct=True
                    else:raise ValueError('同名渠道身份不明确，请提供 ISSN')
                if vid and issns:
                    old={r[0] for r in db.execute("SELECT value FROM venue_identifiers WHERE venue_id=? AND scheme='ISSN'",(vid,))}
                    if old and not old.intersection(issns):
                        if preserve_distinct_identities:vid=None;distinct=True
                        else:raise ValueError('同名渠道的 ISSN 不相交，请明确名称或标识符，禁止自动合并：'+e['venue'])
                if not vid:
                    identity={'kind':kind,'name':key}
                    if distinct:
                        identity['issns']=sorted(issns)
                        identity_warnings.append({'venue':e['venue'],'incoming_issns':issns,'existing_venue_ids':by_name,
                            'source_locator':e.get('source_locator',''),'resolution':'kept_separate_not_merged'})
                    vid='venue_'+digest(identity)[:24]
                    db.execute('INSERT INTO venues VALUES(?,?,?,?,?,?,?,?)',(vid,kind,e['venue'],key,e.get('acronym',''),e.get('publisher',''),e.get('official_url',''),e.get('bibliography_url','')))
                names=[e['venue'],*e.get('aliases',[])]
                if e.get('acronym'):names.append(e['acronym'])
                for name in names:
                    db.execute('INSERT OR IGNORE INTO venue_names VALUES(?,?,?,?)',(vid,ident,name,name_key(name)))
                for value in issns:
                    db.execute('INSERT OR IGNORE INTO venue_identifiers VALUES(?,?,?,?)',(vid,ident,'ISSN',value))
                db.execute('INSERT INTO venue_ratings VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (ident,ordinal,vid,e['scheme'],e['rank'],e['year'],e.get('release_year'),e.get('category',''),name_key(e.get('category','')),encoded(e),digest(e)))
            if identity_warnings:
                metadata['identity_warnings']=identity_warnings
                db.execute('UPDATE venue_catalogs SET metadata=? WHERE id=?',(encoded(metadata),ident))
        return {**receipt,'active':True,'metadata':metadata,'duplicate':False}

    def set_active(self,ident,active):
        with self.store.connect() as db:
            row=db.execute('SELECT active FROM venue_catalogs WHERE id=?',(ident,)).fetchone()
            if not row:raise ValueError('渠道目录不存在')
            self.store._event(db,'venue_catalog_state',{'id':ident,'active':active})
            db.execute('UPDATE venue_catalogs SET active=? WHERE id=?',(int(active),ident))
        return {'id':ident,'active':active,'history_preserved':True}

    def has_scheme(self,scheme,*,year=None,category='',catalog_ids=None):
        from .venue_quality import name_key
        ids=self.active_ids() if catalog_ids is None else catalog_ids
        if not ids:return False
        where=['scheme=?','catalog_id IN ('+','.join('?' for _ in ids)+')'];args=[scheme,*ids]
        if year:where.append('metric_year=?');args.append(year)
        if category:where.append('category_key=?');args.append(name_key(category))
        with self.store.connect() as db:return bool(db.execute('SELECT 1 FROM venue_ratings WHERE '+' AND '.join(where)+' LIMIT 1',args).fetchone())

    def compare(self,paper,*,year=None,category='',catalog_ids=None):
        from .venue_quality import name_key
        ids=self.active_ids() if catalog_ids is None else list(catalog_ids)
        base={'status':'unmatched','venue_id':None,'signals':[],'candidates':[], 'catalog_ids':ids,
            'year':year,'category':category,'scope':'Channel metadata matching only; not peer review, paper correctness or retraction verification.'}
        kind={'journal-article':'journal','proceedings-article':'conference'}.get(paper.get('publication_type'))
        if not kind:return {**base,'status':'unsupported_publication_type'}
        key=name_key(paper.get('venue',''))
        # Do not turn proceedings subtracks into main-track recommendations.
        if kind=='conference':
            if re.search(r'\b(workshops?|findings|companion|demo|short papers?)\b',key):return {**base,'status':'conference_subtrack_not_verified'}
            key=re.sub(r'^\d{4}\s+','',key)
            key=re.sub(r'^proceedings of (?:the )?','',key)
            key=re.sub(r'^\d{4}\s+','',key)
            key=re.sub(r'^\d+(?:st|nd|rd|th)\s+','',key)
        if not ids:return base
        marks=','.join('?' for _ in ids)
        with self.store.connect() as db:
            names={r[0] for r in db.execute('SELECT DISTINCT n.venue_id FROM venue_names n JOIN venues v ON v.id=n.venue_id WHERE v.kind=? AND n.name_key=? AND n.catalog_id IN ('+marks+')',[kind,key,*ids])}
            identifiers=set()
            issns=[i.upper() for i in paper.get('issns',[]) if isinstance(i,str)]
            if issns:
                imarks=','.join('?' for _ in issns)
                identifiers={r[0] for r in db.execute('SELECT DISTINCT i.venue_id FROM venue_identifiers i JOIN venues v ON v.id=i.venue_id WHERE v.kind=? AND i.scheme=\'ISSN\' AND i.value IN ('+imarks+') AND i.catalog_id IN ('+marks+')',[kind,*issns,*ids])}
            possible=identifiers or names
            if identifiers and names and not identifiers.issubset(names):
                possible=identifiers|names;state='identifier_name_conflict'
            elif len(possible)>1:state='ambiguous'
            else:state='matched' if possible else 'unmatched'
            if issns and not identifiers and len(names)==1:
                registered={r[0] for r in db.execute('SELECT value FROM venue_identifiers WHERE venue_id=? AND catalog_id IN ('+marks+')',[next(iter(names)),*ids])}
                if registered and not registered.intersection(issns):state='identifier_name_conflict'
            candidates=[dict(db.execute('SELECT * FROM venues WHERE id=?',(vid,)).fetchone()) for vid in sorted(possible)]
            if state!='matched':return {**base,'status':state,'candidates':candidates}
            vid=next(iter(possible))
            where=['r.venue_id=?','r.catalog_id IN ('+marks+')'];args=[vid,*ids]
            if year:where.append('r.metric_year=?');args.append(year)
            if category:where.append('r.category_key=?');args.append(name_key(category))
            rows=db.execute('SELECT r.*,c.sha256 AS catalog_sha256,c.provenance FROM venue_ratings r JOIN venue_catalogs c ON c.id=r.catalog_id WHERE '+' AND '.join(where),args).fetchall()
        groups=defaultdict(list)
        for row in rows:
            e=self._payload(row)
            if (e['scheme'],e['rank'],e['year'],name_key(e.get('category',''))) != (row['scheme'],row['rank'],row['metric_year'],row['category_key']):raise ValueError('渠道评价索引与原始记录不一致')
            signal={**e,'venue_id':vid,'catalog_id':row['catalog_id'],'catalog_sha256':row['catalog_sha256'],
                'provenance':row['provenance'],'match_basis':'ISSN' if identifiers else 'exact_name',
                'scope':'venue_signal_only_not_paper_certification'}
            groups[(e['scheme'],name_key(e.get('category','')))].append(signal)
        signals=[]
        for group in groups.values():
            latest=max(e['year'] for e in group);current=[e for e in group if e['year']==latest]
            conflict=len({e['rank'] for e in current})>1
            signals.extend([{**e,'status':'conflicting_catalogs' if conflict else 'matched_catalog'} for e in current])
        return {**base,'status':'matched' if signals else 'matched_venue_no_rating_for_filters',
            'venue_id':vid,'candidates':candidates,'match_basis':'ISSN' if identifiers else 'exact_name','signals':signals}

    def save_checks(self,papers_and_checks,*,search_id=None,search_record=None):
        values=[]
        for paper,check in papers_and_checks:
            # Stored search presentation fields are not a new provider metadata version.
            paper={k:v for k,v in paper.items() if k not in {'quality_signals','quality_match_status','quality_check_id',
                'concept_matches','selection_reasons','screening','relation','related_direction_ids','agent_screening'}}
            pid='venue_paper_'+digest(paper)[:28]
            value={'paper_id':pid,**check};cid='venue_check_'+digest(value)[:28]
            values.append((paper,pid,value,cid))
        if not values and search_record is None:return []
        receipt=None
        if search_record is not None:
            by_doi={p.get('doi',''):cid for p,_,_,cid in values}
            for p in [*search_record['papers'],*search_record.get('related_papers',[])]:p['quality_check_id']=by_doi[p['doi']]
            receipt={**search_record,'id':search_id}
        event={'search_id':search_id,'checks':{cid:digest(v) for _,_,v,cid in values}}
        if receipt:event.update(id=search_id,payload_sha256=digest(receipt))
        with self.store.connect() as db:
            self.store._event(db,'venue_comparison_batch',event)
            for p,pid,value,cid in values:
                db.execute('INSERT OR IGNORE INTO venue_papers VALUES(?,?,?,?,?,?,?)',(pid,p.get('doi',''),p.get('title',''),p.get('venue',''),p.get('publication_type',''),encoded(p),digest(p)))
                db.execute('INSERT OR IGNORE INTO venue_checks VALUES(?,?,?,?,?,?)',(cid,pid,now(),value['status'],encoded(value),digest(value)))
                if search_id:db.execute('INSERT OR IGNORE INTO venue_search_checks VALUES(?,?)',(search_id,cid))
            if receipt:db.execute('INSERT INTO records VALUES(?,?,?,?)',(search_id,'paper_search',now(),encoded(receipt)))
        return [cid for _,_,_,cid in values]

    def check(self,ident):
        with self.store.connect() as db:
            row=db.execute('SELECT * FROM venue_checks WHERE id=?',(ident,)).fetchone()
            if row is None:raise ValueError('论文比对记录不存在')
            value=self._payload(row)
            p=db.execute('SELECT * FROM venue_papers WHERE id=?',(row['paper_id'],)).fetchone()
            paper=self._payload(p)
        return {'id':ident,'created':row['created'],'paper':paper,**value}

    def recompare_search(self,search):
        ids=self.active_ids();pairs=[(p,self.compare(p,catalog_ids=ids)) for p in [*search['papers'],*search.get('related_papers',[])]]
        checks=self.save_checks(pairs,search_id=search['id'])
        return {'search_id':search['id'],'checks':[self.check(i) for i in checks],
            'scope':'New comparisons for previously displayed papers only. Original search results unchanged; no model or external search.'}

    def browse(self,*,query='',scheme='',rank='',year=None,kind='',limit=20,offset=0):
        from .venue_quality import name_key
        if not isinstance(query,str) or len(query)>200 or not 1<=limit<=100 or not 0<=offset<=1_000_000:raise ValueError('渠道查询参数无效')
        if scheme not in {'','CCF','SCIE','JCR','CAS'} or kind not in {'','journal','conference'}:raise ValueError('体系或渠道类型无效')
        where=['c.active=1'];args=[]
        if query:
            where.append("(EXISTS(SELECT 1 FROM venue_names n JOIN venue_catalogs nc ON nc.id=n.catalog_id WHERE n.venue_id=v.id AND nc.active=1 AND instr(n.name_key,?)>0) OR EXISTS(SELECT 1 FROM venue_identifiers i JOIN venue_catalogs ic ON ic.id=i.catalog_id WHERE i.venue_id=v.id AND ic.active=1 AND instr(i.value,?)>0))")
            args.extend([name_key(query),query.strip().upper()])
        for field,value in [('r.scheme',scheme),('r.rank',rank),('r.metric_year',year),('v.kind',kind)]:
            if value is not None and value!='':where.append(field+'=?');args.append(value)
        sql=' FROM venues v JOIN venue_ratings r ON r.venue_id=v.id JOIN venue_catalogs c ON c.id=r.catalog_id WHERE '+' AND '.join(where)
        with self.store.connect() as db:
            count=db.execute('SELECT count(DISTINCT v.id)'+sql,args).fetchone()[0]
            rows=db.execute('SELECT DISTINCT v.*'+sql+' ORDER BY v.name LIMIT ? OFFSET ?',[*args,limit,offset]).fetchall()
        return {'items':[self.detail(row['id']) for row in rows],'total':count,'limit':limit,'offset':offset,
            'scope':'Catalog-entry browsing, not a paper ranking. Historical rows may appear unless a year is specified.'}

    def detail(self,ident):
        with self.store.connect() as db:
            row=db.execute('SELECT * FROM venues WHERE id=?',(ident,)).fetchone()
            if row is None:raise ValueError('渠道不存在')
            names=db.execute('SELECT n.* FROM venue_names n JOIN venue_catalogs c ON c.id=n.catalog_id WHERE n.venue_id=? AND c.active=1',(ident,)).fetchall()
            ids=db.execute('SELECT i.* FROM venue_identifiers i JOIN venue_catalogs c ON c.id=i.catalog_id WHERE i.venue_id=? AND c.active=1',(ident,)).fetchall()
            ratings=db.execute('SELECT r.*,c.provenance,c.title AS catalog_title,c.sha256 AS catalog_sha256 FROM venue_ratings r JOIN venue_catalogs c ON c.id=r.catalog_id WHERE r.venue_id=? AND c.active=1 ORDER BY r.scheme,r.metric_year DESC,r.category',(ident,)).fetchall()
        values=[{**self._payload(r),'catalog_id':r['catalog_id'],'catalog_sha256':r['catalog_sha256'],'provenance':r['provenance']} for r in ratings]
        metadata={}
        for key in ('official_url','bibliography_url','publisher','acronym'):
            choices={e[key] for e in values if e.get(key)}
            metadata[key]=next(iter(choices)) if len(choices)==1 else ''
            if len(choices)>1:metadata[key+'_conflicts']=sorted(choices)
        return {**dict(row),**metadata,'names':[dict(n) for n in names],'identifiers':[dict(i) for i in ids],
            'ratings':values}

    def stats(self):
        with self.store.connect() as db:
            counts={t:db.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ('venues','venue_catalogs','venue_ratings','venue_identifiers','venue_papers','venue_checks')}
            coverage=[dict(r) for r in db.execute('SELECT r.scheme,r.metric_year AS year,r.rank,count(*) AS records,count(DISTINCT r.venue_id) AS venues FROM venue_ratings r JOIN venue_catalogs c ON c.id=r.catalog_id WHERE c.active=1 GROUP BY r.scheme,r.metric_year,r.rank ORDER BY r.scheme,r.metric_year DESC,r.rank')]
            allocated=db.execute('PRAGMA page_count').fetchone()[0]*db.execute('PRAGMA page_size').fetchone()[0]
        return {'schema_version':1,'counts':counts,'coverage':coverage,'catalogs':self.summaries(),
            'storage':{'workspace_db_bytes':allocated,'scope':'Entire workspace SQLite allocation, including documents and history; not venue tables alone.'},
            'pending_schemes':[s for s in ('SCIE','JCR') if not any(r['scheme']==s for r in coverage)],
            'scope':'Local catalog coverage; missing data is not evidence of a low-quality or unindexed venue.'}

    def integrity(self):
        with self.store.connect() as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('SQLite 完整性检查失败')
            if db.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('渠道数据存在孤立关联')
            ratings=db.execute('SELECT * FROM venue_ratings').fetchall()
            checks=db.execute('SELECT payload,sha256 FROM venue_checks').fetchall()
            papers=db.execute('SELECT payload,sha256 FROM venue_papers').fetchall()
        for row in [*ratings,*checks,*papers]:self._payload(row)
        from .venue_quality import name_key
        for row in ratings:
            value=self._payload(row)
            if (value['scheme'],value['rank'],value['year'],name_key(value.get('category',''))) != (row['scheme'],row['rank'],row['metric_year'],row['category_key']):
                raise ValueError('渠道评价索引与原始记录不一致')
        for source in self.summaries():self.catalog(source['id'])
        return {'ok':True,'ratings_checked':len(ratings),'paper_checks':len(checks),'catalogs_checked':len(self.summaries()),
            'scope':'Local consistency and content hashes, not external signatures or source truth certification.'}
