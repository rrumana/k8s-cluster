"""CPU PDF extraction. No outbound network or mounted credentials."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
import tempfile
import threading

MAX_BYTES=8*1024*1024
MAX_PAGES=300
MAX_TEXT=1024*1024
SLOTS=threading.BoundedSemaphore(1)


def extract_pdf(body):
    with tempfile.TemporaryDirectory(prefix='pdf-',dir='/tmp') as directory:
        source=os.path.join(directory,'source.pdf');target=os.path.join(directory,'text.txt')
        with open(source,'wb') as stream:stream.write(body)
        try:
            info=subprocess.run(['prlimit','--cpu=20','--as=402653184','--fsize=2097152','--','pdfinfo',source],capture_output=True,timeout=10)
            if info.returncode:
                code='PDF_ENCRYPTED' if b'incorrect password' in info.stderr.lower() else 'INVALID_PDF'
                return 422,{'error':{'code':code,'message':'PDF requires a password' if code=='PDF_ENCRYPTED' else 'PDF is malformed or unsupported'}}
            metadata=info.stdout.decode('utf-8','replace')
            pages=next((int(line.split(':',1)[1]) for line in metadata.splitlines() if line.startswith('Pages:')),0)
            if not 1<=pages<=MAX_PAGES:
                return 422,{'error':{'code':'PDF_PAGE_LIMIT','message':'PDF exceeds the 300-page extraction bound'}}
            result=subprocess.run(['prlimit','--cpu=20','--as=402653184','--fsize=2097152','--','pdftotext','-layout','-enc','UTF-8',source,target],capture_output=True,timeout=25)
            if result.returncode or os.path.getsize(target)>MAX_TEXT:
                return 422,{'error':{'code':'PDF_EXTRACTION_LIMIT','message':'PDF extraction failed or exceeded the text bound'}}
            with open(target,encoding='utf-8') as stream:raw=stream.read(MAX_TEXT+1)
        except subprocess.TimeoutExpired:
            return 422,{'error':{'code':'PDF_PROCESS_TIMEOUT','message':'PDF extraction exceeded its process-time bound'}}
        except (OSError,ValueError):
            return 422,{'error':{'code':'PDF_EXTRACTION_FAILED','message':'PDF extraction could not complete within its resource bounds'}}
    if len(raw.strip())<80:
        return 422,{'error':{'code':'PDF_IMAGE_ONLY','message':'PDF yielded little readable text; OCR is unavailable'}}
    parts=[];sections=[];position=0
    for number,page in enumerate(raw.split('\f'),1):
        if not page.strip():continue
        text=page.strip()
        if parts:position+=2
        sections.append({'section_id':str(number),'title':'Page '+str(number),'level':1,'start':position,'end':position+len(text)})
        parts.append(text);position+=len(text)
    return 200,{'text':'\n\n'.join(parts),'title':'','sections':sections,'metadata':{'pages':pages},
                'extraction':'pdf_text; page locators preserved, tables/formulas may be unreliable; OCR and figure interpretation unavailable'}


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def reply(self,status,value):
        data=json.dumps(value).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    def do_GET(self):self.reply(200 if self.path=='/healthz' else 404,{'ready':True})
    def do_POST(self):
        self.connection.settimeout(15)
        if self.path!='/extract' or self.headers.get('Content-Type')!='application/pdf' or self.headers.get('Transfer-Encoding'):
            return self.reply(400,{'error':{'code':'INVALID_REQUEST','message':'Use a bounded PDF body'}})
        try:length=int(self.headers.get('Content-Length','0'))
        except ValueError:length=0
        if not 0<length<=MAX_BYTES:return self.reply(413,{'error':{'code':'PDF_SIZE_LIMIT','message':'PDF exceeds 8 MiB'}})
        if not SLOTS.acquire(False):return self.reply(503,{'error':{'code':'PARSER_BUSY','message':'Parser is occupied; retry later'}})
        try:
            body=self.rfile.read(length)
            if len(body)!=length or not body.startswith(b'%PDF-'):return self.reply(400,{'error':{'code':'INVALID_PDF','message':'Expected a complete PDF body'}})
            status,value=extract_pdf(body);self.reply(status,value)
        finally:SLOTS.release()


if __name__=='__main__':ThreadingHTTPServer(('0.0.0.0',8080),Handler).serve_forever()
