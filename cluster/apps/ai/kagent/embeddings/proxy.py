"""Authenticated, bounded OpenAI embeddings only; unauthenticated backend is loopback."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import http.client
import json
import math
import os
import threading

MODEL='BAAI/bge-base-en-v1.5'
KEY=os.environ['AGENT_API_KEY']


def validate(d):
    if not isinstance(d,dict) or set(d)-{'input','model','dimensions','encoding_format'}:
        raise ValueError('Invalid embedding request')
    if d.get('model')!=MODEL or d.get('dimensions',768)!=768 or d.get('encoding_format','float')!='float':
        raise ValueError('Unsupported embedding model or format')
    texts=d.get('input')
    if isinstance(texts,str):texts=[texts]
    if not isinstance(texts,list) or not 1<=len(texts)<=4 or any(not isinstance(s,str) or not 1<=len(s)<=4096 for s in texts):
        raise ValueError('Use one to four short text inputs')
    return {'model':MODEL,'input':texts,'dimensions':768,'encoding_format':'float'}


class Server(ThreadingHTTPServer):
    daemon_threads=True
    slots=threading.BoundedSemaphore(6)
    def process_request(self,request,address):
        if not self.slots.acquire(False):
            self.shutdown_request(request);return
        try:super().process_request(request,address)
        except BaseException:
            self.slots.release();raise
    def process_request_thread(self,request,address):
        try:super().process_request_thread(request,address)
        finally:self.slots.release()
    def handle_error(self,*args):pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def reply(self,status,body):
        b=json.dumps(body,separators=(',',':')).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(b)))
        self.end_headers();self.wfile.write(b)
    def authorized(self):
        return hmac.compare_digest(self.headers.get('Authorization','').encode(),('Bearer '+KEY).encode())
    def do_GET(self):
        if self.path=='/healthz':
            c=http.client.HTTPConnection('127.0.0.1',8081,timeout=3)
            try:
                c.request('GET','/health');r=c.getresponse();r.read(4096)
                return self.reply(200 if r.status==200 else 503,{'ready':r.status==200})
            except OSError:return self.reply(503,{'ready':False})
            finally:c.close()
        if not self.authorized():return self.reply(401,{'error':'Unauthorized'})
        if self.path=='/v1/models':return self.reply(200,{'object':'list','data':[{'id':MODEL,'object':'model','owned_by':'local'}]})
        return self.reply(404,{'error':'Unsupported endpoint'})
    def do_POST(self):
        self.connection.settimeout(20)
        if not self.authorized():return self.reply(401,{'error':'Unauthorized'})
        if self.path!='/v1/embeddings':return self.reply(404,{'error':'Unsupported endpoint'})
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=32768 or self.headers.get('Transfer-Encoding'):return self.reply(413,{'error':'Request too large'})
            payload=validate(json.loads(self.rfile.read(n)))
        except (ValueError,TypeError,RecursionError):return self.reply(400,{'error':'Invalid embedding request'})
        c=http.client.HTTPConnection('127.0.0.1',8081,timeout=15)
        try:
            c.request('POST','/v1/embeddings',body=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
            r=c.getresponse();raw=r.read(1024*1024+1)
            if r.status!=200 or len(raw)>1024*1024:return self.reply(422,{'error':'Embedding failed or input exceeds model context'})
            d=json.loads(raw)
            vectors=d['data']
            if len(vectors)!=len(payload['input']) or any(len(v['embedding'])!=768 or any(not isinstance(x,(float,int)) or not math.isfinite(x) for x in v['embedding']) for v in vectors):
                raise ValueError('Invalid backend dimensions')
            return self.reply(200,d)
        except (ValueError,KeyError,TypeError,OSError,http.client.HTTPException):return self.reply(502,{'error':'Embedding service unavailable'})
        finally:c.close()

if __name__=='__main__':Server(('0.0.0.0',8080),Handler).serve_forever()
