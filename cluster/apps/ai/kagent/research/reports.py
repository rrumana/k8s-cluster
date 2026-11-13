"""Deterministic report checks. Passage matching does not prove entailment."""
import re
import json
import documents
from datetime import datetime
import papers


def obj(properties, required):
    return {'type':'object','properties':properties,'required':required,'additionalProperties':False}


STRING={'type':'string'}
REPORT_SCHEMA=obj({
    'title':{**STRING,'maxLength':250}, 'scope':{**STRING,'maxLength':3000}, 'status':{'type':'string','enum':['complete','partial']},
    'gaps':{'type':'array','maxItems':30,'items':{**STRING,'maxLength':1000}},
    'claims':{'type':'array','minItems':0,'maxItems':60,'items':obj({
        'id':{**STRING,'maxLength':50},'statement':{**STRING,'maxLength':3000},'kind':{'type':'string','enum':['author_claim','observation','inference']},
        'caveat':{**STRING,'maxLength':1500},'evidence':{'type':'array','minItems':1,'maxItems':6,'items':obj({'passage_id':{**STRING,'pattern':'^pass_[a-f0-9]{64}$'},'quote':{**STRING,'minLength':15,'maxLength':1000},'quote_index':{'type':'integer','minimum':0},'quote_scheme':{'type':'string','enum':['chunks_v1']}},['passage_id'])}
    },['id','statement','kind','evidence'])},
    'sections':{'type':'array','items':obj({'heading':{**STRING,'maxLength':200},'claim_ids':{'type':'array','minItems':1,'items':STRING},'interpretation':{**STRING,'maxLength':4000}},['heading','claim_ids'])},
    'review':{'type':'array','items':obj({'claim_id':STRING,'verdict':{'type':'string','enum':['supported','qualified']},'reason':{**STRING,'maxLength':1500}},['claim_id','verdict','reason'])},
    'expected_items':{'type':'integer','minimum':1,'maximum':100},
    'publication_window':obj({'after':STRING,'before':STRING},['after','before']),
    'selected_documents':{'type':'array','items':STRING},
    'reading_documents':{'type':'array','maxItems':100,'items':{**STRING,'pattern':'^doc_[a-f0-9]{64}$'}}
},['title','scope','status','claims','sections','review'])


def short(value, name, maximum=6000):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError('Use 1–'+str(maximum)+' characters for '+name)
    return value.strip()


def validate_report(report):
    if not isinstance(report, dict) or set(report)-{'title','scope','status','gaps','claims','sections','review','expected_items','selected_documents','publication_window','reading_documents'}:
        raise ValueError('Use the documented structured report fields')
    title = short(report.get('title'), 'title', 250)
    scope = short(report.get('scope'), 'scope', 3000)
    status = report.get('status')
    gaps = report.get('gaps', [])
    if status not in ('complete','partial') or not isinstance(gaps,list) or len(gaps)>30:
        raise ValueError('Use complete or partial status and a list of evidence gaps')
    gaps = [short(g,'gap',1000) for g in gaps]
    if status == 'partial' and not gaps:
        raise ValueError('A partial report must state the unresolved gaps')
    claims, reviews, sections = report.get('claims'), report.get('review'), report.get('sections')
    minimum = 0 if status == 'partial' else 1
    if not isinstance(claims,list) or not minimum <= len(claims) <= 60 or not isinstance(reviews,list) or not isinstance(sections,list) or not minimum <= len(sections) <= 30:
        raise ValueError('Supply supported claims, their reviews and sections; an evidence-free partial report must list its gaps')
    if not claims and sections:
        raise ValueError('An evidence-free partial report uses empty claims, review and sections arrays')
    by_id, sources, intervals, cited_passages, resolved_evidence = {}, {}, {}, set(), []
    for claim in claims:
        if not isinstance(claim,dict) or set(claim)-{'id','statement','kind','evidence','caveat'}:
            raise ValueError('Invalid claim fields')
        cid=short(claim.get('id'),'claim ID',50)
        if not re.fullmatch('[a-zA-Z0-9_-]+',cid) or cid in by_id:
            raise ValueError('Claim IDs must be unique simple identifiers')
        statement=short(claim.get('statement'),'claim statement',3000)
        kind=claim.get('kind')
        if kind not in ('author_claim','observation','inference'):
            raise ValueError('Classify claims as author_claim, observation or inference')
        evidence=claim.get('evidence')
        if not isinstance(evidence,list) or not 1 <= len(evidence) <= 6:
            raise ValueError('Every claim needs 1–6 supporting passage references')
        refs=[]
        for item in evidence:
            if not isinstance(item,dict) or set(item)-{'passage_id','quote','quote_index','quote_scheme'} or 'passage_id' not in item or ('quote' in item)==('quote_index' in item):
                raise ValueError('Evidence needs passage_id and exactly one of quote or quote_index')
            document,text,start,end=documents.passage(item['passage_id'])
            if 'quote_index' in item:
                index=item['quote_index'];spans=documents.quote_spans_v1(text)
                if item.get('quote_scheme','chunks_v1')!='chunks_v1' or type(index)is not int or not 0<=index<len(spans):
                    raise ValueError('Use a quote_index returned for this passage (chunks_v1)')
                span=spans[index];quote=text[span['start']:span['end']]
            else:
                quote=short(item['quote'],'supporting quote for claim '+cid,1000)
            if len(documents.compact(quote))<15 or documents.compact(quote) not in documents.compact(text):
                raise ValueError('Claim '+cid+', passage '+str(item['passage_id'])+': quote does not match; copy an exact span or use a returned quote_index')
            resolved_evidence.append({'claim_id':cid,'passage_id':item['passage_id'],'quote':quote,'source_url':document['source_url'],'content_sha256':document['content_sha256']})
            did=document['document_id'];sources[did]=document
            intervals.setdefault(did,[]).append((start,end));cited_passages.add(item['passage_id'])
            refs.append(did)
        caveat=claim.get('caveat','')
        if not isinstance(caveat,str) or len(caveat)>1500:
            raise ValueError('Invalid caveat')
        by_id[cid]={'statement':statement,'kind':kind,'sources':list(dict.fromkeys(refs)),'caveat':caveat}
    review_map={}
    for review in reviews:
        if not isinstance(review,dict) or set(review)!={'claim_id','verdict','reason'} or review.get('claim_id') not in by_id or review['claim_id'] in review_map:
            raise ValueError('Review must reference each claim exactly once')
        if review.get('verdict') not in ('supported','qualified'):
            raise ValueError('Resolve, qualify or remove contradicted claims before rendering')
        reason=short(review.get('reason'),'review reasoning for '+review['claim_id'],1500)
        if review['verdict']=='qualified':
            if not by_id[review['claim_id']]['caveat']:
                raise ValueError('A qualified claim must state its limitation in caveat before review')
        review_map[review['claim_id']]=review
    if set(review_map)!=set(by_id):
        raise ValueError('Review every claim against the supporting passages before rendering')
    reading_documents=report.get('reading_documents',[])
    if not isinstance(reading_documents,list) or len(reading_documents)>100:
        raise ValueError('Use reading_documents for the relevant reading-inventory document IDs')
    for did in reading_documents:documents.get(did)
    selected=report.get('selected_documents',[])
    expected=report.get('expected_items')
    if not isinstance(selected,list) or any(s not in sources for s in selected) or len(set(selected))!=len(selected):
        raise ValueError('Selected documents must be unique and supported by cited passages')
    known_aliases=set()
    for s in selected:
        doc=sources[s]
        aliases={'url:'+doc['source_url']}
        paper=doc.get('paper',{})
        if paper.get('canonical_id'):
            aliases.add('arxiv:'+paper['canonical_id'])
        doi=paper.get('doi') or doc.get('metadata',{}).get('citation_doi','')
        doi=re.sub(r'^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)','',doi.strip(),flags=re.IGNORECASE)
        if re.fullmatch(r'10\.\d{4,9}/[^\s?#]{1,180}',doi):
            aliases.add('doi:'+doi.casefold())
        if known_aliases & aliases:
            raise ValueError('Multiple versions or known DOI aliases of one work cannot count as separate selections')
        known_aliases.update(aliases)
    window=report.get('publication_window')
    if window is not None:
        if not isinstance(window,dict) or set(window)!={'after','before'}:
            raise ValueError('Use after/before for a paper publication window')
        first,last=papers.dates(window['after'],window['before'])
        for s in selected:
            published=sources[s].get('paper',{}).get('published')
            if not published:
                raise ValueError('Selected paper lacks verified original publication metadata; use paper_outline')
            date=datetime.fromisoformat(published.replace('Z','+00:00')).astimezone(papers.now().tzinfo).date()
            if not first<=date<=last:
                raise ValueError('Selected paper original publication is outside the stated window')
    if expected is not None and (type(expected)is not int or expected<1 or expected>100):
        raise ValueError('Invalid requested item count')
    if expected is not None and len(selected)!=expected and (status!='partial' or not gaps):
        raise ValueError('Requested count differs from supported selection; explain the shortfall in a partial report')
    # Metadata, links, and coverage are rendered from known records, never from
    # model-written bibliography or arithmetic.
    order=list(sources);labels={did:str(i+1) for i,did in enumerate(order)}
    lines=['# '+title,'',scope,'','**Status:** '+status]
    if window is not None:
        lines+=['','**Original publication window:** '+window['after']+' through '+window['before']+'.']
    if expected is not None:
        lines+=['','**Supported selection:** '+str(len(selected))+' of '+str(expected)+' requested items.']
    used_claims=set()
    for section in sections:
        if not isinstance(section,dict) or set(section)-{'heading','claim_ids','interpretation'}:
            raise ValueError('Invalid report section')
        heading=short(section.get('heading'),'section heading',200)
        ids=section.get('claim_ids')
        if not isinstance(ids,list) or not ids:
            raise ValueError('Each section needs at least one claim ID; put unresolved gaps in report.gaps')
        if any(cid not in by_id for cid in ids):
            raise ValueError('Section references an unknown claim ID; use IDs from report.claims')
        lines+=['','## '+heading,'']
        interpretation=section.get('interpretation','')
        if not isinstance(interpretation,str) or len(interpretation)>4000:
            raise ValueError('Invalid interpretation')
        if interpretation:
            references=' '.join('['+cid+'](#claim-'+cid+')' for cid in dict.fromkeys(ids))
            lines += [interpretation+' '+references,'']
        for cid in ids:
            c=by_id[cid];used_claims.add(cid)
            prefix={'author_claim':'Source claim: ','observation':'Evidence: ','inference':'Assessment: '}[c['kind']]
            citations=' '.join('['+labels[did]+']('+sources[did]['source_url']+')' for did in c['sources'])
            if not interpretation:
                lines += [c['statement']+' '+citations+' ['+cid+'](#claim-'+cid+')','']
                if c['caveat']:
                    lines += ['Limitation: '+c['caveat'],'']
    if used_claims!=set(by_id):
        raise ValueError('Every validated claim must appear in the report')
    if gaps:
        lines+=['','## Remaining evidence gaps','']+['- '+gap for gap in gaps]
    if by_id:
        lines+=['','<details>','<summary>Evidence and qualifications</summary>','']
        for cid,c in by_id.items():
            citations=' '.join('['+labels[did]+']('+sources[did]['source_url']+')' for did in c['sources'])
            kind={'author_claim':'Source claim','observation':'Observation','inference':'Assessment'}[c['kind']]
            lines+=['### Evidence '+cid,'', '**'+kind+':** '+c['statement']+' '+citations,'']
            if c['caveat']:
                lines += ['Limitation: '+c['caveat'],'']
        lines+=['</details>','']
    if sources:
        lines+=['','<details>','<summary>Sources and reading coverage</summary>','']
    coverage=[]
    for did in order:
        doc=sources[did];c=documents.interval_coverage(intervals[did],doc['total_chars'])
        coverage.append({'document_id':did,**c})
        lines+=['- ['+labels[did]+'] ['+(doc['title'] or doc['source_url']).replace('[','(').replace(']',')')+']('+doc['source_url']+'): '+str(c['returned_chars'])+'/'+str(c['total_chars'])+' characters in cited passages; source SHA-256 `'+doc['content_sha256']+'`.']
    if sources:
        lines+=['','Coverage records cited passages returned by the tools. Validation checks references, quotations and counts; claim support remains a model review.','','</details>']
    markdown='\n'.join(lines)+'\n'
    return {'valid':True,'markdown':markdown,'report_sha256':documents.digest(markdown),'review_packet_id':review_fingerprint(report,sources,resolved_evidence),'used_passage_ids':sorted(cited_passages),
            'evidence_records':resolved_evidence,'claim_count':len(by_id),'source_count':len(sources),'selected_count':len(selected),'coverage':coverage,
            'validation':'structural checks passed; semantic review is model-supplied, not an independent verifier'}


def review_fingerprint(report,cited_documents,resolved_evidence):
    def normalized(value):
        if isinstance(value,dict):
            return {k:normalized(v) for k,v in value.items() if v not in (None,'',[],{})}
        if isinstance(value,list):
            return [normalized(v) for v in value]
        return value
    canonical={k:v for k,v in report.items() if k!='review'}
    # Bind the actual validated quotations, rather than equivalent caller
    # spellings (outer whitespace, quote_index, or its default quote scheme).
    canonical['claims']=[{**claim,'evidence':[
        {'passage_id':ref['passage_id'],'quote':ref['quote']}
        for ref in resolved_evidence if ref['claim_id']==claim['id'].strip()]}
        for claim in report['claims']]
    # The native reading inventory always includes cited documents. Explicitly
    # selecting the same documents does not change what the critic reviewed.
    canonical['reading_documents']=sorted(set(report.get('reading_documents',[]))|set(cited_documents))
    return documents.digest(json.dumps(normalized(canonical),sort_keys=True,separators=(',',':'),ensure_ascii=False))


def prepare_research_review(report):
    if not isinstance(report,dict) or not isinstance(report.get('claims'),list):
        raise ValueError('Supply a structured draft with claims and source passages')
    draft={**report,'review':[{'claim_id':c.get('id'),'verdict':'supported','reason':'Structural preflight only; semantic review is pending.'} for c in report['claims'] if isinstance(c,dict)]}
    checked=validate_report(draft)
    packet=[]
    passages={}
    contexts={}
    for claim in report['claims']:
        evidence=[]
        records=[r for r in checked['evidence_records'] if r['claim_id']==claim['id']]
        for ref in records:
            pid=ref['passage_id']
            if pid not in passages:
                document,text,start,end=documents.passage(pid)
                passages[pid]={'source_url':document['source_url'], 'locator':{'start':start,'end':end},
                               'content_sha256':document['content_sha256'],
                               'extraction_quality':document.get('extraction','unspecified')}
                contexts[pid]={'text':documents.compact(text),'ranges':[]}
            flattened=contexts[pid]['text'];quoted=documents.compact(ref['quote'])
            position=flattened.find(quoted)
            contexts[pid]['ranges'].append((max(0,position-1200),min(len(flattened),position+len(quoted)+1200)))
            evidence.append({'passage_id':pid,'quote':ref['quote']})
        packet.append({'claim_id':claim['id'],'statement':claim['statement'],'kind':claim['kind'],'caveat':claim.get('caveat',''),'evidence':evidence})
    for pid,context in contexts.items():
        merged=[]
        for start,end in sorted(context['ranges']):
            if merged and start<=merged[-1][1]:
                merged[-1]=(merged[-1][0],max(merged[-1][1],end))
            else:
                merged.append((start,end))
        passages[pid]['surrounding_source_text']='\n[Separate source excerpt]\n'.join(context['text'][start:end] for start,end in merged)
        passages[pid]['review_excerpt_whitespace_normalized']=True
    return {'review_packet_id':checked['review_packet_id'],'rendered_report':checked['markdown'],'scope':report['scope'],
            'claims_to_review':packet,'passages_to_review':passages,'gaps_to_review':report.get('gaps',[]),
            'review_instructions':'Review the complete rendered report. Match each claim and its exact quotations to passages_to_review by passage_id; source context is stored once per passage. Check comparators, units, assumptions, omissions, contradictions and source independence. Preserve the precise scope of proofs and measurements. Qualify or remove unsupported wording. Submit per-claim verdicts and reasons through validate_research_report; a changed draft needs a fresh review packet.',
            'status':'structural preflight passed; semantic review pending'}
