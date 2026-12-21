"""Isolated LangChain/LangGraph worker; never loads an openJiuwen SDK."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from .team_bridge import PREFIX


def emit(event):
    print(PREFIX + json.dumps(event, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--scripted', action='store_true')
    args = parser.parse_args()
    packet = json.loads(sys.stdin.readline())
    from .model import ModelSettings
    from .graph_runtime import ResearchGraph, GraphStop
    state, graph = {}, None
    try:
        task_type = packet['task_type']
        if task_type == 'literature_discovery':
            from .paper_discovery import DiscoveryFlow
            flow = DiscoveryFlow(packet, state)
            if args.scripted:
                from .scripted_discovery import fixture_catalog
                flow.catalog = fixture_catalog(flow.store)
        else:
            if task_type == 'qa':
                from .document_flow import DocumentFlow
                flow = DocumentFlow(packet, state)
            elif task_type == 'article_review':
                from .article_flow import ArticleReviewFlow
                flow = ArticleReviewFlow(packet, state)
            elif task_type == 'evidence_matrix':
                from .matrix_flow import MatrixFlow
                flow = MatrixFlow(packet, state)
            else:
                from .investigation import InvestigationFlow
                flow = InvestigationFlow(packet, state)
            from .feedback import FeedbackFlow
            from .planning import LeaderPlanning
            flow = LeaderPlanning(FeedbackFlow(flow), task_type, packet['limits'])
        graph = ResearchGraph(packet, flow, ModelSettings.from_env(), emit=emit, simulated=args.scripted)
        if args.scripted:
            from .testing_models import scripted_factory
            graph.model_factory = scripted_factory(flow, packet)
        result = asyncio.run(graph.run())
    except Exception as exc:
        code = getattr(exc, 'code', 'provider_or_contract_error')
        message = str(exc) if isinstance(exc, GraphStop) else 'LangGraph 调用或结构化合同失败；未发布结果，未自动回退'
        result = {**state, 'error': message, 'approved': False}
        if graph:
            if not graph.ledger.failure: graph.ledger.failure = {'code': code, 'exception_type': type(exc).__name__}
            result['team'] = graph.ledger.report()
        else:
            result['team'] = {'failure': {'code': code, 'exception_type': type(exc).__name__}}
    finally:
        if graph: graph.ledger.db.close()
    emit({'type': 'final_result', 'result': result})


if __name__ == '__main__': main()
