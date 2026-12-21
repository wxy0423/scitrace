"""Exercise actual LangChain agents and LangGraph with explicit offline models."""
from pathlib import Path
import argparse
import json

from scitrace_langchain.model import ModelSettings
from scitrace_langchain.team_bridge import LangGraphBridge
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store
from scitrace_langchain.projects import Projects


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--task-type', default='qa', choices=['qa', 'research', 'implementation', 'article_review', 'evidence_matrix', 'literature_discovery'])
    p.add_argument('--revision', action='store_true')
    p.add_argument('--feedback', action='store_true')
    p.add_argument('--lean', action='store_true')
    p.add_argument('--exercise-discovery-repair', action='store_true',
        help='Explicit fixture: submit a bad metadata quote field, then verify one correction.')
    args = p.parse_args()
    if args.task_type != 'qa' and (args.revision or args.feedback):
        p.error('--revision/--feedback 只用于 qa 冒烟；其他 task type 的脚本化固定输出不支持这两个开关')
    if args.output.exists(): p.error('Use a new output directory to preserve prior receipts.')
    store = Store(args.output/'workspace')
    project = Projects(store).create('LangGraph 离线验收', 'fall detection')
    real = LangGraphBridge(ModelSettings())
    class ExplicitOfflineBridge:
        def run(self, *a, **kw):
            return real.run(*a, **kw, scripted=True,
                test_options={'revision': args.revision, 'feedback': args.feedback, 'lean': args.lean,
                    'wrong_discovery_field': args.exercise_discovery_repair})
    service = Service(store, team=ExplicitOfflineBridge())
    snapshot = service.demo()['snapshot_id']
    options = {}
    if args.task_type == 'article_review':
        from scitrace_langchain.manuscripts import create_manuscript
        import scitrace_langchain
        demo = Path(scitrace_langchain.__file__).parent/'demo/academic'
        snapshot = store.ingest([{'source': 'independent.md', 'text': (demo/'fall_detection_references.md').read_text(encoding='utf-8')}])['snapshot_id']
        article = create_manuscript(store, '跌倒检测测试原稿', (demo/'fall_detection_example.md').read_text(encoding='utf-8'))
        Projects(store).attach(project['id'], article['id'], 'manuscript')
        options['manuscript_id'] = article['id']
    if args.task_type == 'evidence_matrix':
        snapshot = store.ingest([{'source': 'paper-A.md', 'text': 'Fall detection method uses a threshold. Data are simulated falls. No clinical validation.'},
            {'source': 'paper-B.md', 'text': 'Fall detection method uses a temporal classifier. Data are simulated falls. Held-out subjects.'}])['snapshot_id']
        options['matrix_fields'] = [{'id': 'method', 'label': '方法', 'question': 'What method is provided?'},
            {'id': 'unreported', 'label': '未提供', 'question': 'What clinical validation?'}]
    Projects(store).attach(project['id'], snapshot, 'snapshot')
    if args.task_type == 'literature_discovery':
        from scitrace_langchain.api import PaperSearchInput
        from scitrace_langchain.paper_discovery import PaperDiscovery
        request = PaperSearchInput(topic='跌倒检测 深度学习', discovery_mode='team')
        result = PaperDiscovery(store, ExplicitOfflineBridge()).run(request.model_dump(exclude={'project_id', 'discovery_mode'}), project_id=project['id'])
        passed = result.get('retrieval_phase') == 'agent_reviewed'
        if args.exercise_discovery_repair:
            stages = result.get('team', {}).get('graph_tasks_completed', [])
            passed = passed and 'docs_revise' in stages and 'docs_rereview' in stages
    else:
        result = service.ask(snapshot, '修改日志配置后是否需要重启服务' if args.task_type == 'qa' else '分析资料中的方法、适用条件与证据缺口',
            mode='team', task_type=args.task_type, planning_mode='adaptive' if args.lean else 'template', project_id=project['id'], **options)
        replay = service.replay(result['id'])
        passed = result['status'] == 'success' and replay['matches_saved_gate'] and replay['audit']['ok']
    (args.output/'record.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    team = result.get('team', {})
    summary = {'passed': passed, 'task_type': args.task_type, 'record_id': result['id'],
        'status': result.get('status', result.get('retrieval_phase')), 'error': result.get('error'),
        'failure': team.get('failure'), 'roles_called': [r['role'] for r in team.get('roles', []) if r['called']],
        'usage': team.get('usage'), 'parallel': team.get('parallel', {}).get('peak_parallel_specialist_requests'),
        'task_state_verified': team.get('task_verification', {}).get('verified')}
    (args.output/'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == '__main__': raise SystemExit(main())
