"""Isolated Postgres/fake Kagent: evidence, finalization and exact edit assembly.

Run in the pinned dev shell. No cluster, public providers, or live models are used.
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

# These direct activity calls intentionally exercise retained pre-v4 protocol
# compatibility. New Temporal workflows are covered by tests/e2e_local.py.
repo = Path(__file__).resolve().parents[5]
def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
stack_module = load('stack', repo / 'scripts/ai/agent-platform/dev/stack.py')
checks = load('checks', repo / 'apps/agent-platform/tests/e2e_local.py')
fixture_cache = Path.home() / '.cache/agent-platform/tmp'
fixture_cache.mkdir(parents=True, exist_ok=True)
original = (repo / 'scripts/ai/agent-platform/dev/mock_kagent.py').read_text()
old = "                if 'plan' in agent: answer = {'tasks': ['Examine the evidence']}\n                elif 'research' in agent: answer = {'finding': 'Fixture finding with a traceable source.'}"
new = '''                if 'plan' in agent:
                    answer = ({'tasks':['first','E2E_CANCEL']} if 'CANCEL_FIXTURE' in payload else {'tasks':['first','second','unfinished']}) if prompt.get('cycle') == 1 else {'tasks':[],'edit_tasks':['first edit','second edit'],'rewrite_required':False}
                elif 'edit' in agent:
                    before = '# Fixture report' if prompt.get('cycle') == 3 and prompt.get('task') == 'second edit' else 'Fixture finding with a traceable source.'
                    answer = ({'invalid':'no patch'} if 'FAIL_EDIT' in payload and prompt.get('task') == 'first edit' else {'draft_id':prompt['draft_id'],'draft_digest':prompt['draft_digest'],'patches':[{'before':before,'after':'Revised scoped finding.'}]})
                elif 'research' in agent:
                    answer = {'finding':'Fixture finding with a traceable source.', 'sources':[{'url':f'https://example.org/{i}','title':f'Source {i}'} for i in range(12)], 'limitations':[f'Caveat {i}' for i in range(12)]}'''
if old not in original: raise RuntimeError('fixture contract changed')

def db(stack, query):
    return subprocess.check_output(['psql',stack.env['DATABASE_URL'],'-XqAt','-v','ON_ERROR_STOP=1','-c',query],env=stack.env,text=True).strip()

def activity(stack, payload, key, expected=200):
    req=urllib.request.Request(stack.env['RESEARCH_ACTIVITY_URL'],method='POST',headers={'Authorization':'Bearer '+stack.env['RESEARCH_ACTIVITY_TOKEN'],'Idempotency-Key':key,'Content-Type':'application/json'},data=json.dumps(payload).encode())
    try:
        with urllib.request.urlopen(req,timeout=40) as response: status,body=response.status,json.loads(response.read())
    except urllib.error.HTTPError as error: status,body=error.code,json.loads(error.read())
    assert status==expected,(status,body)
    return body

def request(run_id,brief,phase,cycle=1,**extra):
    data={'run_id':run_id,'phase':phase,'brief':{'revision':1,'instructions':[brief]},'cycle':cycle,'task':None,'findings':[],'feedback':[],'draft_id':None,'evidence_refs':True,'max_tasks':56}
    data.update(extra);return data

def sql_json(value): return json.dumps(value,separators=(',',':')).replace("'","''")

with tempfile.TemporaryDirectory(prefix='research-reference-fixture-',dir=fixture_cache) as tmp:
    fixture=Path(tmp);(fixture/'mock_kagent.py').write_text(original.replace(old,new))
    stack_module.HERE=fixture
    stack=stack_module.Stack();stack.env.update({'TEST_MODE':'false','RESEARCH_ALLOW_UNVERIFIED_REPORTS':'true','KAGENT_EDIT_AGENT':'fixture-edit'})
    success=False
    try:
        stack.start();stack.stop('dispatcher');stack.stop('worker')
        brief='Reference and finalization fixture';run_id=checks.create(stack,brief)
        db(stack,f"UPDATE runs SET state=jsonb_set(state,'{{status}}','\"running\"') WHERE id='{run_id}'")
        plan=activity(stack,request(run_id,brief,'plan'),'plan-1');assert plan['tasks']==['first','second','unfinished']
        first=activity(stack,request(run_id,brief,'research',task='first'),'research-first');ref=first['finding'];assert ref.startswith('finding:')
        op=ref.removeprefix('finding:');stored=json.loads(db(stack,f"SELECT finding::text FROM research_findings WHERE operation_id='{op}'"))
        assert len(stored['sources'])==12 and len(stored['limitations'])==12
        # Simulate a confirmed completed task whose HTTP result was not stored.
        # The fake task points at the already-created isolated Kagent fixture.
        second=request(run_id,brief,'research',task='second');new_id=str(uuid.uuid4());key='research-second';step='phase-'+hashlib.sha256(key.encode()).hexdigest()
        db(stack,f"INSERT INTO research_phase_receipts(run_id,idempotency_key,request) VALUES('{run_id}','{key}','{sql_json(second)}'::jsonb)")
        db(stack,f"INSERT INTO agent_operations(id,run_id,step_key,session_request_id,session_id,message_id,task_id,agent_revision,status,agent_namespace,agent_name,request_sha256,instruction_revision) SELECT '{new_id}',run_id,'{step}','session-harvest-{new_id}',session_id,'message-harvest-{new_id}',task_id,agent_revision,'completed',agent_namespace,agent_name,request_sha256,1 FROM agent_operations WHERE id='{op}'")
        final=activity(stack,request(run_id,brief,'finalize'),'finalize-1');assert final['approved'] and len(final['findings'])==2 and any('unfinished' in x for x in final['gaps'])
        assert activity(stack,request(run_id,brief,'finalize'),'finalize-1')==final
        assert db(stack,f"SELECT response->>'finding' FROM research_phase_receipts WHERE run_id='{run_id}' AND idempotency_key='{key}'")==f'finding:{new_id}'
        activity(stack,request(run_id,brief,'research',task='late'),'late',expected=409)
        common={'findings':final['findings'],'partial':True,'gaps':final['gaps']}
        draft=activity(stack,request(run_id,brief,'draft',**common),'draft-1');base_id,base_digest=draft['draft_id'],draft['draft_digest']
        content=json.loads(db(stack,f"SELECT content::text FROM research_artifacts WHERE id='{base_id}'"));assert content['partial'] and len(content['gaps'])==1 and 'Partial report' in content['markdown'] and content['markdown'].count('https://example.org/')==12
        bad=common | {'findings':['finding:'+str(uuid.uuid4())]};activity(stack,request(run_id,brief,'draft',**bad),'forged',expected=409)
        feedback=['Revise the requested scope'];base={'draft_id':base_id,'base_digest':base_digest,'feedback':feedback}
        plan2=activity(stack,request(run_id,brief,'plan',cycle=2,findings=final['findings'],**base),'plan-2');assert plan2['tasks']==[] and len(plan2['edit_tasks'])==2
        final2=activity(stack,request(run_id,brief,'finalize',cycle=2,findings=final['findings'],feedback=feedback),'finalize-2');common2={'findings':final2['findings'],'partial':True,'gaps':final2['gaps']}
        proposals=[]
        for i,task in enumerate(plan2['edit_tasks']): proposals.append(activity(stack,request(run_id,brief,'edit',cycle=2,task=task,**common2,**base),f'edit-{i}')['proposal_id'])
        bad_assemble=activity(stack,request(run_id,brief,'assemble',cycle=2,proposals=proposals,**common2,**base),'assemble-conflict',expected=422)
        assert bad_assemble=={'error':{'code':'EDIT_CONFLICT','retryable':False}}
        revised=activity(stack,request(run_id,brief,'draft',cycle=2,proposals=proposals,**common2,**base),'writer-fallback'); assert revised['draft_digest']
        revised_content=json.loads(db(stack,f"SELECT content::text FROM research_artifacts WHERE id='{revised['draft_id']}'"));assert revised_content['proposals']==proposals and revised_content['partial'] and revised_content['markdown'].count('https://example.org/')==12
        # A subsequent non-overlapping edit round assembles without a second Writer.
        base3={'draft_id':revised['draft_id'],'base_digest':revised['draft_digest'],'feedback':['Refine the result']}
        plan3=activity(stack,request(run_id,brief,'plan',cycle=3,findings=final2['findings'],**base3),'plan-3')
        final3=activity(stack,request(run_id,brief,'finalize',cycle=3,findings=final2['findings'],feedback=base3['feedback']),'finalize-3')
        common3={'findings':final3['findings'],'partial':True,'gaps':final3['gaps']}
        proposals3=[activity(stack,request(run_id,brief,'edit',cycle=3,task=task,**common3,**base3),f'edit3-{i}')['proposal_id'] for i,task in enumerate(plan3['edit_tasks'])]
        assembled=activity(stack,request(run_id,brief,'assemble',cycle=3,proposals=proposals3,**common3,**base3),'assemble-good')
        assembled_content=json.loads(db(stack,f"SELECT content::text FROM research_artifacts WHERE id='{assembled['draft_id']}'"))
        assert assembled_content['proposals']==proposals3 and assembled_content['model_body'].count('Revised scoped finding.')==2
        assert assembled_content['markdown'].count('https://example.org/')==12 and assembled_content['partial']
        final_base={'draft_id':assembled['draft_id'],'base_digest':assembled['draft_digest'],'feedback':base3['feedback'],'proposals':proposals3}
        review=activity(stack,request(run_id,brief,'review',cycle=3,**common3,**final_base),'review-final');assert review['approved'] and review['approved_digest']==assembled['draft_digest']
        published=activity(stack,request(run_id,brief,'publish',cycle=3,**common3,**final_base),'publish-final')
        report=json.loads(db(stack,f"SELECT content::text FROM research_artifacts WHERE id='{published['artifact_id']}'"))
        assert report['partial'] and report['proposals']==proposals3 and report['markdown'].count('https://example.org/')==12
        # The fence cancels a real in-flight investigator and leaves editor work alone.
        cancel_brief='CANCEL_FIXTURE'; cancel_run=checks.create(stack,cancel_brief)
        db(stack,f"UPDATE runs SET state=jsonb_set(state,'{{status}}','\"running\"') WHERE id='{cancel_run}'")
        activity(stack,request(cancel_run,cancel_brief,'plan'),'cancel-plan')
        activity(stack,request(cancel_run,cancel_brief,'research',task='first'),'cancel-first')
        held=[]
        def invoke_held():
            try: activity(stack,request(cancel_run,cancel_brief,'research',task='E2E_CANCEL'),'cancel-held')
            except BaseException as error: held.append(type(error).__name__)
        thread=threading.Thread(target=invoke_held);thread.start()
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            if db(stack,f"SELECT count(*) FROM agent_operations WHERE run_id='{cancel_run}' AND status='running'")=='1': break
            time.sleep(.1)
        else: raise RuntimeError('held investigator did not start')
        editor_id=str(uuid.uuid4())
        db(stack,f"INSERT INTO agent_operations(id,run_id,step_key,session_request_id,message_id,status,agent_namespace,agent_name,request_sha256,instruction_revision) VALUES('{editor_id}','{cancel_run}','unrelated-editor','session-{editor_id}','message-{editor_id}','prepared','agents','fixture-edit',decode(repeat('00',32),'hex'),1)")
        stopped=activity(stack,request(cancel_run,cancel_brief,'finalize'),'cancel-final')
        thread.join(timeout=25);assert not thread.is_alive() and held
        assert stopped['approved'] and len(stopped['findings'])==1 and any('E2E_CANCEL' in gap for gap in stopped['gaps'])
        assert db(stack,f"SELECT status FROM agent_operations WHERE id='{editor_id}'")=='prepared'
        assert db(stack,f"SELECT count(*) FROM agent_operations WHERE run_id='{cancel_run}' AND agent_name='fixture-research' AND status='cancelled'")=='1'
        # A failed scoped edit can fall back only with explicit, recorded guidance.
        fail_brief='FAIL_EDIT';fail_run=checks.create(stack,fail_brief)
        db(stack,f"UPDATE runs SET state=jsonb_set(state,'{{status}}','\"running\"') WHERE id='{fail_run}'")
        activity(stack,request(fail_run,fail_brief,'plan'),'failure-plan')
        activity(stack,request(fail_run,fail_brief,'research',task='first'),'failure-research')
        failure_final=activity(stack,request(fail_run,fail_brief,'finalize'),'failure-final')
        failure_common={'findings':failure_final['findings'],'partial':True,'gaps':failure_final['gaps']}
        failure_draft=activity(stack,request(fail_run,fail_brief,'draft',**failure_common),'failure-draft')
        failure_base={'draft_id':failure_draft['draft_id'],'base_digest':failure_draft['draft_digest'],'feedback':['Review guidance']}
        failure_plan=activity(stack,request(fail_run,fail_brief,'plan',cycle=2,findings=failure_final['findings'],**failure_base),'failure-plan2')
        failure_final2=activity(stack,request(fail_run,fail_brief,'finalize',cycle=2,findings=failure_final['findings'],feedback=failure_base['feedback']),'failure-final2')
        failure_common2={'findings':failure_final2['findings'],'partial':True,'gaps':failure_final2['gaps']}
        failed=activity(stack,request(fail_run,fail_brief,'edit',cycle=2,task='first edit',**failure_common2,**failure_base),'failure-edit1',expected=422)
        assert failed=={'error':{'code':'INVALID_AGENT_OUTPUT','retryable':False}}
        good=activity(stack,request(fail_run,fail_brief,'edit',cycle=2,task='second edit',**failure_common2,**failure_base),'failure-edit2')['proposal_id']
        activity(stack,request(fail_run,fail_brief,'draft',cycle=2,proposals=[good],**failure_common2,**failure_base),'failure-no-guidance',expected=422)
        fallback_base=failure_base | {'feedback':['Review guidance','Editor failed for first edit; address this scope.']}
        fallback=activity(stack,request(fail_run,fail_brief,'draft',cycle=2,proposals=[good],**failure_common2,**fallback_base),'failure-fallback')
        fallback_content=json.loads(db(stack,f"SELECT content::text FROM research_artifacts WHERE id='{fallback['draft_id']}'"))
        assert fallback_content['proposals']==[good] and any('first edit' in item for item in fallback_content['critic_guidance'])
        print('PASS: evidence refs, pre-fence harvest, partial finalization, forged-ref rejection, conflict and failed-editor fallback, non-overlapping edit assembly, exact review and publication, and scoped cancellation')
        success=True
    finally:stack.close(success)
