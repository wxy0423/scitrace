"""Explicit SDK-only discovery fixtures; never reachable from web input."""
import os
import httpx
from .papers import PaperCatalog


def fixture_catalog(store):
    def reply(request):
        return httpx.Response(200,json={'message':{'items':[
            {'DOI':'10.1234/discovery-direct','title':['Deep learning fall detection with multimodal fusion'],
             'type':'journal-article','container-title':['Software Test Journal'],
             'abstract':'This software fixture describes fall detection with deep learning and multimodal fusion.',
             'published':{'date-parts':[[2025]]},'is-referenced-by-count':30},
            {'DOI':'10.1234/discovery-related','title':['Human activity recognition with wearable sensors'],
             'type':'journal-article','container-title':['Software Test Journal'],
             'abstract':'Human activity recognition is an adjacent task in this software fixture.',
             'published':{'date-parts':[[2025]]},'is-referenced-by-count':25},
        ]}})
    return PaperCatalog(store,transport=httpx.MockTransport(reply))


def task_result(flow,task,results):
    if task in {'docs_scope','docs_scope_revise'}:
        return {'concepts':[{'id':'c'+str(i),'aliases':g['aliases'][:3]} for i,g in enumerate(flow.base['groups'],1)],
            'queries':flow.base['queries'][:2],'related_directions':[{'id':'d1','label':'人体活动识别',
                'query':'human activity recognition wearable sensors','terms':['human activity recognition'],
                'reason':'活动识别作为相邻任务单列核对，不当作原主题直接证据。'}],'ambiguities':[]}
    if task=='docs_evidence':return {'execute':True}
    if task=='docs_challenge' and os.getenv('SCITRACE_DISCOVERY_TEST_REVISE_PLAN')=='1':
        return {'approved':False,'findings':['显式离线测试：要求一次计划修订，不进行外部查询。']}
    if task in {'docs_challenge','docs_scope_recheck','docs_review','docs_rereview'}:return {'approved':True,'findings':[]}
    if task in {'docs_answer','docs_revise'}:
        result={'assessments':[{'paper_id':p['id'],'decision':'keep','relation':p['relation'],
            'reason':'题名包含对应研究方向，作为候选保留，未据此验证方法和结论。',
            'citations':[{'field':'title','quote':p['title']}]} for p in flow.pool()],
            'limitations':['仅核对测试元数据，不代表真实论文质量或检索查全率。']}
        if task=='docs_answer' and os.getenv('SCITRACE_DISCOVERY_TEST_WRONG_FIELD')=='1':
            result['assessments'][0]['citations'][0]['field']='abstract'
        return result
    raise ValueError('Unknown discovery fixture task')
