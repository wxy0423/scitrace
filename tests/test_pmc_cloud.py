"""Official PMC cloud fallback: DOI/version/license and binary identity boundaries."""
import hashlib

import httpx
import pytest

from scitrace_langchain.fulltext import original_bytes
from test_open_access import DOI, engine, seed, work
from test_workspace import pdf_bytes


HOST = 'pmc-oa-opendata.s3.amazonaws.com'
PMCID = 'PMC11014000'


def pmc_work():
    return work(locations=[{'is_oa': True,
        'landing_page_url': 'https://www.ncbi.nlm.nih.gov/pmc/articles/11014000',
        'pdf_url': f'https://pmc.ncbi.nlm.nih.gov/articles/{PMCID}/pdf/old.pdf'}])


def listing(versions=(1,)):
    prefixes = ''.join(f'<CommonPrefixes><Prefix>{PMCID}.{v}/</Prefix></CommonPrefixes>' for v in versions)
    return ('<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        '<Name>pmc-oa-opendata</Name><IsTruncated>false</IsTruncated>' + prefixes + '</ListBucketResult>').encode()


def metadata(data, version=1, **updates):
    value = {'pmcid': PMCID, 'version': version, 'doi': DOI, 'is_pmc_openaccess': True,
        'is_manuscript': False, 'is_retracted': False, 'license_code': 'CC BY',
        'pdf_url': f's3://pmc-oa-opendata/{PMCID}.{version}/{PMCID}.{version}.pdf?md5={hashlib.md5(data).hexdigest()}'}
    value.update(updates)
    return value


def handler_for(data, *, versions=(1,), records=None, xml=None):
    seen = []
    def handler(req):
        host, path = req.headers['host'], req.url.path
        seen.append((host, path))
        assert not any(k in req.headers for k in ('authorization', 'cookie', 'x-api-key'))
        if host == 'api.openalex.org': return httpx.Response(200, json=pmc_work())
        if host == 'papers.test': return httpx.Response(403)
        if host == 'pmc.ncbi.nlm.nih.gov': return httpx.Response(200, content=b'<html>Browser challenge</html>')
        assert host == HOST
        if path == '/':
            assert req.url.params['prefix'] == PMCID + '.'
            return httpx.Response(200, content=listing(versions) if xml is None else xml)
        if path.startswith('/metadata/'):
            v = int(path.rsplit('.', 2)[1])
            return httpx.Response(200, json=(records or {}).get(v, metadata(data, v)))
        assert path in [f'/{PMCID}.{v}/{PMCID}.{v}.pdf' for v in versions]
        return httpx.Response(200, content=data)
    return handler, seen


def test_real_button_flow_uses_official_cloud_after_publisher_403_and_pmc_html(tmp_path):
    store, projects, p, paper, search = seed(tmp_path)
    data = pdf_bytes()
    handler, seen = handler_for(data)
    result = engine(store, handler).acquire(search['id'], paper['id'], p['id'])
    assert result['status'] == 'imported', result
    assert [a['code'] for a in result['attempts']] == ['access_denied', 'not_pdf']
    assert result['model_calls'] == 0 and result['request_count'] == 6
    acquisition = result['acquisition']
    assert acquisition['oa_asserted_by'] == 'PMC Open Access Cloud'
    assert acquisition['pmcid'] == PMCID and acquisition['license'] == 'CC BY'
    assert acquisition['version'] == 'publishedVersion'
    assert acquisition['pmc_metadata_sha256'] and acquisition['metadata_sha256']
    assert acquisition['resolved_pdf_url'] == f'https://{HOST}/{PMCID}.1/{PMCID}.1.pdf'
    assert original_bytes(store, result['fulltext_id'])[1] == data
    assert projects.contains(p['id'], result['snapshot_id'], 'snapshot') and store.audit()['ok']
    assert len(seen) == 6


def test_cloud_discovers_version_two_and_prefers_published_over_higher_manuscript(tmp_path):
    store, _, p, paper, search = seed(tmp_path)
    data = pdf_bytes()
    handler, seen = handler_for(data, versions=(2, 4), records={4: metadata(data, 4, is_manuscript=True)})
    result = engine(store, handler).acquire(search['id'], paper['id'], p['id'])
    assert result['status'] == 'imported', result
    assert result['acquisition']['pmc_version'] == 2
    assert not any(path.endswith('.1.json') or path.endswith('.4.pdf') for _, path in seen)


@pytest.mark.parametrize('changes,code', [
    ({'doi': '10.1234/wrong'}, 'identity_mismatch'),
    ({'pmcid': 'PMC999999'}, 'identity_mismatch'),
    ({'version': 2}, 'identity_mismatch'),
    ({'is_pmc_openaccess': False}, 'pmc_not_open'),
    ({'license_code': ''}, 'pmc_not_open'),
    ({'is_retracted': True}, 'pmc_retracted'),
    ({'pdf_url': 's3://other-bucket/secret.pdf'}, 'pmc_invalid_pdf'),
    ({'pdf_url': f's3://pmc-oa-opendata/{PMCID}.2/{PMCID}.2.pdf?md5=' + 'a'*32}, 'pmc_invalid_pdf'),
    ({'pdf_url': 'https://127.0.0.1/file.pdf'}, 'pmc_invalid_pdf'),
    ({'pdf_url': f's3://pmc-oa-opendata/{PMCID}.1/{PMCID}.1.pdf?md5=' + 'a'*32}, 'checksum_mismatch'),
])
def test_cloud_mismatches_never_import_or_reach_unapproved_pdf(tmp_path, changes, code):
    store, _, p, paper, search = seed(tmp_path)
    data = pdf_bytes()
    handler, seen = handler_for(data, records={1: metadata(data, **changes)})
    result = engine(store, handler).acquire(search['id'], paper['id'], p['id'])
    assert result['status'] != 'imported' and not store.recent('fulltext')
    assert result['attempts'][-1]['code'] == code, result
    assert all(host in ('api.openalex.org', 'papers.test', 'pmc.ncbi.nlm.nih.gov', HOST) for host, _ in seen)
    assert sum(path.endswith('.pdf') and host == HOST for host, path in seen) == (code == 'checksum_mismatch')


@pytest.mark.parametrize('xml', [
    b'<!DOCTYPE root [<!ENTITY evil SYSTEM "file:///etc/passwd">]><root>&evil;</root>',
    b'<ListBucketResult><CommonPrefixes><Prefix>../../private/</Prefix></CommonPrefixes></ListBucketResult>',
    listing((1, 2, 3, 4)),
    listing().replace(b'false', b'true'),
])
def test_cloud_listing_is_bounded_and_rejects_entities_and_untrusted_paths(tmp_path, xml):
    store, _, p, paper, search = seed(tmp_path)
    handler, seen = handler_for(pdf_bytes(), xml=xml)
    result = engine(store, handler).acquire(search['id'], paper['id'], p['id'])
    assert result['status'] != 'imported' and not store.recent('fulltext')
    assert not any(path.startswith('/metadata/') for _, path in seen)


def test_pdf_unmapped_control_glyphs_are_visible_and_original_bytes_unchanged(tmp_path, monkeypatch):
    from pypdf._page import PageObject
    from scitrace_langchain.fulltext import extract, import_fulltext
    store, _, p, _, _ = seed(tmp_path)
    data = pdf_bytes()
    raw = 'Formula symbol: \x00x\x01.\nReadable paragraph.\tKeep tabs.'
    monkeypatch.setattr(PageObject, 'extract_text', lambda *args, **kw: raw)
    result = extract('test.pdf', data)
    assert '\x00' not in result['text'] and '\x01' not in result['text']
    assert '�x�' in result['text'] and '\tKeep tabs.' in result['text']
    assert result['units'][0]['text_normalization']['counts'] == {'U+0000': 1, 'U+0001': 1}
    assert result['units'][0]['text_normalization']['raw_text_sha256'] == hashlib.sha256(raw.encode()).hexdigest()
    assert any('替换' in warning and '6' in warning for warning in result['warnings'])
    # Exercise the store boundary with the real worker return shape; production
    # continues to parse in a subprocess, not this in-process fixture.
    import json
    from types import SimpleNamespace
    import subprocess
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0,
        stdout=json.dumps({'ok': True, 'value': result})))
    imported = import_fulltext(store, 'test.pdf', data, project_id=p['id'])
    assert original_bytes(store, imported['fulltext_id'])[1] == data
    assert store.snapshot(imported['snapshot_id'])[1]
