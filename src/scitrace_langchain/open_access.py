"""DOI-bound OA lookup and bounded, public-network-only PDF acquisition."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import socket
import threading
import time
from urllib.parse import parse_qs, quote, urljoin, urlsplit
from xml.etree import ElementTree

import httpx

from .fulltext import MAX_BYTES, import_fulltext, original_bytes
from .papers import normalize_doi
from .projects import Projects
from .store import now

OPENALEX = 'https://api.openalex.org/works/https://doi.org/'
MAX_LOCATIONS = 3
PMC_CLOUD = 'https://pmc-oa-opendata.s3.amazonaws.com'
PMC_BUCKET = 'pmc-oa-opendata'
PMC_NS = '{http://s3.amazonaws.com/doc/2006-03-01/}'


class AcquisitionError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def public_url(value):
    try:
        url = httpx.URL(value)
        if (not isinstance(value, str) or len(value) > 4096 or url.scheme != 'https' or
                not url.host or url.userinfo or url.port not in (None, 443) or url.fragment):
            raise ValueError
        host = url.host.lower().rstrip('.')
        if host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')):
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and not address.is_global:
            raise ValueError
    except (ValueError, TypeError, httpx.InvalidURL):
        raise AcquisitionError('unsafe_url', '全文链接不是允许的公开 HTTPS 地址') from None
    return url


class PublicTransport(httpx.BaseTransport):
    """Resolve every hop, reject mixed/private DNS, then pin the actual TLS socket.

    Host and TLS SNI remain the original hostname; no second DNS lookup can
    redirect the socket to a private address. No environment proxy or cookies.
    An injected transport/resolver is for explicit offline tests only.
    """
    def __init__(self, *, transport=None, resolver=None):
        self.injected = transport
        self.resolver = resolver or socket.getaddrinfo
        self.transports = []

    def handle_request(self, request):
        url = public_url(str(request.url))
        hostname=url.raw_host.decode('ascii')
        try:
            answers = self.resolver(hostname, 443, type=socket.SOCK_STREAM)
            addresses = list(dict.fromkeys(a[4][0] for a in answers))
            if not addresses or any(not ipaddress.ip_address(a).is_global for a in addresses):
                raise AcquisitionError('unsafe_address', '全文地址解析到非公开网络，已停止')
        except (socket.gaierror, OSError, ValueError) as exc:
            if isinstance(exc, AcquisitionError):
                raise
            raise AcquisitionError('dns_failed', '全文服务器地址解析失败') from None
        headers = {'Host': '['+hostname+']' if ':' in hostname else hostname, 'User-Agent': 'SciTrace-LangChain/0.1.0 open-access-reader',
                   'Accept': request.headers.get('accept', '*/*'), 'Accept-Encoding': 'identity'}
        pinned = httpx.Request('GET', url.copy_with(host=addresses[0]), headers=headers,
            extensions={**request.extensions, 'sni_hostname': hostname})
        transport = self.injected or httpx.HTTPTransport(retries=0, trust_env=False)
        if transport not in self.transports:
            self.transports.append(transport)
        return transport.handle_request(pinned)

    def close(self):
        for transport in self.transports:
            transport.close()


class OpenAccess:
    def __init__(self, store, *, transport=None, resolver=None):
        self.store, self.transport, self.resolver = store, transport, resolver
        self.slot = threading.BoundedSemaphore(1)

    def _get(self, client, url, *, limit, deadline, requests, pdf=False):
        for hop in range(5):
            if time.monotonic() >= deadline:
                raise AcquisitionError('time_limit', '全文获取达到时间限制')
            url = str(public_url(url))
            requests.append({'kind': 'pdf' if pdf else 'metadata', 'hop': hop})
            try:
                # PublicTransport deliberately forwards no cookie/auth headers,
                # including those that httpx might learn from an earlier reply.
                with client.stream('GET', url, headers={'Accept': 'application/pdf' if pdf else 'application/json'}) as r:
                    requests[-1]['http_status'] = r.status_code
                    if r.status_code in (301, 302, 303, 307, 308):
                        if not r.headers.get('location'):
                            raise AcquisitionError('invalid_redirect', '下载服务器返回无目标的跳转')
                        url = urljoin(url, r.headers['location'])
                        continue
                    if r.status_code == 404:
                        raise AcquisitionError('not_found', '来源中没有找到对应记录或文件')
                    if r.status_code in (401, 403):
                        raise AcquisitionError('access_denied', '来源要求登录或拒绝自动下载；可通过原文链接自行获取后导入')
                    if r.status_code != 200:
                        raise AcquisitionError('http_error', f'来源返回 HTTP {r.status_code}，本次没有自动重试')
                    length = r.headers.get('content-length', '')
                    if length.isdecimal() and int(length) > limit:
                        raise AcquisitionError('too_large', '全文超过 8 MB 或元数据超过允许大小')
                    parts, size = [], 0
                    for part in r.iter_bytes(chunk_size=65536):
                        if time.monotonic() >= deadline:
                            raise AcquisitionError('time_limit', '全文获取达到时间限制')
                        size += len(part)
                        if size > limit:
                            raise AcquisitionError('too_large', '全文超过 8 MB 或元数据超过允许大小')
                        parts.append(part)
                    data = b''.join(parts)
                    if pdf and not data.startswith(b'%PDF-'):
                        raise AcquisitionError('not_pdf', '来源返回网页或非 PDF 内容，未作为全文导入')
                    return data, url
            except httpx.HTTPError:
                raise AcquisitionError('network_error', '全文来源网络请求失败，本次没有自动重试') from None
        raise AcquisitionError('redirect_limit', '全文链接跳转过多，已停止')

    def _lookup(self, client, doi, deadline, requests):
        data, _ = self._get(client, OPENALEX + quote(doi, safe='/'), limit=1_000_000,
                             deadline=deadline, requests=requests)
        try:
            work = json.loads(data)
            if not isinstance(work, dict) or normalize_doi(work.get('doi')) != doi:
                raise ValueError
            locations = work.get('locations', [])
            if locations is None:locations=[]
            oa = work.get('open_access')
            if oa is None:oa={}
            if not isinstance(locations, list) or not isinstance(oa,dict):
                raise ValueError
        except (TypeError, ValueError):
            raise AcquisitionError('identity_mismatch', '开放获取记录的 DOI 或数据格式无法核对，未下载') from None
        candidates, landing, seen = [], [], set()
        for loc in [work.get('best_oa_location'), *locations[:100]]:
            if not isinstance(loc, dict) or loc.get('is_oa') is not True:
                continue
            for key in ('landing_page_url', 'pdf_url'):
                link = loc.get(key)
                if not link:
                    continue
                try:
                    link = str(public_url(link))
                except AcquisitionError:
                    continue
                if key == 'landing_page_url' and link not in landing:
                    landing.append(link)
                elif key == 'pdf_url' and link not in seen:
                    seen.add(link)
                    candidates.append({'pdf_url': link, 'landing_page_url': loc.get('landing_page_url'),
                        'license': loc.get('license') if isinstance(loc.get('license'),str) else None,
                        'version': loc.get('version') if isinstance(loc.get('version'),str) else None,
                        'host_type': (loc.get('source') or {}).get('type') if isinstance(loc.get('source'), dict) else None,
                        'oa_asserted_by': 'OpenAlex', 'oa_status': oa.get('oa_status')})
        return candidates[:MAX_LOCATIONS], landing[:3], hashlib.sha256(data).hexdigest()

    def _pmc_cloud(self, client, doi, candidates, landing, deadline, requests):
        """Resolve only a PMC ID already supplied by DOI-verified OA metadata.

        PMC retired the legacy OA utility in August 2026. The public S3 dataset
        lists article versions and supplies DOI-bound license/file metadata.
        Never guess version 1 or scrape the browser challenge page.
        """
        pmcids = []
        for link in [*landing, *(c['pdf_url'] for c in candidates)]:
            url = public_url(link)
            if url.host not in ('pmc.ncbi.nlm.nih.gov', 'www.ncbi.nlm.nih.gov', 'ncbi.nlm.nih.gov'):
                continue
            match = re.match(r'^/(?:pmc/)?articles/(?:PMC)?([1-9][0-9]{0,11})(?:/|$)', url.path)
            if match and 'PMC' + match[1] not in pmcids:
                pmcids.append('PMC' + match[1])
        # One identified article, at most three versions and three cloud PDFs.
        for pmcid in pmcids[:1]:
            def cloud_get(url, limit):
                data, final = self._get(client, url, limit=limit, deadline=deadline, requests=requests)
                if final != url:
                    raise AcquisitionError('pmc_untrusted_redirect', 'PMC 官方云元数据发生非预期跳转，未下载')
                return data
            listing_url = str(httpx.URL(PMC_CLOUD + '/', params={
                'list-type': '2', 'prefix': pmcid + '.', 'delimiter': '/', 'max-keys': '10'}))
            listing = cloud_get(listing_url, 100_000)
            try:
                # ElementTree does not load external entities; also reject DTDs
                # explicitly rather than accepting entity-expanded listing data.
                listing_text = listing.decode('utf-8-sig')
                if ('\x00' in listing_text or '<!DOCTYPE' in listing_text.upper() or
                        '<!ENTITY' in listing_text.upper()):
                    raise ValueError
                root = ElementTree.fromstring(listing_text)
                if (root.tag != PMC_NS + 'ListBucketResult' or
                        root.findtext(PMC_NS + 'Name') != PMC_BUCKET or
                        root.findtext(PMC_NS + 'IsTruncated') != 'false'):
                    raise ValueError
                prefixes = [node.text or '' for node in root.findall(PMC_NS + 'CommonPrefixes/' + PMC_NS + 'Prefix')]
                if len(prefixes) > 3 or len(set(prefixes)) != len(prefixes):
                    raise ValueError
                versions = []
                for prefix in prefixes:
                    match = re.fullmatch(re.escape(pmcid) + r'\.([1-9][0-9]{0,5})/', prefix)
                    if not match: raise ValueError
                    versions.append(int(match[1]))
            except (ValueError, ElementTree.ParseError):
                raise AcquisitionError('pmc_invalid_listing', 'PMC 版本列表无效或超过三版本限制，未猜测下载地址') from None
            verified = []
            for version in versions:
                metadata_url = f'{PMC_CLOUD}/metadata/{pmcid}.{version}.json'
                raw = cloud_get(metadata_url, 1_000_000)
                try:
                    item = json.loads(raw)
                    if (not isinstance(item, dict) or item.get('pmcid') != pmcid or
                            type(item.get('version')) is not int or item['version'] != version or
                            normalize_doi(item.get('doi')) != doi):
                        raise ValueError
                except (ValueError, TypeError):
                    raise AcquisitionError('identity_mismatch', 'PMC 元数据的 DOI、文章或版本不一致，未下载') from None
                if item.get('is_retracted') is not False:
                    raise AcquisitionError('pmc_retracted', 'PMC 记录为撤稿或撤稿状态不明，未自动导入')
                license_code = item.get('license_code')
                if (item.get('is_pmc_openaccess') is not True or type(item.get('is_manuscript')) is not bool or
                        not isinstance(license_code, str) or not license_code.strip() or len(license_code) > 80):
                    raise AcquisitionError('pmc_not_open', 'PMC 没有提供可核对的开放许可与版本信息，未下载')
                # Convert only the exact official bucket/key named by metadata.
                # MD5 is the official transfer checksum; SHA-256 is saved too.
                path = f'/{pmcid}.{version}/{pmcid}.{version}.pdf'
                try:
                    link = urlsplit(item.get('pdf_url') or '')
                    params = parse_qs(link.query, strict_parsing=True)
                    checksum = params.get('md5', [''])[0]
                    allowed_host = PMC_BUCKET if link.scheme == 's3' else urlsplit(PMC_CLOUD).hostname
                    if (link.scheme not in ('s3', 'https') or link.netloc != allowed_host or link.path != path or
                            link.fragment or set(params) != {'md5'} or len(params['md5']) != 1 or
                            not re.fullmatch('[0-9a-fA-F]{32}', checksum)):
                        raise ValueError
                except (ValueError, TypeError, AttributeError):
                    raise AcquisitionError('pmc_invalid_pdf', 'PMC 未提供对应版本的官方 PDF 与校验和，未下载') from None
                verified.append({'pdf_url': PMC_CLOUD + path,
                    'landing_page_url': f'https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/',
                    'license': license_code.strip(), 'version': 'acceptedVersion' if item['is_manuscript'] else 'publishedVersion',
                    'host_type': 'repository', 'oa_asserted_by': 'PMC Open Access Cloud', 'oa_status': 'green',
                    'pmcid': pmcid, 'pmc_version': version, 'pmc_metadata_url': metadata_url,
                    'pmc_metadata_sha256': hashlib.sha256(raw).hexdigest(), 'expected_md5': checksum.lower()})
            # Version numbers are not a publication preference. Prefer the
            # explicitly identified publisher version over an author manuscript.
            yield from sorted(verified, key=lambda c: c['version'] != 'publishedVersion')

    def _candidate_stream(self, client, doi, candidates, landing, deadline, requests, value):
        yield from candidates
        try:
            yield from self._pmc_cloud(client, doi, candidates, landing, deadline, requests)
        except AcquisitionError as exc:
            value['attempts'].append({'code': exc.code, 'message': str(exc), 'source': 'PMC Open Access Cloud'})
            value.update(status='download_failed', message=str(exc))

    def acquire(self, search_id, paper_id, project_id, *, base_snapshot_id=None):
        projects = Projects(self.store)
        projects.get(project_id)
        if base_snapshot_id:self.store.require_active_snapshot(base_snapshot_id)
        if not isinstance(search_id, str) or not search_id.startswith('paper_search_'):
            raise ValueError('需要论文检索记录')
        if not projects.contains(project_id, search_id, 'paper_search'):
            raise ValueError('检索记录不属于当前项目，请先明确加入项目')
        if base_snapshot_id and not projects.contains(project_id, base_snapshot_id, 'snapshot'):
            raise ValueError('目标文档版本不属于当前项目')
        search=self.store.get(search_id)
        paper = next((p for p in [*search['papers'],*search.get('related_papers',[])] if p['id'] == paper_id), None)
        if paper is None:
            raise ValueError('请选择本次检索结果中的论文')
        doi = normalize_doi(paper['doi'])
        if not self.slot.acquire(blocking=False):
            raise ValueError('已有全文获取正在执行，请等待结束')
        try:
            # Repeated clicks reuse a verified import, scoped to this project.
            with self.store.connect() as db:
                rows = db.execute("SELECT id FROM records WHERE kind='paper_fulltext' AND "
                    "json_extract(payload,'$.project_id')=? AND json_extract(payload,'$.doi')=? "
                    "AND json_extract(payload,'$.status')='imported' ORDER BY rowid DESC", (project_id, doi)).fetchall()
            for row in rows:
                old = self.store.get(row['id'])
                original_bytes(self.store, old['fulltext_id'])
                self.store.require_active_snapshot(old['snapshot_id'])
                if base_snapshot_id and base_snapshot_id!=old['snapshot_id']:
                    full_snapshot=old.get('fulltext_snapshot_id',old['snapshot_id'])
                    merged=projects.merge(project_id,[base_snapshot_id,full_snapshot])
                    reuse={k:v for k,v in old.items() if k not in ('id','merge_warning')}
                    reuse.update(search_id=search_id,paper_id=paper_id,reused=True,request_count=0,requests=[],
                        attempts=[],seconds=0,checked_at=now(),snapshot_id=merged['snapshot_id'],
                        fulltext_snapshot_id=full_snapshot,reused_from=old['id'])
                    result=self.store.save('paper_fulltext',reuse)
                    projects.attach(project_id,result['id'],'paper_fulltext')
                    return result
                return {**old, 'reused': True, 'request_count': 0}
            return self._acquire(search_id, paper, project_id, base_snapshot_id)
        finally:
            self.slot.release()

    def _acquire(self, search_id, paper, project_id, base_snapshot_id):
        started, deadline, requests = time.monotonic(), time.monotonic() + 90, []
        value = {'search_id': search_id, 'paper_id': paper['id'], 'doi': normalize_doi(paper['doi']),
            'title': paper['title'], 'project_id': project_id, 'checked_at': now(), 'provider': 'OpenAlex',
            'model_calls': 0, 'status': 'not_found', 'attempts': [], 'landing_pages': [],
            'scope': 'Provider-declared OA locations; PDF identity/reading order still needs human checking. No paywall bypass.'}
        transport = PublicTransport(transport=self.transport, resolver=self.resolver)
        try:
            with httpx.Client(transport=transport, trust_env=False, follow_redirects=False,
                              timeout=httpx.Timeout(12, connect=5), limits=httpx.Limits(max_connections=1)) as client:
                candidates, landing, receipt = self._lookup(client, value['doi'], deadline, requests)
                value.update(landing_pages=landing, metadata_sha256=receipt,
                    message='没有找到可直接下载的开放获取 PDF；不代表论文不存在或没有其他可用版本')
                if landing and not candidates:
                    value.update(status='landing_page_only', message='找到开放获取网页，但没有可直接下载的 PDF；可打开原文页面自行获取后导入')
                for candidate in self._candidate_stream(client, value['doi'], candidates, landing, deadline, requests, value):
                    try:
                        data, final_url = self._get(client, candidate['pdf_url'], limit=MAX_BYTES,
                            deadline=deadline, requests=requests, pdf=True)
                        if candidate.get('expected_md5'):
                            if final_url != candidate['pdf_url']:
                                raise AcquisitionError('pmc_untrusted_redirect', 'PMC 官方 PDF 发生非预期跳转，未导入')
                            if hashlib.md5(data).hexdigest() != candidate['expected_md5']:
                                raise AcquisitionError('checksum_mismatch', 'PDF 与 PMC 官方校验和不一致，未导入')
                    except AcquisitionError as exc:
                        value['attempts'].append({'code': exc.code, 'message': str(exc),
                            'source': candidate['oa_asserted_by']})
                        value.update(status='download_failed', message=str(exc))
                        continue
                    acquisition = {**candidate, 'resolved_pdf_url': final_url, 'doi': value['doi'],
                        'search_id': search_id, 'paper_id': paper['id'], 'retrieved_at': now(),
                        'metadata_sha256': receipt, 'original_sha256': hashlib.sha256(data).hexdigest(),
                        'identity_check': 'Provider DOI matched; PDF bibliographic identity not independently verified.'}
                    try:
                        imported = import_fulltext(self.store, paper['id'] + '.pdf', data,
                            project_id=project_id, acquisition=acquisition, bibliography=paper)
                    except ValueError as exc:
                        value['attempts'].append({'code': 'parse_failed', 'message': str(exc)})
                        value.update(status='parse_failed', message=str(exc))
                        continue
                    value.update(imported, acquisition=acquisition, status='imported',
                        message='开放获取 PDF 已保存并加入当前项目；请核对版本、正文与解析警告')
                    if base_snapshot_id:
                        # Preserve the selected working documents as a new immutable
                        # version. A merge error does not mislabel the PDF import.
                        try:
                            merged = Projects(self.store).merge(project_id, [base_snapshot_id, imported['snapshot_id']])
                            value.update(fulltext_snapshot_id=imported['snapshot_id'], snapshot_id=merged['snapshot_id'])
                        except ValueError as exc:
                            value['merge_warning'] = str(exc)
                    break
        except AcquisitionError as exc:
            value.update(status='provider_error', message=str(exc), error_code=exc.code)
        value.update(request_count=len(requests), requests=requests, seconds=round(time.monotonic()-started, 3))
        result = self.store.save('paper_fulltext', value)
        Projects(self.store).attach(project_id, result['id'], 'paper_fulltext')
        return result
