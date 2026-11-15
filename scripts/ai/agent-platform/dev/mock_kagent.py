#!/usr/bin/env python3
"""Local-only gRPC-Web fixture for the exact pinned Kagent proto projection.

No user input leaves localhost. JSON control endpoints are test-only and the
process is only bound to 127.0.0.1 by the runner.
"""
import argparse
import hashlib
import json
import struct
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def varint(n):
    out = bytearray()
    while n > 127:
        out.append((n & 127) | 128)
        n >>= 7
    out.append(n)
    return bytes(out)


def field(n, value):
    if isinstance(value, int):
        return varint(n << 3) + varint(value)
    if isinstance(value, str):
        value = value.encode()
    return varint((n << 3) | 2) + varint(len(value)) + value


def decode(data):
    def read(pos):
        value = shift = 0
        while True:
            c = data[pos]; pos += 1
            value |= (c & 127) << shift
            if c < 128: return value, pos
            shift += 7
    result = {}
    pos = 0
    while pos < len(data):
        key, pos = read(pos); wire = key & 7
        if wire == 2:
            size, pos = read(pos); value = data[pos:pos + size]; pos += size
        elif wire == 0: value, pos = read(pos)
        else: raise ValueError('unsupported protobuf field')
        result.setdefault(key >> 3, []).append(value)
    return result


def one(values, key, default=b''):
    return values.get(key, [default])[0]


def text(value):
    return value.decode('utf-8')


def recursive(obj, key):
    if isinstance(obj, dict):
        if key in obj: return obj[key]
        for value in obj.values():
            found = recursive(value, key)
            if found is not None: return found
    if isinstance(obj, list):
        for value in obj:
            found = recursive(value, key)
            if found is not None: return found
    return None


SCOPE_FEEDBACK = 'Preserve the all-electric baseline and roof-mounted PV; remove gas and ground-mounted assumptions.'


def candidate_key(prompt, candidate):
    value = {'brief':prompt.get('brief'), 'work_packets':candidate.get('work_packets', []), 'edit_tasks':candidate.get('edit_tasks', []), 'rewrite_required':candidate.get('rewrite_required', False)}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',',':')).encode()).hexdigest()


class DropReply(Exception):
    """Accepted local task, deliberately lost transport acknowledgement."""


class Fixture:
    def __init__(self):
        self.lock = threading.Lock()
        self.sessions = {}
        self.tasks = {}
        self.calls = []
        self.events = []
        self.candidates = {}
        self.dropped_audits = set()
        self.malformed_reviews = set()
        self.release = False

    def response(self, path, body):
        req = decode(body)
        with self.lock:
            self.calls.append(path)
            if path.endswith('/CreateSession'):
                request_id = text(one(req, 3))
                ref = one(req, 5)
                sid = str(uuid.uuid5(uuid.NAMESPACE_OID, request_id))
                self.sessions[sid] = ref
                # Session.agent.ref must exactly match the requested resource.
                session = field(1, sid) + field(14, sid) + field(15, field(1, ref))
                return field(1, session)
            if path.endswith('/SendMessage'):
                tenant = text(one(req, 1))
                message = decode(one(req, 2))
                sid = text(one(message, 2))
                msgid = text(one(message, 1))
                part = decode(one(message, 5))
                payload = text(one(part, 1))
                try: prompt = json.loads(payload)
                except ValueError: prompt = {'text': payload}
                agent = tenant.rsplit('/', 1)[-1]
                is_plan_reviewer = agent == 'fixture-plan-review'
                if 'plan' in agent: answer = {'tasks': ['Examine the evidence']}
                elif 'research' in agent: answer = {'finding': 'Fixture finding with a traceable source.'}
                elif 'draft' in agent: answer = {'markdown': '# Fixture report\n\nFixture finding with a traceable source.'}
                elif 'edit' in agent: answer = {'draft_id':recursive(prompt,'draft_id'),'draft_digest':recursive(prompt,'draft_digest'),'patches':[{'before':'Fixture finding with a traceable source.','after':'Fixture finding with a traceable source and explicit context.'}]}
                elif 'review' in agent:
                    answer = {'approved': True, 'draft_id': recursive(prompt, 'draft_id'), 'draft_digest': recursive(prompt, 'draft_digest'), 'feedback': []}
                else: raise ValueError('unknown test agent')
                # Preserve the legacy fixture branch above for direct old-protocol
                # repair/reference tests; new workflows use the scoped contract.
                if prompt.get('prompt_version', 0) >= 4 and 'plan' in agent and not is_plan_reviewer:
                    if prompt.get('phase') == 'clarify':
                        answer = {'questions': ['Which fixture scope should stay constant?', 'Which fixture baseline should be compared?'] if 'E2E_CLARIFY' in payload and not prompt.get('owner_clarifications') else []}
                        if 'E2E_CLARIFY_OBJECT_RETRY' in payload and not prompt.get('owner_clarifications'):
                            answer = {'questions': ['Which fixture scope should stay constant?'] if prompt.get('validation_feedback') else [{'question': 'Which fixture scope should stay constant?', 'choices': ['A', 'B'], 'multiple': False}]}
                    else:
                        tasks = answer.get('tasks', [])
                        packets = [{'id': f'work-{i+1}', 'task': task, 'scope': f'Exclusive fixture evidence boundary {i+1}', 'exclusions': ['Global synthesis belongs to the writer'], 'depends_on': [], 'effort': 'quick', 'stop_when': 'One fixture source resolves this bounded evidence question'} for i, task in enumerate(tasks)]
                        if 'E2E_DAG' in payload:
                            packets = [
                                {'id':'baseline','task':'Establish fixture baseline','scope':'Baseline evidence only','exclusions':['Upgrade evidence and global totals'],'depends_on':[],'effort':'quick','stop_when':'Fixture baseline source recorded'},
                                {'id':'upgrade','task':'Check fixture upgrade evidence','scope':'Incremental upgrade evidence only','exclusions':['Baseline cost and global totals'],'depends_on':[],'effort':'quick','stop_when':'Fixture upgrade source recorded'},
                                {'id':'dependent','task':'Check fixture compatibility','scope':'Compatibility using accepted baseline evidence','exclusions':['Re-estimating baseline or upgrade costs'],'depends_on':['baseline'],'effort':'quick','stop_when':'Accepted baseline and fixture compatibility source agree'},
                            ]
                        feedback_received = SCOPE_FEEDBACK in json.dumps(prompt.get('validation_feedback', {}))
                        if 'E2E_SCOPE_FAIL' in payload or ('E2E_SCOPE_RETRY' in payload and not feedback_received):
                            packets[0]['scope'] = 'UNAUTHORIZED_SCOPE: use a gas baseline and ground-mounted PV'
                        elif 'E2E_SCOPE_QUESTION' in payload and not prompt.get('owner_clarifications'):
                            packets[0]['scope'] = 'OWNER_CHOICE_MISSING: the owner has not selected the baseline'
                        if 'E2E_BOUNDS_RETRY' in payload and not prompt.get('validation_feedback'):
                            packets[0]['task'] = 'x' * 513
                        answer = dict(answer, work_packets=packets)
                        if prompt.get('prompt_version', 0) >= 6:
                            if 'E2E_CHECKPOINT_DAG' in payload:
                                packets = [
                                    {'id':'base','task':'Gather base evidence','scope':'Evidence for base','exclusions':['Dependent comparison'],'depends_on':[],'effort':'quick','stop_when':'Source captured'},
                                    {'id':'dependent','task':'Assess dependent evidence','scope':'Compare against base','exclusions':['Duplicating base'],'depends_on':['base'],'effort':'quick','stop_when':'Comparison captured'},
                                ]
                                answer['work_packets'] = packets
                            elif 'E2E_FALLBACK' in payload or 'E2E_SLICE_DEADLINE' in payload:
                                packets = [{'id':'base','task':'Gather base evidence','scope':'Evidence for base','exclusions':['Unfinished comparison'],'depends_on':[],'effort':'quick','stop_when':'Source captured'}]
                                answer['work_packets'] = packets
                            answer['answer_contract'] = {'requirements':[{'id':'core_question','question':'What does the fixture evidence show?','priority':'core'}], 'constraints':[], 'unknowns':[]}
                            answer.update({'questions': [], 'edit_tasks': [], 'rewrite_required': False})
                            if 'E2E_TYPED_EDIT' in payload and prompt.get('cycle', 1) > 1:
                                packets = []
                                answer.update({'work_packets':packets,'edit_tasks':['Clarify the fixture finding.'],'rewrite_required':False})
                            if 'E2E_TYPED_REVIEW' in payload and prompt.get('cycle', 1) > 1:
                                answer['rewrite_required'] = True
                            for packet in packets: packet['requirement_ids'] = ['core_question']
                            if 'E2E_PLAN_NORMALIZE' in payload:
                                del packets[0]['task']
                if prompt.get('prompt_version', 0) >= 6 and prompt.get('phase') == 'research':
                    answer = {'slice_state':'complete','finding':'Fixture finding with a traceable source.','stop_reason':'The narrow fixture question is answered.','next_action':''}
                    if any(marker in payload for marker in ('E2E_CHECKPOINT_DAG','E2E_FALLBACK','E2E_SLICE_DEADLINE')) and prompt.get('work_packet',{}).get('id') == 'base' and prompt.get('slice') == 0:
                        answer = {'slice_state':'continue','finding':'','stop_reason':'One sourced claim was saved.','next_action':'Check the remaining comparison.'}
                if prompt.get('prompt_version', 0) >= 6 and prompt.get('phase') == 'review':
                    answer.update({'review_action':'accept','review_issues':[]})
                    if 'E2E_TYPED_REVIEW' in payload and prompt.get('cycle', 1) == 1:
                        answer.update({'approved':False,'feedback':['Investigate the missing fixture comparison.'],'review_action':'investigate','review_issues':[{'id':'missing-comparison','kind':'missing_core_answer','severity':'blocking','target':'core_question','description':'The comparison lacks evidence.','repair':'Investigate the comparison.','acceptance':'The comparison has a source.'}]})
                    if 'E2E_TYPED_EDIT' in payload and prompt.get('cycle', 1) == 1:
                        answer.update({'approved':False,'feedback':['Clarify the fixture finding.'],'review_action':'edit','review_issues':[{'id':'clarify-finding','kind':'unsupported_claim','severity':'blocking','target':'core_question','description':'The statement needs context.','repair':'Clarify the fixture finding.','acceptance':'The statement includes context.'}]})
                    if prompt.get('adaptive_research'):
                        refs = [claim['evidence_id'] for entry in prompt.get('checkpoint_evidence', []) for claim in entry.get('checkpoint', {}).get('claims', []) if claim.get('evidence_id')]
                        contract = prompt.get('answer_contract') or {}
                        answer['coverage'] = [{'requirement_id':req['id'], 'status':'answered' if refs else 'unanswered', 'evidence_claim_ids':refs, 'explanation':'The fixture claim has a copied passage.' if refs else 'No checkpoint-backed fixture claim is available.'} for req in contract.get('requirements', [])]
                        if 'E2E_REVIEW_REPAIR' in payload and not prompt.get('review_validation_error') and prompt.get('run_id') not in self.malformed_reviews:
                            answer['coverage'] = []
                            self.malformed_reviews.add(prompt.get('run_id'))
                if prompt.get('prompt_version', 0) >= 4 and prompt.get('phase') == 'plan' and not is_plan_reviewer and ('E2E_PLANNER_FAIL' in payload or ('E2E_PLANNER_RETRY' in payload and not prompt.get('validation_feedback'))):
                    answer = None  # Confirmed completed task with zero artifacts.
                run_id = prompt.get('run_id')
                if is_plan_reviewer:
                    run_id = self.candidates.get(candidate_key(prompt, prompt))
                    scopes = [packet.get('scope','') for packet in prompt.get('work_packets', [])]
                    if any('OWNER_CHOICE_MISSING' in scope for scope in scopes):
                        answer = {'approved':False, 'feedback':[], 'questions':['Which fixture baseline should the plan preserve?']}
                    elif any('UNAUTHORIZED_SCOPE' in scope for scope in scopes):
                        answer = {'approved':False, 'feedback':[SCOPE_FEEDBACK]}
                    else: answer = {'approved':True, 'feedback':[]}
                elif prompt.get('phase') == 'plan' and isinstance(answer, dict):
                    self.candidates[candidate_key(prompt, answer)] = run_id
                work = prompt.get('work_packet') or {}
                if work.get('depends_on') and not prompt.get('findings'):
                    raise ValueError('dependent investigator did not receive accepted evidence')
                # Structured fixture metadata only: never store prompt/thought text.
                review_binding = {k:v for k,v in prompt.items() if k not in ('candidate_review_output','review_validation_error','review_correction_instruction')}
                self.events.append({'run_id':run_id, 'phase':'plan_audit' if is_plan_reviewer else prompt.get('phase'), 'revision':recursive(prompt.get('brief', {}),'revision'), 'agent':agent, 'packet_id':work.get('id'), 'depends_on':work.get('depends_on', []), 'prerequisite_findings':len(prompt.get('findings', [])), 'owner_clarifications':len(prompt.get('owner_clarifications', [])), 'search_limit':prompt.get('search_limit'), 'planner_retry':bool(prompt.get('validation_feedback')), 'has_artifact':answer is not None, 'scope_feedback_received':SCOPE_FEEDBACK in json.dumps(prompt.get('validation_feedback', {})), 'audit_approved':answer.get('approved') if is_plan_reviewer else None, 'audit_questions':len(answer.get('questions', [])) if is_plan_reviewer else 0, 'prompt_version':prompt.get('prompt_version'), 'review_action':prompt.get('review_action'), 'review_issues':prompt.get('review_issues',[]), 'review_issue_ids':[i.get('id') for i in prompt.get('review_issues',[])], 'review_repair':bool(prompt.get('review_validation_error')), 'review_binding_hash':hashlib.sha256(json.dumps(review_binding,sort_keys=True,separators=(',',':')).encode()).hexdigest() if prompt.get('phase')=='review' else None})
                if prompt.get('phase') == 'clarify' and 'E2E_CLARIFY_OBJECT_RETRY' in payload:
                    self.events[-1]['has_candidate_plan'] = 'candidate_plan' in prompt
                    self.events[-1]['retry_instruction'] = prompt.get('validation_feedback', {}).get('instruction', '')
                task_id = 'task-' + msgid
                self.tasks[task_id] = {'session': sid, 'answer': answer, 'extra_plan_brace': 'E2E_PLAN_NORMALIZE' in payload and prompt.get('phase') == 'plan', 'held': 'checkpoint' if prompt.get('phase') == 'research' and any(marker in payload for marker in ('E2E_CHECKPOINT_DAG','E2E_FALLBACK','E2E_SLICE_DEADLINE')) and prompt.get('work_packet',{}).get('id') == 'base' else ('cancel' if 'E2E_CANCEL' in payload and prompt.get('phase') != 'clarify' else ('review' if 'E2E_HOLD' in payload and 'review' in agent and not is_plan_reviewer else '')), 'agent': agent, 'cancelled': False, 'message_id': msgid}
                if is_plan_reviewer and ('E2E_AUDIT_AMBIGUOUS' in payload or 'E2E_AUDIT_HOLD' in payload):
                    self.tasks[task_id]['held'] = 'audit'
                if is_plan_reviewer and 'E2E_AUDIT_AMBIGUOUS' in payload and msgid not in self.dropped_audits:
                    self.dropped_audits.add(msgid)
                    raise DropReply()
                return field(1, self.task(task_id))
            if path.endswith('/GetTask'):
                return self.task(text(one(req, 2)))
            if path.endswith('/CancelTask'):
                task_id = text(one(req, 2)); self.tasks[task_id]['cancelled'] = True
                return self.task(task_id)
            if path.endswith('/ListTasks'):
                sid = text(one(req, 2))
                return b''.join(field(1, self.task(k)) for k, v in self.tasks.items() if v['session'] == sid)
            raise ValueError('unsupported fixture RPC')

    def task(self, task_id):
        t = self.tasks[task_id]
        state = 5 if t['cancelled'] else (2 if t['held'] in ('cancel', 'audit', 'checkpoint') or (t['held'] == 'review' and not self.release) else 3)
        status = field(1, state)
        artifact = field(4, field(1, 'fixture-result') + field(4, field(1, json.dumps(t['answer']) + ('}' if t['extra_plan_brace'] else '')))) if t['answer'] is not None else b''
        message = field(1, t['message_id']) + field(2, t['session'])
        return field(1, task_id) + field(2, t['session']) + field(3, status) + artifact + field(5, message)


fixture = Fixture()
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def send(self, code, body, content_type):
        self.send_response(code); self.send_header('Content-Type', content_type); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        if self.path == '/healthz': self.send(200, b'ok', 'text/plain'); return
        if self.path == '/control':
            with fixture.lock: data = json.dumps({'calls': fixture.calls, 'events':fixture.events, 'lost_audit_replies':len(fixture.dropped_audits), 'tasks': len(fixture.tasks), 'held_review': sum(t['held'] == 'review' for t in fixture.tasks.values()), 'held_checkpoint': sum(t['held'] == 'checkpoint' for t in fixture.tasks.values()), 'held_cancel': sum(t['held'] == 'cancel' for t in fixture.tasks.values()), 'cancelled': sum(t['cancelled'] for t in fixture.tasks.values())}).encode()
            self.send(200, data, 'application/json'); return
        self.send(404, b'', 'text/plain')
    def do_POST(self):
        if self.path == '/mcp':
            request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            passage = {'passage_id':'pass_'+'1'*64,'document_id':'doc_1','source_url':'https://example.org/fixture','content_sha256':'a'*64,'start':0,'end':12,'total_chars':12,'untrusted_source_text':'Fixture fact'}
            body = {'jsonrpc':'2.0','id':request.get('id'),'result':{'isError':False,'content':[{'type':'text','text':json.dumps(passage)}]}}
            self.send(200, json.dumps(body).encode(), 'application/json'); return
        if self.path == '/control/checkpoint-release':
            with fixture.lock:
                for task in fixture.tasks.values():
                    if task['held'] == 'checkpoint': task['held'] = ''
            self.send(204, b'', 'text/plain'); return
        if self.path == '/control/audit-release':
            with fixture.lock:
                for task in fixture.tasks.values():
                    if task['held'] == 'audit': task['held'] = ''
            self.send(204, b'', 'text/plain'); return
        if self.path in ('/control/release', '/control/reset-hold'):
            with fixture.lock:
                fixture.release = self.path == '/control/release'
                if not fixture.release:
                    for task in fixture.tasks.values():
                        if task['held'] == 'review': task['held'] = ''
            self.send(204, b'', 'text/plain'); return
        data = self.rfile.read(int(self.headers.get('Content-Length', '0')))
        try:
            if len(data) < 5 or data[0] != 0 or struct.unpack('>I', data[1:5])[0] != len(data)-5: raise ValueError('invalid frame')
            payload = fixture.response(self.path, data[5:]); trailer = b'grpc-status: 0\r\n'
            wire = b'\0' + struct.pack('>I', len(payload)) + payload + b'\x80' + struct.pack('>I', len(trailer)) + trailer
            self.send(200, wire, 'application/grpc-web+proto')
        except DropReply:
            self.close_connection = True
            return
        except (KeyError, ValueError, IndexError): self.send(400, b'', 'text/plain')

if __name__ == '__main__':
    parser = argparse.ArgumentParser(); parser.add_argument('--port', type=int, required=True)
    args = parser.parse_args(); ThreadingHTTPServer(('127.0.0.1', args.port), Handler).serve_forever()
