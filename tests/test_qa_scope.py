import pytest

from scitrace_langchain.qa_context import is_overview,overview_context
from scitrace_langchain.store import Store


@pytest.mark.parametrize('question',[
    '总结这些文档的主要内容，按功能分组覆盖所有文档，没写到的信息不要补充。',
    '请概述所有论文的内容；保留引用和缺失全文的限制。',
    'Summarize these documents, group by feature and cite sources.',
])
def test_global_overview_remains_global_when_user_adds_output_instructions(tmp_path,question):
    assert is_overview(question)
    store=Store(tmp_path);snapshot=store.ingest([
        {'source':f'doc{i}.md','text':f'# Feature {i}\nPublic fixture content for feature {i}.'} for i in range(10)])['snapshot_id']
    pool,catalog,scope=overview_context(store,snapshot,question)
    assert scope['covered_documents']==10 and len(catalog)==10
    assert {c['source'] for c in pool}=={f'doc{i}.md' for i in range(10)}


@pytest.mark.parametrize('question',['总结日志文档中重启配置的部分','这些文档中哪一条说明日志需要重启？',
    'Summarize the log-rotation settings in Logs.md'])
def test_targeted_question_does_not_force_an_all_document_overview(question):
    assert not is_overview(question)


def test_overview_does_not_spend_coverage_on_empty_heading_chunks(tmp_path):
    store=Store(tmp_path)
    snapshot=store.ingest([{'source':'skills.md','text':'# Skills\n\n---\n\n## Concepts\n\n### What is a skill?\n\n'
        'A skill is an installable and reusable package that extends the agent with specialized capabilities.\n\n'
        '## Configuration\n\nA skill includes a definition file and may include scripts, references and additional resources.'},
        {'source':'logs.md','text':'# Logs\n\n## Basics\n\n## Storage\n\n'
            'The logger writes application events into persistent files, allowing users to inspect the original runtime records.'}])['snapshot_id']
    pool,catalog,_=overview_context(store,snapshot,'总结这些文档内容')
    assert all(any(not line.startswith('#') and len(line)>40 for line in c['text'].splitlines()) for c in pool)
    assert any('installable and reusable package' in c['text'] for c in pool)
    assert all('has_more_text' in c for c in catalog)
