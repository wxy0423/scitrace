"""Explicit research boundaries and append-only project memberships."""
from __future__ import annotations

import json

from .documents import digest
from .store import now

KINDS=('snapshot','paper_search','paper_collection','paper_fulltext','manuscript','answer','fulltext','matrix_revision')


class Projects:
    def __init__(self,store):self.store=store

    def create(self,title,topic):
        if any(not isinstance(s,str) or not 1<=len(s.strip())<=200 for s in (title,topic)):
            raise ValueError('项目名称和主题需要 1–200 字符')
        return self.store.save('project',{'title':title.strip(),'topic':topic.strip()})

    def get(self,ident):
        if not isinstance(ident,str) or not ident.startswith('project_'):raise ValueError('需要研究项目 ID')
        value=self.store.get(ident)
        with self.store.connect() as db:
            deleted=db.execute("SELECT id FROM records WHERE kind='project_deletion' AND json_extract(payload,'$.project_id')=?",(ident,)).fetchone()
        if deleted:
            self.store.get(deleted['id'])
            raise ValueError('研究项目已删除；原资料与历史成果仍保留')
        return value

    def list(self):
        with self.store.connect() as db:
            ids=[r[0] for r in db.execute("""SELECT p.id FROM records p WHERE p.kind='project'
                AND NOT EXISTS(SELECT 1 FROM records d WHERE d.kind='project_deletion'
                    AND json_extract(d.payload,'$.project_id')=p.id) ORDER BY p.rowid DESC""")]
        return [self.get(i) for i in ids]

    def delete(self,ident,confirm_title):
        """Logical deletion, recorded atomically without destroying shared artifacts."""
        project=self.get(ident)
        if confirm_title!=project['title']:raise ValueError('请完整输入项目名称以确认删除')
        receipt_id='project_deletion_'+digest(ident)[:28]
        with self.store.connect() as db:
            # The audit append takes the write lock before checking jobs/membership.
            body={'id':receipt_id,'project_id':ident,'title':project['title'],
                  'deleted_at':now(),'retained':'documents, manuscripts, answers, fulltexts and audit history'}
            self.store._event(db,'project_deletion',{'id':receipt_id,'payload_sha256':digest(body)})
            if db.execute('SELECT 1 FROM records WHERE id=?',(receipt_id,)).fetchone():
                raise ValueError('研究项目已删除')
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone():
                busy=db.execute("""SELECT 1 FROM jobs WHERE json_extract(payload,'$.project_id')=?
                    AND json_extract(payload,'$.status') IN ('queued','running','cancelling') LIMIT 1""",(ident,)).fetchone()
                if busy:raise ValueError('此项目仍有任务执行或排队，请先停止并等待任务结束')
            db.execute('INSERT INTO records VALUES(?,?,?,?)',
                (receipt_id,'project_deletion',now(),json.dumps(body,ensure_ascii=False)))
        return {**body,'status':'deleted','scope':'项目移出可用列表，禁止新增关联；保留原记录供历史回放，不是资料永久擦除'}

    def members(self,ident):
        self.get(ident)
        with self.store.connect() as db:
            ids=[r[0] for r in db.execute("SELECT id FROM records WHERE kind='project_link' AND json_extract(payload,'$.project_id')=? ORDER BY rowid",(ident,))]
        return [self.store.get(i) for i in ids]

    def attach(self,ident,target,kind):
        self.get(ident)
        if kind not in KINDS or not isinstance(target,str) or not target.startswith(kind+'_'):
            raise ValueError('不支持的项目资料类型')
        if kind=='snapshot':self.store.require_active_snapshot(target)
        else:self.store.get(target)
        old=next((m for m in self.members(ident) if m['target_id']==target),None)
        if old:return old
        # Serialize attachment with deletion so a late worker cannot revive a project.
        from uuid import uuid4
        body={'id':'project_link_'+uuid4().hex,'project_id':ident,'target_id':target,'target_kind':kind}
        with self.store.connect() as db:
            self.store._event(db,'project_link',{'id':body['id'],'payload_sha256':digest(body)})
            if db.execute("SELECT 1 FROM records WHERE kind='project_deletion' AND json_extract(payload,'$.project_id')=?",(ident,)).fetchone():
                raise ValueError('研究项目已删除，不能加入资料')
            if kind=='snapshot' and self.store._snapshot_deleted(db,target):
                raise ValueError('文档版本已删除，请先恢复')
            existing=db.execute("SELECT payload FROM records WHERE kind='project_link' AND json_extract(payload,'$.project_id')=? AND json_extract(payload,'$.target_id')=?",(ident,target)).fetchone()
            if existing:
                db.rollback()
                return json.loads(existing[0])
            db.execute('INSERT INTO records VALUES(?,?,?,?)',(body['id'],'project_link',now(),json.dumps(body,ensure_ascii=False)))
        return body

    def contains(self,ident,target,kind):
        return any(m['target_id']==target and m['target_kind']==kind for m in self.members(ident))

    def references(self,ident):
        rows=[]
        active={s['id'] for s in self.store.snapshots()}
        for m in self.members(ident):
            if m['target_kind']!='snapshot' or m['target_id'] not in active:continue
            manifest,_=self.store.snapshot(m['target_id'])
            rows.append({'snapshot_id':manifest['id'],'sources':[d['source'] for d in manifest['documents']],
                         'scope':'Explicitly attached project reference; relevance still needs checking.'})
        return rows

    def merge(self,ident,selected):
        if not isinstance(selected,list) or not 1<=len(selected)<=20 or any(not isinstance(i,str) for i in selected) or len(set(selected))!=len(selected):
            raise ValueError('请选择 1–20 个不重复的项目参考版本')
        allowed={r['snapshot_id'] for r in self.references(ident)}
        if not set(selected)<=allowed:raise ValueError('参考版本不属于当前项目，请先明确加入项目')
        docs={}
        for snapshot in selected:
            for d in self.store.snapshot(snapshot)[0]['documents']:
                source=d['source']
                if source in docs and docs[source]['version']!=d['version']:
                    source='versions/'+d['version'][:12]+'/'+source
                docs[source]={**d,'source':source}
        result=self.store.ingest(list(docs.values()))
        self.attach(ident,result['snapshot_id'],'snapshot')
        self.store.save('reference_merge',{'project_id':ident,'parents':selected,**result})
        return result
