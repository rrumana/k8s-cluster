"""Reconcile signed Gitea PR notifications into Huly issue activity."""
import hashlib
import hmac
import json
import logging
import re
import sqlite3
import threading
import time
import uuid
from collections import Counter
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ISSUE = "tracker:class:Issue"
COMMENT = "chunter:class:ChatMessage"
KEY = re.compile(r"(?<![A-Za-z0-9_])([A-Z][A-Z0-9_]*-[0-9]+)(?![A-Za-z0-9_])")
BASE = "https://git.rcrumana.xyz"
TRANSACTOR = "http://huly-transactor:3333/api/v1"
QUEUE = "/state/pulls.sqlite"
CONFIG = Path(__file__).with_name("repositories.json")
SECRETS = Path("/credentials")
wake = threading.Event()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(url, authorization, data=None):
    req = Request(url, data=json.dumps(data).encode() if data is not None else None,
                  headers={"Authorization": authorization, "Content-Type": "application/json"})
    with build_opener(NoRedirect).open(req, timeout=20) as response:
        result = json.load(response)
    if isinstance(result, dict) and result.get("error"):
        raise ValueError("upstream application error")
    return result


def secret(name):
    return (SECRETS / name).read_text().strip()


def connect():
    db = sqlite3.connect(QUEUE, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def initialize(db):
    db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS pending (
            repo INTEGER, number INTEGER, revision INTEGER NOT NULL, due REAL NOT NULL,
            failures INTEGER NOT NULL, PRIMARY KEY(repo,number)
        );
        CREATE TABLE IF NOT EXISTS linked (
            repo INTEGER, number INTEGER, issue TEXT, PRIMARY KEY(repo,number,issue)
        );
    """)


def enqueue(db, repo, number):
    with db:
        db.execute("""INSERT INTO pending VALUES (?, ?, 1, 0, 0)
            ON CONFLICT(repo,number) DO UPDATE SET revision=revision+1, due=0, failures=0""",
                   (repo, number))


def ticket_keys(pr):
    text = "\n".join((pr["title"], pr.get("body") or "", pr["head"]["ref"]))
    return set(KEY.findall(text))


def comment_markup(name, number, state, referenced):
    href = f"{BASE}/{name}/pulls/{number}"
    status = f" · {state}" + ("" if referenced else " · ticket reference removed")
    return json.dumps({"type": "doc", "content": [{"type": "paragraph", "content": [
        {"type": "text", "text": f"{name}#{number}",
         "marks": [{"type": "link", "attrs": {"href": href}}]},
        {"type": "text", "text": status}]}]}, separators=(",", ":"), ensure_ascii=False)


class Huly:
    def __init__(self):
        self.workspace = str(uuid.UUID(secret("workspace")))
        self.auth = "Bearer " + secret("huly-token")
        account = self.call("account")
        if account["uuid"] != secret("bot-id") or account["role"] != "USER":
            raise ValueError("unexpected Huly identity or role")
        self.account = account
        self.author = account["primarySocialId"]

    def call(self, method, query="", data=None):
        return request(f"{TRANSACTOR}/{method}/{self.workspace}{query}", self.auth, data)

    def find(self, cls, query):
        params = urlencode({"class": cls, "query": json.dumps(query), "limit": 1})
        docs = self.call("find-all", "?" + params)
        if isinstance(docs, dict) and docs.get("dataType") == "TotalArray":
            docs = docs["value"]
        if not isinstance(docs, list):
            raise ValueError("unexpected Huly query response")
        # The REST endpoint can elide fields already present in its query.
        return {**query, "_class": cls, **docs[0]} if docs else None

    def transaction(self, cls, object_id, object_class, space, **fields):
        tx = {"_id": uuid.uuid4().hex, "_class": "core:class:"+cls, "space": "core:space:Tx",
              "objectId": object_id, "objectClass": object_class, "objectSpace": space,
              "modifiedBy": self.author, "modifiedOn": time.time_ns() // 1_000_000, **fields}
        if cls == "TxCreateDoc":
            tx["createdBy"] = self.author
        self.call("tx", data=tx)

    def ensure_contact(self):
        # A headless member never runs Huly Workbench's ensureEmployee on login.
        person = "contact:class:Person"
        space = "contact:space:Contacts"
        social = next(s for s in self.account["fullSocialIds"] if s["_id"] == self.author)
        who = self.account["uuid"]
        contact = self.find(person, {"personUuid": who})
        if contact:
            cid = contact["_id"]
        else:
            cid = uuid.uuid5(uuid.NAMESPACE_URL, f"huly:{self.workspace}/contact/{who}").hex
            self.transaction("TxCreateDoc", cid, person, space,
                             attributes={"personUuid": who, "name": "PR Links,Gitea", "city": "", "avatarType": "color"})
        identity = self.find("contact:class:SocialIdentity", {"_id": self.author})
        if not identity:
            attrs = {k: social[k] for k in ("type", "value", "key", "verifiedOn", "isDeleted")}
            self.transaction("TxCreateDoc", self.author, "contact:class:SocialIdentity", space,
                             attachedTo=cid, attachedToClass=person, collection="socialIds", attributes=attrs)
        elif identity["attachedTo"] != cid:
            raise ValueError("unexpected contact for bot social identity")
        if not self.find("contact:mixin:Employee", {"_id": cid}):
            self.transaction("TxMixin", cid, person, space, mixin="contact:mixin:Employee",
                             attributes={"active": True, "role": "USER"})

    def comment(self, issue, repo, number, message, referenced):
        cid = uuid.uuid5(uuid.NAMESPACE_URL, f"{BASE}/repo/{repo}/pull/{number}/issue/{issue['_id']}").hex
        old = self.find(COMMENT, {"_id": cid})
        if old and (old.get("createdBy", old["modifiedBy"]) != self.author or old["attachedTo"] != issue["_id"]):
            raise ValueError("unexpected comment owner or parent")
        if (old and old["message"] == message) or (not old and not referenced):
            return
        parent = {"collection": "comments", "attachedTo": issue["_id"], "attachedToClass": issue["_class"]}
        if old:
            self.transaction("TxUpdateDoc", cid, COMMENT, issue["space"], **parent, operations={"message": message})
        else:
            self.transaction("TxCreateDoc", cid, COMMENT, issue["space"], **parent,
                             attributes={"message": message, "attachments": 0})
        saved = self.find(COMMENT, {"_id": cid})
        if not saved or saved.get("message") != message:
            raise ValueError("comment was not persisted")


def issue_summary(client):
    def projected(cls, *fields):
        result = client.call("find-all", data={"_class": cls, "query": {},
                             "options": {"projection": dict.fromkeys(fields, 1), "total": True}})
        docs = result["value"]
        if not isinstance(docs, list) or result["total"] != len(docs):
            raise ValueError("incomplete Huly summary query")
        return docs

    statuses = projected("tracker:class:IssueStatus", "name", "category")
    names = {row["_id"]: row["name"] for row in statuses}
    categories = {row["_id"]: row["category"] for row in statuses}
    counts = Counter(dict.fromkeys(names.values(), 0))
    by_category = Counter()
    issues = projected(ISSUE, "status")
    for issue in issues:
        status = issue.get("status")
        counts[names.get(status, "Unknown status")] += 1
        by_category[categories.get(status)] += 1
    return {
        "counts": {
            "backlog": by_category["task:statusCategory:UnStarted"],
            "todo": by_category["task:statusCategory:ToDo"],
            "inProgress": by_category["task:statusCategory:Active"],
            "done": by_category["task:statusCategory:Won"],
        },
        "rows": [{"label": "Total issues", "count": len(issues)}] + [
            {"label": label, "count": count} for label, count in counts.items()
        ],
    }


class SummaryHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/issue-summary":
            return self.send_error(404)
        try:
            body = json.dumps(issue_summary(Huly())).encode()
            status = 200
        except Exception as exc:
            logging.warning("Issue summary unavailable: %s", type(exc).__name__)
            body = b'{"error":"Huly issue counts unavailable"}'
            status = 503
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def reconcile(db, name, repo, number):
    pr = request(f"http://gitea-http.development:3000/api/v1/repos/{name}/pulls/{number}", "token " + secret("gitea-token"))
    if pr["base"]["repo"]["id"] != repo or pr["number"] != number:
        raise ValueError("unexpected PR identity")
    keys = ticket_keys(pr)
    old = {row[0] for row in db.execute("SELECT issue FROM linked WHERE repo=? AND number=?", (repo, number))}
    if not keys and not old:
        return
    state = "merged" if pr["merged"] else pr["state"]
    if state not in ("open", "closed", "merged"):
        raise ValueError("unknown PR state")
    client = Huly()
    for key in sorted(keys | old):
        issue = client.find(ISSUE, {"identifier": key})
        if issue is None:
            # PRs can mention other trackers (e.g. CVE-2026). Only link visible Huly issues.
            continue
        with db:
            db.execute("INSERT OR IGNORE INTO linked VALUES (?,?,?)", (repo, number, key))
        client.comment(issue, repo, number, comment_markup(name, number, state, key in keys), key in keys)


def work(repos):
    with closing(connect()) as db:
        while True:
            row = db.execute("SELECT * FROM pending WHERE due<=? ORDER BY due LIMIT 1", (time.time(),)).fetchone()
            if not row:
                wake.wait(2)
                wake.clear()
                continue
            repo, number, revision = row["repo"], row["number"], row["revision"]
            try:
                name = repos.get(str(repo))
                if name:
                    reconcile(db, name, repo, number)
                with db:
                    db.execute("DELETE FROM pending WHERE repo=? AND number=? AND revision=?", (repo, number, revision))
                logging.info("Reconciled repo=%s PR=%s", repo, number)
            except Exception as exc:
                failures = row["failures"] + 1
                logging.warning("Retrying repo=%s PR=%s failure=%s HTTP=%s", repo, number,
                                type(exc).__name__, getattr(exc, "code", "-"))
                with db:
                    db.execute("""UPDATE pending SET failures=?,due=? WHERE repo=? AND number=? AND revision=?""",
                               (failures, time.time()+min(900, 2**min(failures,10)), repo, number, revision))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code):
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self.reply(200 if self.path == "/healthz" and self.server.worker.is_alive() else 503)

    def do_POST(self):
        if self.path != "/gitea":
            return self.reply(404)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4 * 1024 * 1024:
                return self.reply(413)
            self.connection.settimeout(10)
            raw = self.rfile.read(length)
            expected = hmac.digest(secret("webhook-key").encode(), raw, hashlib.sha256).hex()
            if not hmac.compare_digest(expected, self.headers.get("X-Gitea-Signature", "")):
                return self.reply(403)
            payload = json.loads(raw)
            repo = payload["repository"]["id"]
            if self.server.repos.get(str(repo)) != payload["repository"]["full_name"]:
                return self.reply(403)
            if self.headers.get("X-Gitea-Event") != "pull_request":
                return self.reply(204)
            number = payload["pull_request"]["number"]
            if type(number) is not int or number < 1:
                return self.reply(400)
            with closing(connect()) as db:
                enqueue(db, repo, number)
            wake.set()
            self.reply(202)
        except (TypeError, ValueError, KeyError):
            self.reply(400)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    with closing(connect()) as db:
        initialize(db)
    with (ThreadingHTTPServer(("", 8080), Handler) as server,
          ThreadingHTTPServer(("", 8081), SummaryHandler) as summary):
        threading.Thread(target=summary.serve_forever, daemon=True).start()
        server.repos = json.loads(CONFIG.read_text())
        server.worker = threading.Thread(target=work, args=(server.repos,), daemon=True)
        server.worker.start()
        server.serve_forever()
