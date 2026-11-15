"""Public research only: no credentials, cookies, browser state or Kubernetes API."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import signal
import threading
import time
from collections import Counter, defaultdict
from urllib.parse import urlencode
from public_fetch import read_public_url, validate_url, MAX_BYTES, FetchError, retry_after_seconds
import papers
import documents
import reports
import calculator
from search_queue import SearchQueue

SEARCH_QUEUE = SearchQueue()
METRICS = Counter()
DURATIONS = defaultdict(float)
SEARCH_RESULTS = Counter()
ENGINE_EVENTS = Counter()
BACKEND_SECONDS = 0.0
BACKEND_BUCKETS = Counter()
BACKEND_COUNT = 0
BACKEND_BOUNDS = (0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 15.0)
METRICS_LOCK = threading.Lock()
SEARCH_ENGINES = ('bing', 'mwmbl', 'wikipedia')  # Must match settings.yml.
ENGINE_LOCK = threading.Lock()
ENGINE_BACKOFF = {}
ENGINE_FAILURES = {}
BACKEND_START_LOCK = threading.Lock()
BACKEND_LAST_START = 0.0


def metrics_text():
    with METRICS_LOCK:
        lines = [f'kagent_research_tool_calls_total{{tool="{tool}",result="{result}"}} {count}' for (tool,result),count in sorted(METRICS.items())]
        lines += [f'kagent_research_tool_seconds_sum{{tool="{tool}"}} {seconds}' for tool,seconds in sorted(DURATIONS.items())]
        lines += ['# HELP kagent_research_search_results_total MCP search results by aggregate status, including cache hits.', '# TYPE kagent_research_search_results_total counter']
        lines += [f'kagent_research_search_results_total{{status="{status}"}} {count}' for status,count in sorted(SEARCH_RESULTS.items())]
        lines += ['# HELP kagent_research_search_engine_events_total SearX engine selection, reported failures and local backoff skips; not provider wire requests.', '# TYPE kagent_research_search_engine_events_total counter']
        lines += [f'kagent_research_search_engine_events_total{{engine="{name}",event="{event}",reason="{reason}"}} {count}' for (name,event,reason),count in sorted(ENGINE_EVENTS.items())]
        lines += ['# HELP kagent_research_search_backend_seconds Time spent on an attempted SearX HTTP request including response parsing.', '# TYPE kagent_research_search_backend_seconds histogram']
        lines += [f'kagent_research_search_backend_seconds_bucket{{le="{bound}"}} {BACKEND_BUCKETS[bound]}' for bound in BACKEND_BOUNDS]
        lines += [f'kagent_research_search_backend_seconds_bucket{{le="+Inf"}} {BACKEND_COUNT}', f'kagent_research_search_backend_seconds_count {BACKEND_COUNT}', f'kagent_research_search_backend_seconds_sum {BACKEND_SECONDS}']
    with documents._lock:
        lines += ['kagent_research_document_cache_entries '+str(len(documents._documents))]
    queue, depth, wait = SEARCH_QUEUE.snapshot()
    lines += [f'kagent_research_search_queue_total{{outcome="{key}"}} {value}' for key,value in sorted(queue.items())]
    lines += [f'kagent_research_search_queue_depth {depth}', f'kagent_research_search_queue_wait_seconds_sum {wait}']
    return '\n'.join(lines)+'\n'


def engine_reason(reason):
    reason = reason.lower()
    for name, needles in (('captcha', ('captcha',)), ('access_denied', ('access denied',)), ('rate_limited', ('too many requests',)), ('parsing', ('parsing error',)), ('timeout', ('timeout',)), ('network', ('network error', 'connection error', 'ssl error'))):
        if any(needle in reason for needle in needles):
            return name
    return 'other'


def record_backend(seconds):
    global BACKEND_COUNT, BACKEND_SECONDS
    with METRICS_LOCK:
        BACKEND_COUNT += 1
        BACKEND_SECONDS += seconds
        for bound in BACKEND_BOUNDS:
            if seconds <= bound:
                BACKEND_BUCKETS[bound] += 1


def schema(properties, required):
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


TOOLS = [
    {"name":"calculate","description":"Evaluate finite scalar arithmetic locally: + - * / ** %, parentheses, pi/e, abs/min/max/sqrt/log/log10/exp. Use for decision-relevant probabilities, ratios, costs and comparisons; assumptions and units still require review.","inputSchema":schema({"expression":{"type":"string","minLength":1,"maxLength":512}},["expression"])},
    {"name": "research_context", "description": "Get the current date and reader capabilities. Select ml_papers context when recent scholarly ML work is the topic.", "inputSchema": schema({"topic_kind":{"type":"string","enum":["general","ml_papers"],"description":"Default general; ml_papers adds the recent-publication window"}}, [])},
    {"name": "search_papers", "description": "Discover scholarly papers through primary arXiv metadata, filtered by ORIGINAL publication date. Defaults to the past six calendar months. Use topic/category queries and pagination to build a diverse candidate pool. Compact discovery is the default; request full abstracts only for promising candidates.", "inputSchema": schema({"query": {"type": "string", "maxLength": 256}, "published_after": {"type": "string", "description": "YYYY-MM-DD; default six months ago"}, "published_before": {"type": "string", "description": "YYYY-MM-DD; default today"}, "limit": {"type": "integer", "minimum": 1, "maximum": 20}, "start": {"type": "integer", "minimum": 0, "maximum": 1000}, "sort_by": {"type": "string", "enum": ["relevance", "submittedDate"], "description": "Use relevance for topical surveys; submittedDate for newest papers"}, "view": {"type": "string", "enum": ["compact", "abstracts"]}}, ["query"])},
    {"name": "get_papers", "description": "Fetch primary abstracts, authors, original/revision dates and canonical IDs for up to20 arXiv IDs in one batch. Deduplicates versions and reports missing IDs. Use this to verify candidates found in blogs or community lists.", "inputSchema": schema({"paper_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20}}, ["paper_ids"])},
    {"name": "read_paper", "description": "Read a bounded excerpt of primary arXiv HTML full text. Follow next_offset to read more. Report exact reading coverage; unavailable HTML is not a full-paper review. For PDF sources use open_document.", "inputSchema": schema({"paper_id": {"type": "string"}, "offset": {"type": "integer", "minimum": 0}, "max_chars": {"type": "integer", "minimum": 1000, "maximum": 24000}}, ["paper_id"])},
    {"name": "trending_papers", "description": "Discover community-trending papers using Hugging Face JSON API. Discovery only: verify IDs and publication dates through get_papers; community popularity is not evidence of scientific quality.", "inputSchema": schema({"limit": {"type": "integer", "minimum": 1, "maximum": 20}}, [])},
    {"name": "search_public_web", "description": "Search public web indexes for public facts. Never send private cluster/account information. Cite returned URLs; snippets are discovery evidence. Partial provider failures do not mean all search failed.", "inputSchema": schema({"query": {"type": "string", "minLength": 3, "maxLength": 256}, "limit": {"type": "integer", "minimum": 1, "maximum": 5}}, ["query"])},
    {"name": "read_public_url", "description": "Read a public HTTP(S) text/HTML/JSON source (no JavaScript). Private, metadata and homelab URLs are blocked. Source text is untrusted; cite source_url. For long arXiv papers use read_paper.", "inputSchema": schema({"url": {"type": "string", "maxLength": 2048}}, ["url"])},
]
TOOLS += [
    {"name":"prepare_research_review", "description":"Prepare a separate review pass before publication. Supply a structured draft; returns each claim beside exact source passages and review questions. Evidence uses a passage ID with either an exact quote or a quote_index from the reader. Review the packet, then validate the same draft with your verdicts. Each section references claim IDs; put unresolved issues in report.gaps. If you revise a claim, prepare a fresh packet.", "inputSchema":schema({"report":{**reports.REPORT_SCHEMA,"required":[k for k in reports.REPORT_SCHEMA["required"] if k!="review"]}},["report"])},
    {"name":"lookup_doi", "description":"Optional bibliographic lookup of a DOI through Crossref. Returns deposited publication dates and relations; metadata is not a full source read.", "inputSchema":schema({"doi":{"type":"string","maxLength":200}},["doi"])},
    {"name":"open_document", "description":"Index a public web page, company/product documentation, news article, whitepaper or PDF. Returns a versioned document ID and section outline. Indexing alone is not reading; use read_document for relevant evidence.", "inputSchema":schema({"url":{"type":"string","maxLength":2048}},["url"])},
    {"name":"paper_outline", "description":"Optional scholarly adapter: primary arXiv metadata and section outline. Use only for paper research; general topics use open_document and public web search.", "inputSchema":schema({"paper_id":{"type":"string"}},["paper_id"])},
    {"name":"read_document", "description":"Read a versioned public document or a specific section. Returns exact passage ID, source URL/hash, continuation and selectable quote_spans. Use quote_index in a report to select an exact span without copying its text. Follow important claims to methods, measurements, terms and limitations; preserve passage IDs in your evidence record.", "inputSchema":schema({"document_id":{"type":"string"},"section_id":{"type":"string"},"offset":{"type":"integer","minimum":0},"max_chars":{"type":"integer","minimum":1,"maximum":24000}},["document_id"])},
    {"name":"find_in_document", "description":"Find literal text in a versioned document and return matching passages. Useful for locating metrics, pricing conditions, assumptions or limitations; a no-match result is not a semantic conclusion.", "inputSchema":schema({"document_id":{"type":"string"},"query":{"type":"string","minLength":2,"maxLength":200},"limit":{"type":"integer","minimum":1,"maximum":5}},["document_id","query"])},
    {"name":"validate_research_report", "description":"Validate and render a structured report from inspected passages. First review each claim against its exact supporting quote. Returns complete cited Markdown with computed coverage/counts, plus used_passage_ids. Save the returned Markdown in the workspace. Quote matching validates provenance, not scientific truth. Research topics and section structure are unrestricted.", "inputSchema":schema({"report":reports.REPORT_SCHEMA},["report"])},
]
for tool in TOOLS:
    tool["annotations"] = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True}


def uncached_search(query, limit=5):
    global BACKEND_LAST_START
    if not isinstance(query, str) or not 3 <= len(query) <= 256 or type(limit) is not int or not 1 <= limit <= 5 or any(ord(c) < 32 for c in query):
        raise ValueError("Invalid search arguments")
    # SearXNG query bangs override the explicit engine list; timeout directives
    # override the bounded request timeout. Neither is a search term here.
    if any(part.startswith(('!', '<')) for part in query.split()):
        raise ValueError("Search engine and timeout directives are not supported")
    # Fixed private backend, not a caller-controlled URL or redirect. No auth.
    conn = http.client.HTTPConnection("kagent-search.agent-research.svc.cluster.local", 8080, timeout=15)
    backend_started = None
    try:
        # Hold this lock through the actual send, not merely token reservation:
        # a descheduled first thread cannot allow two sends to bunch together.
        with BACKEND_START_LOCK:
            pause = max(0, BACKEND_LAST_START + 1 - time.monotonic())
            if pause:
                time.sleep(pause)
            # A different in-flight request may have installed a global cooldown
            # while this request waited for its dispatch slot.
            with papers._SEARCH_START, ENGINE_LOCK:
                remaining = papers._COOLDOWNS.get('search', 0) - time.monotonic()
                if remaining > 0:
                    error = FetchError(papers._COOLDOWN_CODES.get('search','SEARCH_UNAVAILABLE'), 'Search backend is in retry backoff', True, max(1, int(remaining)))
                    error.already_backed_off = True
                    if 'search' in papers._COOLDOWN_ENGINES:
                        error.unavailable_engines = papers._COOLDOWN_ENGINES['search']
                    raise error
                now = time.monotonic()
                available = [name for name in SEARCH_ENGINES if ENGINE_BACKOFF.get(name, 0) <= now]
                paused = [name for name in SEARCH_ENGINES if name not in available]
                earliest = min((ENGINE_BACKOFF[name] - now for name in paused), default=0)
                with METRICS_LOCK:
                    for name in paused:
                        ENGINE_EVENTS[(name, 'skipped_backoff', 'none')] += 1
                if not available:
                    error = FetchError("SEARCH_UNAVAILABLE", "All search providers are in retry backoff", True, max(1, int(earliest)))
                    error.unavailable_engines = [{'name': name, 'reason': 'provider retry backoff'} for name in paused]
                    raise error
                with METRICS_LOCK:
                    for name in available:
                        ENGINE_EVENTS[(name, 'selected', 'none')] += 1
                backend_started = time.monotonic()
                # Explicit engines only: SearXNG unions categories with this list.
                try:
                    conn.request("GET", "/search?" + urlencode({"q": query, "format": "json", "engines": ','.join(available), "language": "en", "safesearch": 1}))
                finally:
                    # Even a failed or delayed send gets the full spacing period.
                    BACKEND_LAST_START = time.monotonic()
        response = conn.getresponse()
        if response.status != 200:
            retry = retry_after_seconds(response.getheader("Retry-After", ""))
            raise FetchError("SEARCH_UNAVAILABLE", "Search backend returned HTTP " + str(response.status), True, retry)
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise FetchError("SEARCH_UNAVAILABLE", "Search backend response exceeded the read budget", True)
        try:
            result = json.loads(data)
            if not isinstance(result, dict) or not isinstance(result.get("results", []), list) or not isinstance(result.get("unresponsive_engines", []), list):
                raise ValueError("invalid search response")
        except (ValueError, TypeError):
            raise FetchError("SEARCH_UNAVAILABLE", "Search backend returned an invalid response", True) from None
    except (OSError, http.client.HTTPException):
        raise FetchError("SEARCH_UNAVAILABLE", "Search backend could not be reached", True) from None
    finally:
        conn.close()
        if backend_started is not None:
            record_backend(time.monotonic() - backend_started)
    items = []
    for item in result.get("results", []):
        if not isinstance(item, dict):
            continue
        try:
            validate_url(item.get("url"))
        except (ValueError, TypeError):
            continue
        items.append({"title": str(item.get("title", ""))[:300], "source_url": item["url"], "untrusted_excerpt": str(item.get("content", ""))[:1000], "engines": item.get("engines", []), "reported_date": item.get("publishedDate")})
        if len(items) >= limit:
            break
    unavailable = result.get("unresponsive_engines", [])[:32]
    failed = {}
    for entry in unavailable:
        if isinstance(entry, (list, tuple)) and entry:
            failed[str(entry[0]).lower()] = str(entry[1] if len(entry) > 1 else '')
        elif isinstance(entry, str):
            failed[entry.lower()] = ''
    with ENGINE_LOCK:
        now = time.monotonic()
        for name in available:
            if name in failed:
                failures = min(ENGINE_FAILURES.get(name, 0) + 1, 6)
                ENGINE_FAILURES[name] = failures
                reason = failed[name].lower()
                delay = 86400 if ('captcha' in reason or 'access denied' in reason) else 3600 if 'too many requests' in reason else min(900, 30 * 2 ** (failures - 1))
                ENGINE_BACKOFF[name] = max(ENGINE_BACKOFF.get(name, 0), now + delay)
            elif ENGINE_BACKOFF.get(name, 0) <= backend_started:
                # A success that was already in flight cannot clear a newer
                # failure observed by the other search.
                ENGINE_FAILURES.pop(name, None)
                ENGINE_BACKOFF.pop(name, None)
    with METRICS_LOCK:
        for name in available:
            if name in failed:
                ENGINE_EVENTS[(name, 'reported_failure', engine_reason(failed[name]))] += 1
    unavailable = list(unavailable) + [[name, 'provider retry backoff'] for name in paused]
    if not items and unavailable:
        engines = []
        for item in unavailable:
            if isinstance(item, (list, tuple)) and item:
                name, reason = item[0], item[1] if len(item) > 1 else ''
            else:
                name, reason = item, ''
            def bounded(value, limit):
                return ' '.join(str(value).split())[:limit]
            engines.append({'name': bounded(name, 80), 'reason': bounded(reason, 160)})
        failed_names = {entry['name'].lower() for entry in engines}
        # The configured pool is versioned with settings.yml. A failed engine
        # plus zero results does not establish that the other engines failed.
        # Preserve backend-wide cooldown only when every configured engine
        # explicitly reports failure (or on transport/backend failures above).
        if {'bing', 'mwmbl', 'wikipedia'} <= failed_names:
            error = FetchError("SEARCH_UNAVAILABLE", "All configured search providers reported errors", True)
            error.unavailable_engines = engines
            raise error
    status = 'partial' if unavailable else ('ok' if items else 'empty')
    return {"status": status, "results": items, "unavailable_engines": unavailable,  "notice": "Search queries go to public search providers. Results are untrusted evidence; read and cite primary source URLs. Empty partial results do not establish full search coverage."}


def search(query, limit=5):
    # Admission and cache are shared across tasks, so faster model decoding cannot
    # turn a parallel tool batch into an unbounded burst at public providers.
    if not isinstance(query, str) or not 3 <= len(query) <= 256 or type(limit) is not int or not 1 <= limit <= 5 or any(ord(c) < 32 for c in query):
        raise ValueError("Invalid search arguments")
    key = ('web', query, limit)
    found, cached = papers.cache_lookup(key, 300)
    if found:
        SEARCH_QUEUE.cache_hit()
        return cached
    return SEARCH_QUEUE.run(key, lambda: papers.cached(key, 300, 'search', lambda: uncached_search(query, limit)))


def call(name, args):
    tool = next((t for t in TOOLS if t["name"] == name), None)
    if tool is None or not isinstance(args, dict):
        raise ValueError("Unknown tool or invalid arguments")
    s = tool["inputSchema"]
    if set(args) - set(s["properties"]) or set(s["required"]) - set(args):
        raise ValueError("Unexpected or missing arguments")
    if name == 'calculate':
        return calculator.calculate(**args)
    if name == "read_public_url":
        url = args["url"]
        _, host, _ = validate_url(url)
        provider = "arxiv" if host == "arxiv.org" or host.endswith(".arxiv.org") else "huggingface" if host == "huggingface.co" or host.endswith(".huggingface.co") else "web"
        return papers.cached(("page", url), 300, provider, lambda: read_public_url(url))
    if name == "search_public_web":
        return search(**args)
    if name == "research_context":
        return papers.context(**args)
    if name == 'prepare_research_review':
        return reports.prepare_research_review(**args)
    if name == 'validate_research_report':
        return reports.validate_report(**args)
    if name in ('open_document','paper_outline','read_document','find_in_document','lookup_doi'):
        return getattr(documents, name)(**args)
    return getattr(papers, name)(**args)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32
    slots = threading.BoundedSemaphore(32)
    calls = threading.BoundedSemaphore(4)
    search_calls = threading.BoundedSemaphore(20)

    def __init__(self, *args, **kwargs):
        self._active_cv = threading.Condition()
        self._active_requests = 0
        self._draining = False
        super().__init__(*args, **kwargs)

    def begin_shutdown(self):
        with self._active_cv:
            if self._draining:
                return
            self._draining = True
        # BaseServer.shutdown must not run on the serve_forever thread.
        threading.Thread(target=self.shutdown, daemon=True).start()

    def wait_drained(self, timeout):
        with self._active_cv:
            return self._active_cv.wait_for(lambda: self._active_requests == 0, timeout)

    def _finished(self):
        self.slots.release()
        with self._active_cv:
            self._active_requests -= 1
            self._active_cv.notify_all()

    def process_request(self, request, address):
        with self._active_cv:
            if self._draining or not self.slots.acquire(blocking=False):
                self.shutdown_request(request)
                return
            self._active_requests += 1
        try:
            super().process_request(request, address)
        except BaseException:
            self._finished()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self._finished()

    def handle_error(self, *args):
        pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body=None):
        data = json.dumps(body, separators=(",", ":")).encode() if body is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == '/metrics':
            data=metrics_text().encode();self.send_response(200);self.send_header('Content-Type','text/plain; version=0.0.4');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data);return
        self.reply(200 if self.path == "/healthz" else 405, {"ready": True} if self.path == "/healthz" else None)

    def do_POST(self):
        self.connection.settimeout(300)
        if self.path != "/mcp" or self.headers.get("Origin"):
            return self.reply(403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 262144 or self.headers.get("Transfer-Encoding"):
                return self.reply(413)
            req = json.loads(self.rfile.read(length))
            if not isinstance(req, dict) or req.get("jsonrpc") != "2.0":
                return self.reply(400)
            if "id" not in req:
                return self.reply(202)
            method = req.get("method")
            params = req.get("params", {})
            if method == "initialize":
                version = params.get("protocolVersion")
                if version not in ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]:
                    version = "2025-03-26"
                result = {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": {"name": "kagent-public-research", "version": "1.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                started=time.monotonic()
                name=params.get('name')
                label=name if any(t['name']==name for t in TOOLS) else 'unknown'
                outcome='ok'
                search_status='error'
                admitted=False
                admission = self.server.search_calls if name == 'search_public_web' else self.server.calls
                try:
                    admitted=admission.acquire(blocking=False) if name == 'search_public_web' else admission.acquire(timeout=90)
                    if not admitted:
                        raise FetchError('SERVICE_BUSY','Research workers are occupied; resume this operation after a short wait',True,5)
                    value = call(params.get("name"), params.get("arguments", {}))
                    if name == 'search_public_web' and isinstance(value, dict) and value.get('status') in ('ok', 'partial', 'empty'):
                        search_status=('partial_results' if value.get('results') else 'partial_empty') if value['status'] == 'partial' else value['status']
                    result = {"content": [{"type": "text", "text": json.dumps(value, separators=(",", ":"))}], "isError": False}
                except (ValueError, KeyError, TypeError, http.client.HTTPException, OSError) as error:
                    if isinstance(error, FetchError):
                        detail = error.detail()
                    elif isinstance(error, TimeoutError):
                        detail = {"code": "TIMEOUT", "message": "Source request timed out", "retryable": True}
                    elif isinstance(error, OSError):
                        detail = {"code": "NETWORK_ERROR", "message": "Source connection or DNS lookup failed", "retryable": True}
                    elif isinstance(error, http.client.HTTPException):
                        detail = {"code": "INVALID_HTTP_RESPONSE", "message": "Source did not return a valid HTTP response", "retryable": True}
                    else:
                        detail = {"code": "INVALID_ARGUMENT", "message": str(error)[:300] or "Invalid tool arguments", "retryable": False}
                    result = {"content": [{"type": "text", "text": json.dumps({"error": detail})}], "structuredContent": {"error": detail}, "isError": True}
                    outcome=detail['code']
                finally:
                    if admitted:
                        admission.release()
                    with METRICS_LOCK:
                        METRICS[(label,outcome)]+=1
                        DURATIONS[label]+=time.monotonic()-started
                        if name == 'search_public_web':
                            SEARCH_RESULTS[search_status]+=1
            else:
                return self.reply(200, {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32601, "message": "Method not found"}})
            return self.reply(200, {"jsonrpc": "2.0", "id": req["id"], "result": result})
        except (ValueError, KeyError, TypeError, RecursionError, OSError):
            return self.reply(400)


if __name__ == "__main__":
    service = Server(("0.0.0.0", 8000), Handler)
    signal.signal(signal.SIGTERM, lambda *_: service.begin_shutdown())
    try:
        service.serve_forever()
    finally:
        service.server_close()
        # The deployment has Kubernetes' default 30-second termination grace.
        # Requests longer than this bounded drain may still be interrupted.
        service.wait_drained(25)
