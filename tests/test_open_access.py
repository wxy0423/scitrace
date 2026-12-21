"""Public OA discovery, socket pinning, actual PDF import and project boundaries."""
import hashlib
import socket

import httpx
import pytest
from fastapi.testclient import TestClient

from scitrace_langchain.api import create_app
from scitrace_langchain.fulltext import MAX_BYTES, original_bytes
from scitrace_langchain.open_access import AcquisitionError, OpenAccess, PublicTransport, public_url
from scitrace_langchain.projects import Projects
from scitrace_langchain.qa_context import overview_context
from scitrace_langchain.store import Store
from test_workspace import pdf_bytes


DOI = '10.1234/oa-fixture'
IP = '93.184.216.34'


def resolve(host, port, **kw):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (IP, port))]


def seed(tmp_path):
    store = Store(tmp_path)
    projects = Projects(store)
    project = projects.create('跌倒检测', 'fall detection')
    paper = {'id': 'paper_oa_fixture', 'doi': DOI, 'title': 'Fall detection software fixture',
        'authors': ['Fixture Author'], 'year': 2026, 'venue': 'Software Test Journal'}
    search = store.save('paper_search', {'papers': [paper], 'topic': 'fall detection'})
    projects.attach(project['id'], search['id'], 'paper_search')
    return store, projects, project, paper, search


def work(**updates):
    value = {'doi': 'https://doi.org/' + DOI, 'open_access': {'oa_status': 'green'},
        'best_oa_location': {'is_oa': True, 'pdf_url': 'https://papers.test/study.pdf',
            'landing_page_url': 'https://papers.test/article', 'license': 'cc-by',
            'version': 'acceptedVersion', 'source': {'type': 'repository'}}, 'locations': []}
    value.update(updates)
    return value


def engine(store, handler):
    return OpenAccess(store, transport=httpx.MockTransport(handler), resolver=resolve)


def test_button_endpoint_downloads_and_preserves_pdf_pages_metadata_merge_backup_and_dedup(tmp_path):
    store, projects, project, paper, search = seed(tmp_path/'work')
    original = pdf_bytes()
    seen = []
    def handler(req):
        seen.append(req)
        assert req.url.host == IP and req.extensions['sni_hostname'] == req.headers['host']
        assert not any(k in req.headers for k in ('authorization', 'cookie', 'x-api-key'))
        if req.headers['host'] == 'api.openalex.org':
            return httpx.Response(200, json=work(), headers={'Set-Cookie': 'secret=never-forward'})
        return httpx.Response(200, content=original, headers={'Content-Type': 'application/pdf'})
    oa = engine(store, handler)
    base = store.ingest([{'source': 'notes.md', 'text': 'Existing project notes.'}])['snapshot_id']
    projects.attach(project['id'], base, 'snapshot')
    with TestClient(create_app(store.root, open_access=oa)) as client:
        body = {'paper_id': paper['id'], 'project_id': project['id'], 'base_snapshot_id': base}
        r = client.post(f"/api/papers/{search['id']}/fulltext", json=body)
        assert r.status_code == 200, r.text
        value = r.json()
        assert value['status'] == 'imported' and value['request_count'] == 2 and value['model_calls'] == 0
        assert value['acquisition']['version'] == 'acceptedVersion'
        assert value['acquisition']['original_sha256'] == hashlib.sha256(original).hexdigest()
        record, data = original_bytes(store, value['fulltext_id'])
        assert data == original and record['acquisition'] == value['acquisition']
        docs, chunks = store.snapshot(value['snapshot_id'])
        assert len(docs['documents']) == 2
        full = next(d for d in docs['documents'] if d['source'] == value['source'])
        assert full['text'].startswith('# Fall detection software fixture')
        lines = full['text'].splitlines()
        for loc in full['origin']['locations']:
            assert lines[loc['start_line']-1] == '# PDF page ' + str(loc['number'])
        assert any(c.get('locations') and c['origin']['acquisition']['doi'] == DOI for c in chunks)
        scope = overview_context(store, value['snapshot_id'], '总结文章内容')[2]
        assert scope['reading_scope_counts']['extracted_text_only'] == 1
        assert projects.contains(project['id'], value['id'], 'paper_fulltext')
        assert projects.contains(project['id'], value['snapshot_id'], 'snapshot')
        assert client.get(f"/api/fulltext/{value['fulltext_id']}/original").content == original
        again = client.post(f"/api/papers/{search['id']}/fulltext", json=body).json()
        assert again['reused'] and again['request_count'] == 0 and len(seen) == 2
        changed=store.ingest([{'source':'new-note.md','text':'Added after the first download.'}])['snapshot_id']
        projects.attach(project['id'],changed,'snapshot')
        reuse=client.post(f"/api/papers/{search['id']}/fulltext",json={**body,'base_snapshot_id':changed}).json()
        assert reuse['reused'] and len(seen)==2
        newdocs=store.snapshot(reuse['snapshot_id'])[0]['documents']
        assert any(d['source']=='new-note.md' for d in newdocs)
        history = client.get(f"/api/papers/{search['id']}/fulltexts", params={'project_id': project['id']}).json()
        assert history and history[0]['status'] == 'imported'
    backup = tmp_path/'backup'/'scitrace.sqlite3'
    store.backup(backup)
    assert original_bytes(Store(backup.parent), value['fulltext_id'])[1] == original
    assert store.audit()['ok']


@pytest.mark.parametrize('url',[
    'http://papers.test/a.pdf', 'file:///private', 'https://localhost/a',
    'https://127.0.0.1/a', 'https://[::1]/a', 'https://169.254.169.254/latest',
    'https://10.0.0.1/a', 'https://user:password@papers.test/a',
    'https://papers.test:8443/a', 'https://router.local/a', 'https://papers.test/a#fragment',
])
def test_non_public_or_credentialed_links_rejected(url):
    with pytest.raises(AcquisitionError):
        public_url(url)


def test_dns_rebinding_mixed_and_private_addresses_never_reach_transport():
    called = []
    def private(host, port, **kw):
        return resolve(host, port) + [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', port))]
    transport = PublicTransport(transport=httpx.MockTransport(lambda r: called.append(r)), resolver=private)
    with httpx.Client(transport=transport) as client:
        with pytest.raises(AcquisitionError, match='非公开'):
            client.get('https://papers.test/secret')
    assert not called


@pytest.mark.parametrize('change,expected',[
    ({'locations': [], 'best_oa_location': None}, 'not_found'),
    ({'best_oa_location': {'is_oa': True, 'landing_page_url': 'https://papers.test/article'}}, 'landing_page_only'),
    ({'best_oa_location': {'is_oa': False, 'pdf_url': 'https://papers.test/study.pdf'}}, 'not_found'),
    ({'doi': 'https://doi.org/10.1234/wrong'}, 'provider_error'),
    ({'locations': {}}, 'provider_error'),
    ({'open_access': 'invalid object'}, 'provider_error'),
])
def test_lookup_honestly_preserves_unavailable_and_identity_states(tmp_path,change,expected):
    store, projects, p, paper, search = seed(tmp_path)
    requests = []
    def handler(req):
        requests.append(req)
        assert req.headers['host'] == 'api.openalex.org'
        return httpx.Response(200, json=work(**change))
    result = engine(store, handler).acquire(search['id'], paper['id'], p['id'])
    assert result['status'] == expected and len(requests) == 1
    assert not store.recent('fulltext') and not projects.references(p['id'])
    assert store.get(search['id'])['papers'][0] == paper


@pytest.mark.parametrize('reply,code',[
    (lambda: httpx.Response(403), 'access_denied'),
    (lambda: httpx.Response(200, content=b'<html>login required</html>'), 'not_pdf'),
    (lambda: httpx.Response(200, content=b'%PDF-invalid', headers={'Content-Length': str(MAX_BYTES+1)}), 'too_large'),
    (lambda: httpx.Response(302, headers={'Location': 'https://127.0.0.1/admin'}), 'unsafe_url'),
    (lambda: httpx.Response(302, headers={'Location': '/loop.pdf'}), 'redirect_limit'),
])
def test_failed_download_or_redirect_never_imports_html_or_reaches_private_host(tmp_path,reply,code):
    store, _, p, paper, search = seed(tmp_path)
    def handler(req):
        if req.headers['host'] == 'api.openalex.org': return httpx.Response(200,json=work())
        assert req.headers['host'] == 'papers.test'
        return reply()
    result = engine(store,handler).acquire(search['id'],paper['id'],p['id'])
    assert result['status']=='download_failed' and result['attempts'][0]['code']==code
    assert not store.recent('fulltext')


def test_pdf_parse_error_is_not_mislabeled_as_imported(tmp_path):
    store, _, p, paper, search = seed(tmp_path)
    def handler(req):
        return httpx.Response(200,json=work()) if req.headers['host']=='api.openalex.org' else httpx.Response(200,content=b'%PDF-broken')
    result = engine(store,handler).acquire(search['id'],paper['id'],p['id'])
    assert result['status']=='parse_failed' and not store.recent('fulltext')


def test_public_redirect_revalidates_host_and_forwards_no_cookies(tmp_path):
    store,_,p,paper,search=seed(tmp_path)
    hops=[]
    def handler(req):
        hops.append(req.headers['host'])
        assert 'cookie' not in req.headers and 'authorization' not in req.headers
        if req.headers['host']=='api.openalex.org':return httpx.Response(200,json=work())
        if req.url.path=='/study.pdf':
            return httpx.Response(302,headers={'Location':'https://archive.test/final.pdf','Set-Cookie':'secret=not-forwarded'})
        return httpx.Response(200,content=pdf_bytes())
    result=engine(store,handler).acquire(search['id'],paper['id'],p['id'])
    assert result['status']=='imported' and result['request_count']==3
    assert hops==['api.openalex.org','papers.test','archive.test']
    assert result['acquisition']['resolved_pdf_url']=='https://archive.test/final.pdf'


def test_dns_network_failure_produces_saved_explicit_provider_error(tmp_path):
    store,_,p,paper,search=seed(tmp_path)
    def failed(*args,**kwargs):raise socket.gaierror('private diagnostics')
    oa=OpenAccess(store,transport=httpx.MockTransport(lambda r:pytest.fail('No request expected')),resolver=failed)
    result=oa.acquire(search['id'],paper['id'],p['id'])
    assert result['status']=='provider_error' and result['error_code']=='dns_failed'
    assert 'private diagnostics' not in str(result) and not store.recent('fulltext')


def test_pdf_may_use_alternate_explicitly_oa_location_after_first_refuses_access(tmp_path):
    store,_,p,paper,search=seed(tmp_path)
    metadata=work(locations=[{**work()['best_oa_location'],'pdf_url':'https://archive.test/open.pdf'}])
    def handler(req):
        if req.headers['host']=='api.openalex.org':return httpx.Response(200,json=metadata)
        if req.headers['host']=='papers.test':return httpx.Response(403)
        return httpx.Response(200,content=pdf_bytes())
    result=engine(store,handler).acquire(search['id'],paper['id'],p['id'])
    assert result['status']=='imported' and len(result['attempts'])==1 and result['request_count']==3


def test_cross_project_unselected_paper_and_arbitrary_client_url_stop_before_network(tmp_path):
    store,projects,p,paper,search=seed(tmp_path)
    other=projects.create('Other','Other')
    oa=engine(store,lambda req:pytest.fail('Network must not be reached'))
    with pytest.raises(ValueError,match='不属于'):oa.acquire(search['id'],paper['id'],other['id'])
    with pytest.raises(ValueError,match='本次'):oa.acquire(search['id'],'unknown',p['id'])
    with TestClient(create_app(store.root,open_access=oa)) as client:
        r=client.post(f"/api/papers/{search['id']}/fulltext",json={'paper_id':paper['id'],'project_id':p['id'],'url':'https://papers.test/a.pdf'})
        assert r.status_code==422
        assert client.post(f"/api/papers/{search['id']}/fulltext",json={'paper_id':paper['id']}).status_code==422
    projects.delete(p['id'],p['title'])
    with pytest.raises(ValueError,match='删除'):oa.acquire(search['id'],paper['id'],p['id'])
