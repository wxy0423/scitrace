from __future__ import annotations

import re
from .documents import normalize


def numbers(text,*,legacy=False):
    pattern=(r"(?<![\w])\d+(?:\.\d+)?(?:%)?(?![\w])" if legacy else
             r"(?<![A-Za-z0-9_.])\d+(?:\.\d+)?(?:%)?(?![A-Za-z0-9_]|\.\d)")
    return set(re.findall(pattern,text))


def check_answer(answer, evidence,*,protocol='numeric-cjk-v2'):
    """Check quotations, IDs, and numeric support; not semantic entailment."""
    by_id = {chunk["id"]: chunk for chunk in evidence}
    errors = []
    if not isinstance(answer, dict) or type(answer.get("abstain")) is not bool or not isinstance(answer.get("claims"), list):
        return {"ok": False, "errors": [{"code": "invalid_schema", "message": "回答必须包含 abstain 和 claims"}]}
    claims = answer["claims"]
    if answer["abstain"] and claims:
        errors.append({"code": "abstention_with_claims", "message": "拒答时不得附加结论"})
    if not answer["abstain"] and not 1 <= len(claims) <= 8:
        errors.append({"code": "missing_claims", "message": "有效回答需要 1–8 条有引用的结论"})
    for i, claim in enumerate(claims):
        if not isinstance(claim, dict) or not isinstance(claim.get("text"), str) or not claim["text"].strip():
            errors.append({"code": "empty_claim", "claim": i, "message": "结论为空"})
            continue
        citations = claim.get("citations")
        if not isinstance(citations, list) or not citations:
            errors.append({"code": "uncited_claim", "claim": i, "message": "结论缺少原文引用"})
            continue
        quotes = []
        for citation in citations:
            if not isinstance(citation, dict):
                errors.append({"code": "invalid_citation", "claim": i, "message": "引用格式错误"})
                continue
            chunk_id = citation.get("chunk_id")
            chunk = by_id.get(chunk_id) if isinstance(chunk_id, str) else None
            quote = citation.get("quote")
            if chunk is None:
                errors.append({"code": "unknown_evidence", "claim": i, "message": "引用不是本次检索的证据"})
            elif not isinstance(quote, str) or len(quote.strip()) < 8 or normalize(quote) not in normalize(chunk["text"]):
                errors.append({"code": "quote_mismatch", "claim": i, "message": "引文无法在对应片段中找到"})
            else:
                quotes.append(quote)
        unsupported = numbers(claim["text"],legacy=protocol=='citation-v1') - numbers(" ".join(quotes),legacy=protocol=='citation-v1')
        if unsupported:
            errors.append({"code": "unsupported_number", "claim": i, "message": "结论包含引文中未出现的数字", "values": sorted(unsupported)})
    return {"ok": not errors, "errors": errors,**({'protocol':protocol} if protocol!='citation-v1' else {}),
            "scope": "Citation membership, verbatim quote and numeric checks; no semantic entailment guarantee"}


def extract_answer(query, evidence):
    if not evidence:
        return {"abstain": True, "claims": []}
    # Extracted passages are presented as passages, never as model-generated prose.
    return {"abstain": False, "claims": [
        {"text": c["text"], "citations": [{"chunk_id": c["id"], "quote": c["text"]}]}
        for c in evidence[:3]]}
