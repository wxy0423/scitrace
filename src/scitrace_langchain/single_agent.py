"""A single DeepSeek policy can answer, abstain or request one additional local search."""
from __future__ import annotations
from .model import ProviderFailure


def run(model, retriever, snapshot, question, config, initial):
    evidence=list(initial)
    calls=[]
    trace=[]
    failure=None
    answer={"abstain":True,"claims":[]}
    try:
        result,usage=model.generate(question,evidence,allow_search=True)
        calls.append(usage)
        if isinstance(result,dict) and "action" in result:
            query=result.get("query")
            if (result.get("action")!="search" or set(result)!={"action","query"}
                    or not isinstance(query,str) or not 1<=len(query.strip())<=240):
                raise ValueError("补检工具名或参数不合法")
            query=query.strip()
            duplicate=" ".join(query.lower().split())==" ".join(question.lower().split())
            extra=[] if duplicate else retriever.search(snapshot,query,config)[0]
            seen={e["id"] for e in evidence}
            added=[]
            for chunk in extra:
                if chunk["id"] not in seen and len(added)<min(config.top_k,5):
                    seen.add(chunk["id"])
                    added.append(chunk)
            evidence.extend(added)
            trace.append(dict(tool="search",query=query,duplicate=duplicate,
                              added_ids=[c["id"] for c in added]))
            result,usage=model.generate(question,evidence)
            calls.append(usage)
            if isinstance(result,dict) and "action" in result:
                raise ValueError("已用完单 Agent 补检额度")
        answer=result
    except ProviderFailure as exc:
        calls.append(exc.usage)
        failure=str(exc)
    except ValueError as exc:
        if not calls:
            raise
        failure=str(exc)
    complete=all(all(type(c.get(k)) is int for k in ("input_tokens","output_tokens","total_tokens")) for c in calls)
    usage={k:sum(c[k] for c in calls) if complete else None for k in ("input_tokens","output_tokens","total_tokens")}
    usage.update(model_calls=sum(c.get("model_calls",1) for c in calls),
        usage_status="provider_reported" if complete else "incomplete",
        observed_total_tokens=sum(c.get("total_tokens") or 0 for c in calls),
        model_seconds=round(sum(c.get("model_seconds") or 0 for c in calls),6),
        calls=calls, model=model.settings.model)
    return answer,evidence,usage,trace,failure
