"""Small transparent bilingual concept dictionary; no paid model or hidden tuning."""
from __future__ import annotations

import re
from urllib.parse import urlencode

CONCEPTS = (
    ('跌倒检测', ('fall detection', 'fall detector', 'falls detection', '跌倒检测', '跌倒识别')),
    ('深度学习', ('deep learning', 'convolutional neural network', 'long short term memory',
                 'deep neural network', 'CNN', 'LSTM', 'DNN', 'transformer', '深度学习', '深度神经网络')),
    ('CNN', ('convolutional neural network', 'CNN', '卷积神经网络')),
    ('LSTM', ('long short term memory', 'LSTM', '长短期记忆')),
    ('机器学习', ('machine learning', '机器学习')),
    ('模态融合', ('multimodal fusion', 'multi-modal fusion', 'multi modal fusion',
                 'multisensor fusion', 'sensor fusion', 'multi-modal sensor fusion', '模态融合', '多模态融合', '多传感器融合')),
    ('姿态估计', ('pose estimation', 'skeleton based', '姿态估计', '骨骼')),
    ('可穿戴', ('wearable', 'wearable sensor', '可穿戴')),
    ('老年人', ('older adults', 'elderly', 'older people', '老年人', '老人')),
    ('计算机视觉', ('computer vision', 'vision based', '计算机视觉', '视觉')),
    ('Transformer', ('transformer',)),
)


def phrase_pattern(value):
    # Word boundaries prevent e.g. "CNN" from matching unrelated long words.
    tokens=re.findall(r'[a-z0-9]+|[\u3400-\u9fff]+',value.lower())
    pattern=r'[\s_-]+'.join(map(re.escape,tokens))
    if re.search(r'[a-z0-9]',value,re.I):pattern=r'(?<![a-z0-9])'+pattern+r'(?![a-z0-9])'
    return pattern


def prepare_query(topic,match_mode='all'):
    if not isinstance(topic,str) or not 2<=len(topic.strip())<=300:raise ValueError('检索主题需要 2–300 字符')
    if match_mode not in {'all','any'}:raise ValueError('主题关系只能为 all 或 any')
    parts=[p.strip() for p in re.split(r'[,，;；\n]|\s+AND\s+|\s+\+\s+',topic,flags=re.I) if p.strip()]
    groups=[];seen=set()
    def add(label,aliases,expanded):
        if not any(re.search(r'[a-z0-9\u3400-\u9fff]',a,re.I) for a in aliases):raise ValueError('主题至少包含文字或数字')
        if label.casefold() in seen:return
        seen.add(label.casefold());groups.append({'label':label,'aliases':list(aliases),'dictionary_expansion':expanded})
    for part in parts:
        residual=part
        matches=[]
        for label,aliases in CONCEPTS:
            triggers=('deep learning','deep neural network','深度学习','深度神经网络') if label=='深度学习' else aliases
            if any(re.search(phrase_pattern(a),part,re.I) for a in triggers):
                matches.append((label,aliases))
                for a in sorted(triggers,key=len,reverse=True):residual=re.sub(phrase_pattern(a),' ',residual,flags=re.I)
        for label,aliases in matches:add(label,aliases,True)
        residual=re.sub(r'基于|用于|使用|采用|方法|的|做|论文|研究',' ',residual).strip(' +\t-')
        residual=re.sub(r'\b(?:using|based|on|for|with|the|a|an|and|papers?|research|studies|study)\b',' ',residual,flags=re.I)
        residual=' '.join(residual.split())
        if residual:
            # Separate whitespace-delimited Chinese subjects; preserve English phrases.
            unknown=residual.split() if re.search(r'[\u3400-\u9fff]',residual) else [residual]
            for raw in unknown:add(raw,(raw,),False)
        if not matches and not residual:add(part,(part,),False)
    if not 1<=len(groups)<=5:raise ValueError('一次最多组合五个主题，请用逗号明确分组')
    canonical=[g['aliases'][0] for g in groups]
    queries=[' '.join(canonical)]
    # At most three Crossref calls. Vary one method family's alternative terms
    # instead of doing an unbounded Cartesian expansion.
    if len(groups)>1:
        method=next((i for i,g in enumerate(groups) if g['label']=='深度学习'),len(groups)-1)
        for alias in groups[method]['aliases'][1:3]:
            variant=list(canonical);variant[method]=alias
            queries.append(' '.join(variant))
    terms=[f'"{s.replace(chr(34), " ")}"' for s in canonical]
    return {'original':topic.strip(),'match_mode':match_mode,'groups':groups,'queries':list(dict.fromkeys(queries)),
            'scholar_query':(' OR ' if match_mode=='any' else ' ').join(terms),
            'scope':'规则词典扩展；未知词保留原文，并非通用翻译。主题匹配基于标题和可得摘要，不证明全文满足研究条件。'}


def scholar_url(plan,year_from=None,year_to=None):
    values={'hl':'zh-CN','q':plan['scholar_query']}
    if year_from:values['as_ylo']=year_from
    if year_to:values['as_yhi']=year_to
    return 'https://scholar.google.com/scholar?'+urlencode(values)


def matches(paper,plan):
    result=[]
    for group in plan['groups']:
        hits=[]
        for field in ('title','abstract'):
            for alias in group['aliases']:
                value=paper.get(field,'')
                if re.search(phrase_pattern(alias),value,re.I):
                    hits.append({'field':field,'term':alias})
                elif not group['dictionary_expansion'] and not re.search(r'[\u3400-\u9fff]',alias):
                    tokens=re.findall(r'[a-z0-9]+',alias.lower())
                    if tokens and all(re.search(r'(?<![a-z0-9])'+re.escape(t)+r'(?![a-z0-9])',value,re.I) for t in tokens):
                        hits.append({'field':field,'term':alias})
        result.append({'concept':group['label'],'matched':bool(hits),'hits':hits[:6]})
    accepted=all(x['matched'] for x in result) if plan['match_mode']=='all' else any(x['matched'] for x in result)
    return accepted,result
