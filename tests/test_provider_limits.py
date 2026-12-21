import json

import httpx
import pytest

from scitrace_langchain.model import CompatibleModel, ModelSettings, ProviderFailure


def test_scripted_execution_is_not_an_http_option():
    from scitrace_langchain.api import AskInput, PaperSearchInput
    assert 'scripted' not in AskInput.model_fields
    assert 'test_options' not in AskInput.model_fields
    assert 'scripted' not in PaperSearchInput.model_fields


@pytest.mark.parametrize('base,thinking', [
    ('https://api.deepseek.com', {'type': 'disabled'}),
    ('https://api.deepseek.com/v1', {'type': 'disabled'}),
    ('https://example.test/v1', None),
    ('https://api.deepseek.com.example.test', None),
])
def test_bounded_json_requests_disable_deepseek_thinking_only_on_official_host(base, thinking):
    requests = []
    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'message': {'role':'assistant','content': '{"abstain":true,"claims":[]}'}, 'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': 20, 'completion_tokens': 10}})
    model = CompatibleModel(ModelSettings(api_base=base, model='test-only', api_key='test-only'), transport=httpx.MockTransport(respond))
    model.generate('test question', [])
    assert requests[0].get('thinking') == thinking
    assert requests[0].get('max_tokens', requests[0].get('max_completion_tokens')) == 1800
    assert len(requests) == 1


def test_length_termination_is_rejected_even_with_parseable_json_and_keeps_receipt():
    def respond(request):
        return httpx.Response(200, json={'choices': [{'message': {'role':'assistant','content': '{"abstain":true,"claims":[]}'}, 'finish_reason': 'length'}],
            'usage': {'prompt_tokens': 20, 'completion_tokens': 1800}})
    model = CompatibleModel(ModelSettings(model='test-only', api_key='test-only'), transport=httpx.MockTransport(respond))
    with pytest.raises(ProviderFailure, match='截断') as error:
        model.generate('test', [])
    assert error.value.usage['total_tokens'] == 1820
    assert error.value.usage['finish_reason'] == 'length'


def test_native_overview_has_role_specific_output_space_without_changing_simple_requests():
    from scitrace_langchain.model import native_output_limits,provider_request_options
    payloads={'literature_ideation_agent':{'document_scope':{'mode':'document_overview','covered_documents':10}}}
    limits=native_output_limits(payloads)
    assert limits['research_leader']==1800
    assert limits['literature_ideation_agent']==3072
    assert limits['writer_agent']==8192 and limits['auditor_agent']==4096
    assert all(v==1800 for v in native_output_limits({}).values())
    assert provider_request_options('https://api.deepseek.com',native=True)['max_tokens']==1800


@pytest.mark.parametrize('task_type', ['research', 'implementation', 'evidence_matrix', 'article_review'])
def test_long_form_tasks_get_enough_per_response_output_space(task_type):
    from scitrace_langchain.model import native_output_limits
    payloads = {role: {'task_type': task_type} for role in
                ('literature_ideation_agent', 'experiment_agent', 'writer_agent', 'auditor_agent')}
    limits = native_output_limits(payloads)
    assert limits['research_leader'] == 1800
    assert limits['literature_ideation_agent'] >= 4096
    assert limits['writer_agent'] >= 4096
    assert limits['auditor_agent'] >= 3072
