import json
import sqlite3
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import threading
import hashlib
import hmac

import bridge


class IssueSummaryTests(unittest.TestCase):
    def test_shared_status_labels_empty_states_and_unknown_status(self):
        client = Mock()
        statuses = [{"_id": str(i), "name": name, "category": "task:statusCategory:" + category}
                    for i, (name, category) in enumerate([("Todo", "ToDo"), ("Todo", "ToDo"),
                                                          ("Done", "Won"), ("Review", "Active"),
                                                          ("Canceled", "Lost")])]
        issues = [{"status": status} for status in ["0", "1", "3", "4", "removed"]]
        client.call.side_effect = [{"value": rows, "total": len(rows)} for rows in (statuses, issues)]
        summary = bridge.issue_summary(client)
        self.assertEqual(summary["counts"], {"backlog": 0, "todo": 2, "inProgress": 1, "done": 0})
        rows = summary["rows"]
        self.assertEqual({row["label"]: row["count"] for row in rows},
                         {"Total issues": 5, "Todo": 2, "Done": 0, "Review": 1, "Canceled": 1, "Unknown status": 1})

    def test_partial_results_are_unavailable(self):
        client = Mock()
        client.call.return_value = {"value": [], "total": 1}
        with self.assertRaises(ValueError):
            bridge.issue_summary(client)


class MemoryHuly(bridge.Huly):
    def __init__(self):
        self.author = "bot"
        self.docs = {}
        self.writes = []

    def find(self, cls, query):
        if cls == bridge.ISSUE and query["identifier"] in {"WEB-42", "OPS-7"}:
            return {"_id": query["identifier"], "_class": cls, "space": "project"}
        return self.docs.get(query.get("_id"))

    def call(self, method, query="", data=None):
        self.writes.append(data)
        doc = self.docs.setdefault(data["objectId"], {**data, "_id": data["objectId"]})
        doc.update(data.get("attributes", data.get("operations", {})))


class BridgeTests(unittest.TestCase):
    def test_reconcile_replays_edits_merge_and_second_repository(self):
        huly = MemoryHuly()
        self.addCleanup(huly.docs.clear)
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        bridge.initialize(db)
        pr = {"base": {"repo": {"id": 21}}, "head": {"ref": "feature/WEB-42"},
              "number": 3, "state": "open", "merged": False, "title": "WEB-42", "body": ""}
        with patch.object(bridge, "secret", return_value="token"), patch.object(bridge, "request", return_value=pr), patch.object(bridge, "Huly", return_value=huly):
            def sync(repo=21, name="owner/portfolio"):
                bridge.reconcile(db, name, repo, 3)
            sync()
            sync()
            self.assertEqual(len(huly.writes), 1)
            pr.update(title="OPS-7", body="CVE-2026", head={"ref":"feature/fix"})
            sync()
            self.assertEqual(len(huly.docs), 2)
            self.assertTrue(any("reference removed" in doc["message"] for doc in huly.docs.values()))
            pr.update(merged=True, state="closed")
            sync()
            sync()
            self.assertTrue(all("merged" in doc["message"] for doc in huly.docs.values()))
            pr["base"]["repo"]["id"] = 13
            sync(13, "owner/cluster")
            self.assertEqual(len(huly.docs), 3)

    def test_http_signature_scope_and_durable_ack(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, patch.object(bridge, "QUEUE", tmp+"/queue"), patch.object(bridge, "secret", return_value="test"):
            from contextlib import closing
            with closing(bridge.connect()) as db:
                bridge.initialize(db)
                with bridge.ThreadingHTTPServer(("127.0.0.1",0),bridge.Handler) as server:
                    server.repos = {"13":"owner/cluster"}
                    thread = threading.Thread(target=server.serve_forever)
                    thread.start()
                    try:
                        def send(repo, signed=True, event="pull_request"):
                            raw=json.dumps({"repository":{"id":13,"full_name":repo},"pull_request":{"number":7}}).encode()
                            sig=hmac.digest(b"test",raw,hashlib.sha256).hex() if signed else "bad"
                            req=Request(f"http://127.0.0.1:{server.server_port}/gitea",data=raw,headers={"X-Gitea-Signature":sig,"X-Gitea-Event":event})
                            try:
                                with urlopen(req) as r:
                                    return r.status
                            except HTTPError as ex:
                                with ex:
                                    return ex.code
                        self.assertEqual(send("owner/cluster",False),403)
                        self.assertEqual(send("other/cluster"),403)
                        self.assertEqual(send("owner/cluster",event="push"),204)
                        self.assertEqual(send("owner/cluster"),202)
                        self.assertEqual(send("owner/cluster"),202)
                        self.assertEqual(tuple(db.execute("SELECT repo,number,revision FROM pending").fetchone()),(13,7,2))
                    finally:
                        server.shutdown()
                        thread.join()


if __name__ == "__main__":
    unittest.main()
