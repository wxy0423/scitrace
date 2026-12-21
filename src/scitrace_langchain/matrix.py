"""Source-bound extraction matrices with audited human revisions."""
from __future__ import annotations

import copy
import csv
import io
import re

from .gate import check_answer

DEFAULT_FIELDS=[{'id':'method','label':'方法','question':'What method or model is described?'},
    {'id':'data','label':'数据与评估对象','question':'What data and participants were used?'},
    {'id':'protocol','label':'实验划分与条件','question':'What evaluation split and experimental conditions were reported?'},
    {'id':'limits','label':'限制','question':'What limitations were explicitly reported?'}]


def fields_checked(fields):
    fields=copy.deepcopy(DEFAULT_FIELDS if fields is None else fields)
    if not isinstance(fields,list) or not 1<=len(fields)<=6:raise ValueError('矩阵需要 1–6 个提取字段')
    ids=[]
    for f in fields:
        if not isinstance(f,dict) or not isinstance(f.get('id'),str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,25}',f['id']):raise ValueError('字段 ID 需为小写英文标识')
        if any(not isinstance(f.get(k),str) or not 1<=len(f[k].strip())<=limit for k,limit in [('label',60),('question',500)]):raise ValueError('字段名称或提取要求无效')
        ids.append(f['id'])
    if len(set(ids))!=len(ids):raise ValueError('矩阵字段 ID 重复')
    return fields


def validate_matrix(value,fields,sources,evidence):
    errors=[]
    if not isinstance(value,dict) or not isinstance(value.get('summary'),str) or not 1<=len(value['summary'])<=2000 or not isinstance(value.get('rows'),list):
        return {'ok':False,'errors':[{'code':'invalid_matrix'}]}
    rows=value['rows'];seen=set();byid={c['id']:c for c in evidence};fieldids={f['id'] for f in fields}
    for row in rows:
        if not isinstance(row,dict) or not isinstance(row.get('source'),str) or row['source'] not in sources or row['source'] in seen or not isinstance(row.get('cells'),list):
            errors.append({'code':'invalid_matrix_row'});continue
        seen.add(row['source']);seenfields=set()
        for c in row['cells']:
            if not isinstance(c,dict) or not isinstance(c.get('field_id'),str) or c['field_id'] not in fieldids or c['field_id'] in seenfields:
                errors.append({'code':'invalid_matrix_field'});continue
            seenfields.add(c['field_id']);status=c.get('status');text=c.get('value');citations=c.get('citations')
            if status not in ('extracted','not_found','conflict') or not isinstance(text,str) or len(text)>1200 or not isinstance(citations,list) or len(citations)>3:
                errors.append({'code':'invalid_matrix_cell'});continue
            if status=='not_found':
                if text or citations:errors.append({'code':'unsupported_missing_cell'})
                continue
            if not text.strip() or (status=='conflict' and len(citations)<2):errors.append({'code':'matrix_missing_support'})
            if not check_answer({'abstain':False,'claims':[{'text':text,'citations':citations}]},evidence)['ok']:
                errors.append({'code':'invalid_matrix_citation'})
            if any(not isinstance(q,dict) or not isinstance(q.get('chunk_id'),str) or byid.get(q['chunk_id'],{}).get('source')!=row['source'] for q in citations):
                errors.append({'code':'cross_document_cell'})
        if seenfields!=fieldids:errors.append({'code':'missing_matrix_fields'})
    if seen!=set(sources) or len(rows)!=len(sources):errors.append({'code':'missing_matrix_sources'})
    return {'ok':not errors,'errors':errors,'scope':'All requested cells, source membership, exact quotes and numbers; not semantic or exhaustive full-text verification.'}


def view_matrix(record):
    if record.get('status')!='success' or not isinstance(record.get('matrix'),dict):raise ValueError('矩阵尚未通过审核')
    return record['matrix']


def revise_matrix(store,ident,edits,comment):
    record=store.get(ident);value=copy.deepcopy(view_matrix(record))
    if not isinstance(comment,str) or not 1<=len(comment.strip())<=1000:raise ValueError('请填写人工修订理由')
    if not isinstance(edits,list) or not 1<=len(edits)<=36:raise ValueError('请选择需要修订的矩阵单元格')
    used=set()
    for edit in edits:
        if not isinstance(edit,dict):raise ValueError('无效的单元格修改')
        key=(edit.get('source'),edit.get('field_id'))
        if not all(isinstance(k,str) for k in key) or key in used:raise ValueError('修改位置无效或重复')
        used.add(key)
        row=next((r for r in value['rows'] if r['source']==key[0]),None)
        cell=next((c for c in row['cells'] if c['field_id']==key[1]),None) if row else None
        if cell is None:raise ValueError('修改字段不在原矩阵中')
        cell.update({k:edit.get(k) for k in ('status','value','citations')})
    gate=validate_matrix(value,record['matrix_fields'],record['matrix_sources'],record['evidence'])
    if not gate['ok']:raise ValueError('人工修订的引文、数字或来源未通过核对')
    from .projects import Projects
    revision=store.save('matrix_revision',{'status':'success','matrix':value,'matrix_fields':record['matrix_fields'],
        'matrix_sources':record['matrix_sources'],'evidence':record['evidence'],'snapshot_id':record['snapshot_id'],
        'project_id':record.get('project_id'),'parent_record_id':ident,'human_comment':comment.strip(),
        'review_origin':'human_revision_not_model_rereviewed','report_gate':gate,'model_calls':0})
    if record.get('project_id'):Projects(store).attach(record['project_id'],revision['id'],'matrix_revision')
    return revision


def matrix_csv(record):
    value=view_matrix(record);out=io.StringIO(newline='');writer=csv.writer(out)
    def safe(v):
        s=str(v)
        return "'"+s if s.lstrip().startswith(('=','+','-','@','\t','\r')) else s
    writer.writerow(['source','field','status','value','quotes'])
    labels={f['id']:f['label'] for f in record['matrix_fields']}
    for r in value['rows']:
        for c in r['cells']:
            writer.writerow([safe(x) for x in (r['source'],labels[c['field_id']],c['status'],c['value'],'\n'.join(q['quote'] for q in c['citations']))])
    return '\ufeff'+out.getvalue()
