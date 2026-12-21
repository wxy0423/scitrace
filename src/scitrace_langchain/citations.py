"""Resolve a unique local source span before strict quotation validation.

The model proposal is retained. Only a small punctuation allowlist and whitespace
can locate the source; words, digits, signs and comparison operators stay exact.
"""
from __future__ import annotations

import copy

POLICY='punctuation-source-span-v1'
PUNCTUATION={'，':',','；':';','：':':','（':'(','）':')'}


def _projection(text):
    chars,starts,ends=[],[],[]
    for i,char in enumerate(text):
        if char.isspace():
            if chars and chars[-1]==' ':
                ends[-1]=i+1
                continue
            char=' '
        elif char in PUNCTUATION:
            # Do not equate numeric commas (decimal/grouping conventions).
            numeric_comma=(char=='，' and ((i>0 and text[i-1].isdecimal()) or
                (i+1<len(text) and text[i+1].isdecimal())))
            if not numeric_comma:char=PUNCTUATION[char]
        chars.append(char);starts.append(i);ends.append(i+1)
    first=1 if chars and chars[0]==' ' else 0
    last=len(chars)-1 if chars and chars[-1]==' ' else len(chars)
    return ''.join(chars[first:last]),starts[first:last],ends[first:last]


def bind_answer_quotes(answer,evidence):
    """Return a copy with uniquely located exact quotes plus auditable receipts.

    No fuzzy text search, cross-chunk lookup, claim rewriting or error repair.
    A missing/ambiguous match remains unchanged for the strict gate to reject.
    """
    bound=copy.deepcopy(answer)
    receipts=[]
    if not isinstance(bound,dict) or not isinstance(bound.get('claims'),list):return bound,receipts
    sources={c['id']:c['text'] for c in evidence}
    for i,claim in enumerate(bound['claims']):
        if not isinstance(claim,dict) or not isinstance(claim.get('citations'),list):continue
        for j,citation in enumerate(claim['citations']):
            if not isinstance(citation,dict):continue
            ident,quote=citation.get('chunk_id'),citation.get('quote')
            source=sources.get(ident) if isinstance(ident,str) else None
            if source is None or not isinstance(quote,str) or len(quote.strip())<8 or quote in source:continue
            projected,starts,ends=_projection(source)
            query=_projection(quote)[0]
            start=projected.find(query)
            if start<0 or not query or projected.find(query,start+1)>=0:continue
            left,right=starts[start],ends[start+len(query)-1]
            exact=source[left:right]
            citation['quote']=exact
            receipts.append({'policy':POLICY,'claim':i,'citation':j,'chunk_id':ident,
                'start':left,'end':right,'requested_quote':quote,'source_quote':exact})
    return bound,receipts


def verify_team_quote_bindings(proposed,receipts,team,evidence):
    """Recompute the worker's bound view from its unchanged Writer handoff."""
    handoffs=[h for h in team.get('handoffs',[]) if h.get('role')=='writer_agent' and
              h.get('stage') in {'docs_answer','docs_writer_update','docs_revise'}]
    if not handoffs:return False
    expected,bindings=bind_answer_quotes(handoffs[-1].get('result'),evidence)
    return expected==proposed and bindings==receipts
