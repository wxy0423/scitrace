"""Fixtures exercise real indexing, the threaded panel, and cold replay without a provider."""
from copy import deepcopy

from scitrace_langchain.model import ModelSettings
from scitrace_langchain.panel import verify_reader_chain
from scitrace_langchain.reader_retrieval import reader_lines, retrieve_reader
from scitrace_langchain.retrieval import RetrievalConfig
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store


class FixtureModel:
    settings = ModelSettings(api_key="fixture")
    def __init__(self, secondary="latency"):
        self.secondary = secondary

    def complete_json(self, system, data):
        if "files" in data:
            result = {"searches":[dict(source="a.md", query="实验延迟", focus="timing"),
                                  dict(source="b.md", query=self.secondary, focus="compare")]}
        elif "focus" in data:
            assert len(data["lines"]) > 0
            result = {"lines":[data["lines"][0]["id"]], "finding":"source line"}
        elif "readers" in data:
            result = dict(abstain=False, claims=[dict(text=x["text"], lines=[x["id"]]) for x in data["lines"]])
        else:
            result = {"approved":True, "findings":[]}
        return result, dict(input_tokens=7,output_tokens=3,total_tokens=10,model_seconds=0)


def demo(tmp_path, secondary="latency"):
    s=Service(Store(tmp_path), model=FixtureModel(secondary))
    snapshot = s.store.ingest([
        dict(source="a.md", text="Experiment latency in this run was 12 ms.\nAn unrelated detail is recorded here."),
        dict(source="b.md", text="Latency was 19 ms for another device.")])["snapshot_id"]
    return s, snapshot


def test_panel_expands_query_and_replays_without_provider(tmp_path):
    s,sid=demo(tmp_path)
    rec=s.ask(sid,"对比两份文档的延迟")
    assert rec["status"]=="success" and rec["usage"]["model_calls"]==5
    a,b=rec["team"]["reader_searches"]
    assert set(a["expansion"]) == {"experiment","latency"} and b["expansion"] == []
    assert (a["provided_lines"],b["provided_lines"]) == (2,1)
    check=Service(Store(tmp_path)).replay(rec["id"])
    assert check["reader_chain_valid"] and check["matches_saved_gate"] and check["model_calls"]==0


def test_floor_applies_before_reader_and_blocks_empty_queries(tmp_path):
    s,sid=demo(tmp_path)
    rec=s.ask(sid,"对比两份文档的延迟",RetrievalConfig(min_score=1e6))
    assert rec["status"]=="blocked" and rec["usage"]["model_calls"]==1
    assert not rec["evidence"] and not rec["answer"]["claims"]
    assert all(not r["expansion"] for r in rec["team"]["reader_searches"])
    check=s.replay(rec["id"])
    assert check["reader_chain_valid"] is None and check["matches_saved_gate"]


def test_empty_branch_not_called_or_substituted(tmp_path):
    s,sid=demo(tmp_path,secondary="nonexistent_term")
    rec=s.ask(sid,"对比两份文档的延迟")
    assert rec["usage"]["model_calls"]==4
    assert rec["routing"]["readers_with_quotes"]==1 and rec["routing"]["reader_count"]==2
    assert rec["team"]["reader_searches"][1]["provided_lines"]==0
    assert rec["routing"]["cited_sources"]==["a.md"]
    assert s.replay(rec["id"])["reader_chain_valid"] is True


def test_scope_before_cutoff_and_score_floor(tmp_path):
    s=Service(Store(tmp_path))
    docs=[dict(source=f"other{i}.md",text="alpha alpha alpha") for i in range(24)]
    docs.append(dict(source="one.md",text="Contains alpha and many additional tokens here."))
    sid=s.store.ingest(docs)["snapshot_id"]
    _,chunks=s.store.snapshot(sid)
    search=dict(source="one.md",query="alpha",focus="look up identifier")
    assert all(r["source"]!="one.md" for r in s.retriever.search(sid,"alpha",RetrievalConfig(top_k=20))[0])
    rows,_,_=retrieve_reader(s.retriever,sid,chunks,search,RetrievalConfig(top_k=1,min_score=1e-9))
    assert len(rows)==1 and rows[0]["source"]=="one.md"
    rows,_,_=retrieve_reader(s.retriever,sid,chunks,search,RetrievalConfig(min_score=rows[0]["score"]))
    assert not rows


def test_pack_budget_and_duplicate_text_across_sources():
    line="Matching text for both devices"
    rows=[dict(id="a", source="first", text="| ---- | --- |\n"+line+"\n"+line+"\n"+"q"*5599),
          dict(id="b", source="second", text=line)]
    buf=reader_lines(rows)
    assert list(buf)==[1,2] and [r["chunk_id"] for r in buf.values()]==["a","b"]
    assert sum(len(x["quote"]) for x in buf.values())<=5600
    assert len(reader_lines(rows, legacy=True))==4


def test_mismatched_saved_links_are_reported_even_with_valid_quotes(tmp_path):
    s,sid=demo(tmp_path)
    rec=s.ask(sid,"对比两份文档的延迟")
    for fault in ("source","order","local","global","index","draft","published","extra"):
        copy=deepcopy(rec)
        team=copy["team"]
        a,b=team["reader_searches"]
        hands={h["role"]:h["result"] for h in team["handoffs"]}
        if fault=="source":
            a["source"]="b.md"
        elif fault=="order":
            a["retrieved"],b["retrieved"]=b["retrieved"],a["retrieved"]
        elif fault=="local":
            hands["reader_1"]["lines"]=[2]
        elif fault=="global":
            a["selected"]=[True]
        elif fault=="index":
            team["quote_index"]["1"]=team["quote_index"]["2"]
        elif fault=="draft":
            hands["writer_agent"]["claims"][0]["lines"]=[2]
        elif fault=="published":
            copy["answer"]={"abstain":True,"claims":[]}
        else:
            team["handoffs"].append(dict(role="reader_3",result={}))
        assert verify_reader_chain(copy,rec["evidence"]) is False, fault
    # Exercise the public replay path with a different, valid quote from this snapshot.
    rec["team"]["reader_searches"][0]["selected"]=[2]
    clone=s.store.save("answer",rec)
    check=s.replay(clone["id"])
    assert check["gate"]["ok"] and not check["reader_chain_valid"] and not check["matches_saved_gate"]
