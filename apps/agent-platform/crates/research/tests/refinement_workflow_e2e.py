"""Real local Temporal/service test of review-directed edits; no live calls."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile

repo=Path(__file__).resolve().parents[5]
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module
stack_module=load('stack',repo/'scripts/ai/agent-platform/dev/stack.py')
checks=load('checks',repo/'apps/agent-platform/tests/e2e_local.py')
fixture_cache = Path.home() / '.cache/agent-platform/tmp'
fixture_cache.mkdir(parents=True, exist_ok=True)
original=(repo/'scripts/ai/agent-platform/dev/mock_kagent.py').read_text()
old='''                if 'plan' in agent: answer = {'tasks': ['Examine the evidence']}
                elif 'research' in agent: answer = {'finding': 'Fixture finding with a traceable source.'}
                elif 'draft' in agent: answer = {'markdown': '# Fixture report\\n\\nFixture finding with a traceable source.'}
                elif 'review' in agent:
                    answer = {'approved': True, 'draft_id': recursive(prompt, 'draft_id'), 'draft_digest': recursive(prompt, 'draft_digest'), 'feedback': []}'''
new='''                if 'plan' in agent:
                    answer = {'tasks':['Examine the evidence']} if prompt.get('cycle') == 1 else {'tasks':[],'edit_tasks':['revise finding','revise heading'],'rewrite_required':False}
                elif 'research' in agent:
                    answer = {'finding':'Fixture finding with a traceable source.','sources':[{'url':f'https://example.org/{i}','title':f'Source {i}'} for i in range(12)],'limitations':[f'Caveat {i}' for i in range(12)]}
                elif 'edit' in agent:
                    before = '# Fixture report' if prompt.get('task') == 'revise heading' else 'Fixture finding with a traceable source.'
                    after = '# Revised report' if prompt.get('task') == 'revise heading' else 'Revised sourced finding.'
                    answer = {'draft_id':prompt['draft_id'],'draft_digest':prompt['draft_digest'],'patches':[{'before':before,'after':after}]}
                elif 'draft' in agent: answer = {'markdown': '# Fixture report\\n\\nFixture finding with a traceable source.'}
                elif 'review' in agent:
                    approved = prompt.get('cycle') != 1
                    answer = {'approved':approved,'draft_id':recursive(prompt,'draft_id'),'draft_digest':recursive(prompt,'draft_digest'),'feedback':[] if approved else ['Revise the finding and heading.']}'''
if old not in original:raise RuntimeError('mock Kagent fixture contract changed')
with tempfile.TemporaryDirectory(prefix='agent-refinement-fixture-',dir=fixture_cache) as temporary:
    fixture=Path(temporary);(fixture/'mock_kagent.py').write_text(original.replace(old,new));stack_module.HERE=fixture
    stack=stack_module.Stack();stack.env.update({'TEST_MODE':'false','RESEARCH_ALLOW_UNVERIFIED_REPORTS':'true','KAGENT_EDIT_AGENT':'fixture-edit'})
    success=False
    try:
        stack.start();run_id=checks.create(stack,'Refinement integration fixture')
        state=checks.wait_for('refined report',lambda:(state if (state:=checks.run_state(stack,run_id))['status']=='completed' else None),seconds=120)
        status,report=checks.request(stack,'/artifacts/'+state['artifact_id']);assert status==200
        content=report['content'];assert not content['partial'] and 'Revised sourced finding.' in content['markdown'] and '# Revised report' in content['markdown']
        assert content['markdown'].count('https://example.org/')==12 and len(content['proposals'])==2
        query=f"SELECT agent_name,count(*) FROM agent_operations WHERE run_id='{run_id}' GROUP BY agent_name ORDER BY agent_name"
        rows=subprocess.check_output(['psql',stack.env['DATABASE_URL'],'-XqAt','-c',query],env=stack.env,text=True)
        counts=dict(line.split('|') for line in rows.splitlines())
        assert counts.get('fixture-plan')=='3' and counts.get('fixture-scoped-research')=='1' and counts.get('fixture-draft')=='1' and counts.get('fixture-edit')=='2' and counts.get('fixture-review')=='2',counts
        print('PASS: real Temporal/service refinement uses one initial writer, two planned editors, no extra investigator or writer, retains 12 sources, and publishes after exact review')
        success=True
    finally:stack.close(success)
