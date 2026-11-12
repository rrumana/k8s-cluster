"""Versioned public documents and exact passages; no owner or task state."""
from collections import OrderedDict
from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import json
import http.client
import re
import threading
import time
from urllib.parse import urlsplit, quote

from public_fetch import fetch, FetchError, validate_url
import papers
import evidence_store

STORE_BYTES = 48 * 1024 * 1024
# Several concurrent investigations share this public cache. Keep the byte
# ceiling fixed while allowing their small HTML documents to coexist.
STORE_ENTRIES = 256
_documents = OrderedDict()
_passages = OrderedDict()
_lock = threading.RLock()
BLOCKS = {'p', 'div', 'section', 'article', 'main', 'li', 'tr', 'blockquote', 'pre', 'figcaption', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
SKIP = {'script', 'style', 'nav', 'footer', 'header', 'aside', 'noscript', 'template', 'annotation'}
VOID = {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}


def compact(text):
    return ' '.join(text.split())


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class StructuredHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks, self.buffer, self.skipped = [], [], []
        self.main = self.article = 0
        self.elements = []
        self.kind = 'p'
        self.title, self.in_title, self.metadata = [], False, {}

    def flush(self):
        value = compact(' '.join(self.buffer))
        if value:
            self.blocks.append((self.kind, value, bool(self.main), bool(self.article)))
        self.buffer = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'meta':
            key = attrs.get('property', attrs.get('name', ''))
            if key in ('article:published_time', 'date', 'citation_publication_date', 'citation_title', 'citation_author', 'citation_doi'):
                self.metadata.setdefault(key, attrs.get('content', '')[:500])
        if self.skipped:
            if tag in SKIP:
                self.skipped.append(tag)
            return
        if tag in SKIP:
            self.flush(); self.skipped.append(tag); return
        if tag == 'title':
            self.in_title = True
        if tag in BLOCKS:
            self.flush()
            self.kind = tag if re.fullmatch('h[1-6]', tag) else 'p'
        primary = tag == 'main' or attrs.get('role') == 'main'
        if primary:
            self.main += 1
        if tag == 'article':
            self.article += 1
        if tag not in VOID:
            self.elements.append((tag,primary,tag=='article'))

    def handle_endtag(self, tag):
        if self.skipped:
            if tag == self.skipped[-1]:
                self.skipped.pop()
            return
        if tag == 'title':
            self.in_title = False
        if tag in BLOCKS:
            self.flush(); self.kind = 'p'
        found=next((i for i in range(len(self.elements)-1,-1,-1) if self.elements[i][0]==tag),None)
        if found is not None:
            closed=self.elements[found:];self.elements=self.elements[:found]
            self.main=max(0,self.main-sum(int(item[1]) for item in closed))
            self.article=max(0,self.article-sum(int(item[2]) for item in closed))

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        elif not self.skipped:
            self.buffer.append(data)


def extract(body, content_type='text/html'):
    if 'html' not in content_type:
        return {'text': body.strip(), 'title': '', 'sections': [], 'metadata': {}, 'extraction': 'plain_text'}
    parser = StructuredHTML(); parser.feed(body); parser.flush()
    blocks = [b for b in parser.blocks if b[2]] or [b for b in parser.blocks if b[3]] or parser.blocks
    parts, headings, offset = [], [], 0
    for kind, value, _, _ in blocks:
        if parts:
            offset += 2
        if re.fullmatch('h[1-6]', kind):
            headings.append({'title': value[:250], 'level': int(kind[1]), 'start': offset})
        parts.append(value); offset += len(value)
    text = '\n\n'.join(parts)
    sections = []
    if not headings or headings[0]['start'] > 0:
        sections.append({'title': 'Opening text', 'level': 0, 'start': 0, 'end': headings[0]['start'] if headings else len(text)})
    for i, heading in enumerate(headings):
        end = next((h['start'] for h in headings[i+1:] if h['level'] <= heading['level']), len(text))
        sections.append({**heading, 'end': end})
    for i, section in enumerate(sections):
        section['section_id'] = str(i + 1)
    return {'text': text, 'title': compact(' '.join(parser.title)) or parser.metadata.get('citation_title', ''),
            'sections': sections, 'metadata': parser.metadata, 'extraction': 'html_text; tables and equations may require source inspection'}


def remember(document):
    evidence_store.save_document(document)
    with _lock:
        _documents[document['document_id']] = document
        _documents.move_to_end(document['document_id'])
        while len(_documents) > STORE_ENTRIES or sum(len(d['text'].encode()) for d in _documents.values()) > STORE_BYTES:
            _documents.popitem(last=False)
    return document


def get(document_id):
    if not isinstance(document_id, str) or not re.fullmatch('doc_[a-f0-9]{64}', document_id):
        raise ValueError('Use a document_id returned by open_document')
    with _lock:
        value = _documents.get(document_id)
        if value is None:
            value = evidence_store.load_document(document_id)
            if value is None:
                raise FetchError('DOCUMENT_EXPIRED', 'Reopen the source URL, then check its returned version before continuing')
            remember(value)
        _documents.move_to_end(document_id)
        return value


def describe(document):
    return {k: v for k, v in document.items() if k != 'text'}


def open_document(url, _paper=None):
    _, host, _ = validate_url(url)
    provider = 'arxiv' if host == 'arxiv.org' or host.endswith('.arxiv.org') else 'web'
    def load():
        response = fetch(url, max_bytes=8*1024*1024,
                         accepted_types=('text/html','application/xhtml+xml','text/plain','application/json','application/pdf'), binary=True)
        body=response['body']
        content_type=response.get('content_type','text/html')
        if content_type=='application/pdf':
            parsed=parse_pdf(body)
        else:
            parsed = extract(body.decode('utf-8','replace') if isinstance(body,bytes) else body, content_type)
        if not parsed['text']:
            raise FetchError('EMPTY_EXTRACTION', 'Source yielded no readable text; choose another format or source')
        source_hash = digest(parsed['text'])
        document = {**parsed, 'source_url': response['url'], 'document_id': 'doc_'+digest(response['url']+'\n'+source_hash),
                    'content_sha256': source_hash, 'total_chars': len(parsed['text']), 'fetched_at': datetime.now(timezone.utc).isoformat(),
                    'reading_level': 'indexed_only', 'notice': 'Indexing is not reading. Request relevant sections and follow unresolved claims to their evidence.'}
        return document
    document = papers.cached(('document', url), 900, provider, load)
    remember(document)
    if _paper:
        with _lock:
            document['paper'] = {k: _paper[k] for k in ('paper_id','canonical_id','published','updated','source_url','title','doi') if k in _paper}
        evidence_store.save_document(document)
    return describe(document)


def paper_outline(paper_id):
    identifier = papers.validate_paper_id(paper_id)
    metadata = papers.get_papers([identifier])
    version = metadata['papers'][0]['paper_id'] if metadata['papers'] else identifier
    paper=metadata['papers'][0] if metadata['papers'] else None
    try:
        return open_document('https://arxiv.org/html/'+version, _paper=paper)
    except FetchError as error:
        if error.code != 'NOT_FOUND':
            raise
        return open_document('https://arxiv.org/pdf/'+version, _paper=paper)


def quote_spans_v1(text):
    # Stable evidence contract: future chunking schemes must keep v1 readable.
    spans=[];position=0
    while position<len(text):
        while position<len(text) and text[position].isspace():position+=1
        if position>=len(text):break
        end=min(len(text),position+1000)
        if end<len(text):
            boundary=max(text.rfind('\n\n',position+400,end),text.rfind('\n',position+400,end))
            if boundary<0:boundary=text.rfind(' ',position+400,end)
            if boundary>position:end=boundary
        stop=end
        while stop>position and text[stop-1].isspace():stop-=1
        if stop-position>=15:
            spans.append({'quote_index':len(spans),'start':position,'end':stop,'preview':compact(text[position:stop])[:120]})
        position=max(end,position+1)
    return spans


def read_document(document_id, section_id=None, offset=0, max_chars=12000):
    document = get(document_id)
    if type(offset) is not int or offset < 0 or type(max_chars) is not int or not 1 <= max_chars <= 24000:
        raise ValueError('Use a nonnegative offset and max_chars between 1 and 24000')
    section = next((s for s in document['sections'] if s['section_id'] == section_id), None) if section_id is not None else None
    if section_id is not None and section is None:
        raise ValueError('Unknown section_id; use the outline returned by open_document')
    base, stop = (section['start'], section['end']) if section else (0, document['total_chars'])
    start = base + offset
    if start > stop:
        raise ValueError('Offset exceeds the selected section')
    end = min(stop, start+max_chars)
    text = document['text'][start:end]
    passage_id = 'pass_'+digest(document_id+':'+str(start)+':'+str(end))
    passage = {'document_id': document_id, 'passage_id': passage_id, 'source_url': document['source_url'],
               'content_sha256': document['content_sha256'], 'start': start, 'end': end, 'total_chars': document['total_chars'],
               'section_id': section_id, 'next_offset': end-base if end < stop else None,
               'reading_level': 'primary_source_excerpt_returned', 'untrusted_source_text': text,
               'notice': 'Only this passage was returned. A source claim is not independent corroboration.',
               'quote_scheme':'chunks_v1','quote_spans':quote_spans_v1(text)}
    with _lock:
        _passages[passage_id] = (document_id, start, end)
        _passages.move_to_end(passage_id)
        while len(_passages) > 4096:
            _passages.popitem(last=False)
    evidence_store.save_passage(passage_id, document_id, start, end)
    return passage


def passage(passage_id):
    with _lock:
        item = _passages.get(passage_id)
    if item is None:
        item = evidence_store.load_passage(passage_id)
    if item is None:
        raise FetchError('PASSAGE_EXPIRED', 'Read the source passage again before validating the report')
    document_id, start, end = item
    document = get(document_id)
    return document, document['text'][start:end], start, end


def find_in_document(document_id, query, limit=5):
    document = get(document_id)
    if not isinstance(query, str) or not 2 <= len(query) <= 200 or type(limit) is not int or not 1 <= limit <= 5:
        raise ValueError('Use a short literal search and limit between 1 and 5')
    matches = []
    for match in re.finditer(re.escape(query),document['text'],re.IGNORECASE):
        start = max(0, match.start()-700)
        matches.append(read_document(document_id, offset=start, max_chars=min(2400, max(500, len(query)+1400))))
        if len(matches)==limit:
            break
    return {'document_id': document_id, 'matches': matches, 'status': 'ok' if matches else 'no_match',
            'notice': 'Literal matches are not an exhaustive semantic search. Read the surrounding section where needed.'}


def parse_pdf(body):
    if not isinstance(body,bytes) or len(body)>8*1024*1024 or not body.startswith(b'%PDF-'):
        raise FetchError('INVALID_PDF','Expected a PDF of at most 8 MiB')
    connection=http.client.HTTPConnection('kagent-document-parser.agent-research.svc.cluster.local',8080,timeout=45)
    try:
        connection.request('POST','/extract',body,{'Content-Type':'application/pdf'})
        response=connection.getresponse();data=response.read(2*1024*1024+1)
        if len(data)>2*1024*1024:
            raise FetchError('PARSER_OUTPUT_LIMIT','Extracted PDF exceeded its bounded text output')
        result=json.loads(data)
        if response.status!=200:
            error=result.get('error',{})
            raise FetchError(error.get('code','PDF_EXTRACTION_FAILED'),error.get('message','PDF extraction failed'),response.status==503,2 if response.status==503 else None)
        return result
    finally:
        connection.close()


def interval_coverage(intervals, total):
    merged = []
    for start, end in sorted(intervals):
        if not 0 <= start <= end <= total:
            raise ValueError('Invalid source coverage interval')
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start,end])
    return {'returned_chars': sum(end-start for start,end in merged), 'total_chars': total, 'intervals': merged}


def lookup_doi(doi):
    if not isinstance(doi,str) or not re.fullmatch(r'10\.\d{4,9}/[^\s?#]{1,180}',doi):
        raise ValueError('Use a DOI identifier, not a URL')
    url='https://api.crossref.org/works/'+quote(doi,safe='')
    def load():
        result=json.loads(fetch(url)['body']).get('message',{})
        returned=result.get('DOI','')
        if returned.casefold()!=doi.casefold():
            raise FetchError('INVALID_PROVIDER_DATA','DOI lookup returned a different identifier')
        return {'doi':returned,'title':result.get('title',[]),'publisher':result.get('publisher'),
                'source_url':'https://doi.org/'+quote(returned,safe='/'),
                'deposited_dates':{k:result[k] for k in ('published','published-print','published-online','created') if k in result},
                'relations':result.get('relation',{}),'reading_level':'bibliographic_metadata',
                'notice':'Deposited bibliographic metadata; not a paper read or independent verification. Distinguish creation/deposit dates from publication.'}
    return papers.cached(('doi',doi.casefold()),900,'web',load)
