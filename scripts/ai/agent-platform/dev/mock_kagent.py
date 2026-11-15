#!/usr/bin/env python3
"""Local-only gRPC-Web fixture for the exact pinned Kagent proto projection.

No user input leaves localhost. JSON control endpoints are test-only and the
process is only bound to 127.0.0.1 by the runner.
"""
import argparse
import json
import struct
import threading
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


class Fixture:
    def __init__(self):
        self.lock = threading.Lock()
        self.sessions = {}
        self.tasks = {}
        self.calls = []
        self.events = []
        self.release = False

    def response(self, path, body):
        req = decode(body)
        with self.lock:
            self.calls.append(path)
            if path.endswith('/CreateSession'):
                request_id = text(one(req, 3))
                ref = one(req, 5)
                sid = 'session-' + request_id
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
                if 'plan' in agent: answer = {'tasks': ['Examine the evidence']}
                elif 'research' in agent: answer = {'finding': 'Fixture finding with a traceable source.'}
                elif 'draft' in agent: answer = {'markdown': '# Fixture report\n\nFixture finding with a traceable source.'}
                elif 'review' in agent:
                    answer = {'approved': True, 'draft_id': recursive(prompt, 'draft_id'), 'draft_digest': recursive(prompt, 'draft_digest'), 'feedback': []}
                else: raise ValueError('unknown test agent')
                # Preserve the legacy fixture branch above for direct old-protocol
                # repair/reference tests; new workflows use the scoped contract.
                if prompt.get('prompt_version') == 4 and 'plan' in agent:
                    if prompt.get('phase') == 'clarify':
                        answer = {'questions': ['Which fixture scope should stay constant?', 'Which fixture baseline should be compared?'] if 'E2E_CLARIFY' in payload and not prompt.get('owner_clarifications') else []}
                    else:
                        tasks = answer.get('tasks', [])
                        packets = [{'id': f'work-{i+1}', 'task': task, 'scope': f'Exclusive fixture evidence boundary {i+1}', 'exclusions': ['Global synthesis belongs to the writer'], 'depends_on': [], 'effort': 'quick', 'stop_when': 'One fixture source resolves this bounded evidence question'} for i, task in enumerate(tasks)]
                        if 'E2E_DAG' in payload:
                            packets = [
                                {'id':'baseline','task':'Establish fixture baseline','scope':'Baseline evidence only','exclusions':['Upgrade evidence and global totals'],'depends_on':[],'effort':'quick','stop_when':'Fixture baseline source recorded'},
                                {'id':'upgrade','task':'Check fixture upgrade evidence','scope':'Incremental upgrade evidence only','exclusions':['Baseline cost and global totals'],'depends_on':[],'effort':'quick','stop_when':'Fixture upgrade source recorded'},
                                {'id':'dependent','task':'Check fixture compatibility','scope':'Compatibility using accepted baseline evidence','exclusions':['Re-estimating baseline or upgrade costs'],'depends_on':['baseline'],'effort':'quick','stop_when':'Accepted baseline and fixture compatibility source agree'},
                            ]
                        answer = dict(answer, work_packets=packets)
                if prompt.get('prompt_version') == 4 and prompt.get('phase') == 'plan' and ('E2E_PLANNER_FAIL' in payload or ('E2E_PLANNER_RETRY' in payload and not prompt.get('validation_feedback'))):
                    answer = None  # Confirmed completed task with zero artifacts.
                work = prompt.get('work_packet') or {}
                if work.get('depends_on') and not prompt.get('findings'):
                    raise ValueError('dependent investigator did not receive accepted evidence')
                # Structured fixture metadata only: never store prompt/thought text.
                self.events.append({'run_id':prompt.get('run_id'), 'phase':prompt.get('phase'), 'revision':recursive(prompt.get('brief', {}),'revision'), 'agent':agent, 'packet_id':work.get('id'), 'depends_on':work.get('depends_on', []), 'prerequisite_findings':len(prompt.get('findings', [])), 'owner_clarifications':len(prompt.get('owner_clarifications', [])), 'search_limit':prompt.get('search_limit'), 'planner_retry':bool(prompt.get('validation_feedback')), 'has_artifact':answer is not None})
                task_id = 'task-' + msgid
                self.tasks[task_id] = {'session': sid, 'answer': answer, 'held': 'cancel' if 'E2E_CANCEL' in payload and prompt.get('phase') != 'clarify' else ('review' if 'E2E_HOLD' in payload and 'review' in agent else ''), 'agent': agent, 'cancelled': False, 'message_id': msgid}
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
        state = 5 if t['cancelled'] else (2 if t['held'] == 'cancel' or (t['held'] == 'review' and not self.release) else 3)
        status = field(1, state)
        artifact = field(4, field(1, 'fixture-result') + field(4, field(1, json.dumps(t['answer'])))) if t['answer'] is not None else b''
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
            with fixture.lock: data = json.dumps({'calls': fixture.calls, 'events':fixture.events, 'tasks': len(fixture.tasks), 'held_review': sum(t['held'] == 'review' for t in fixture.tasks.values()), 'held_cancel': sum(t['held'] == 'cancel' for t in fixture.tasks.values()), 'cancelled': sum(t['cancelled'] for t in fixture.tasks.values())}).encode()
            self.send(200, data, 'application/json'); return
        self.send(404, b'', 'text/plain')
    def do_POST(self):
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
        except (KeyError, ValueError, IndexError): self.send(400, b'', 'text/plain')

if __name__ == '__main__':
    parser = argparse.ArgumentParser(); parser.add_argument('--port', type=int, required=True)
    args = parser.parse_args(); ThreadingHTTPServer(('127.0.0.1', args.port), Handler).serve_forever()
