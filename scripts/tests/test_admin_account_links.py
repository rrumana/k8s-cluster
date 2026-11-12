"""Exercise existing-account linking against a real SQLite transaction."""

import contextlib
import importlib.util
import io
from pathlib import Path
import sqlite3
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "cluster/platform/observability/monitoring/grafana-identity-link.py"
SPEC = importlib.util.spec_from_file_location("grafana_identity_link", SOURCE)
LINK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LINK)


class GrafanaAccountLinkTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "grafana.db"
        with sqlite3.connect(self.database) as connection:
            connection.executescript('''
                CREATE TABLE user (id INTEGER PRIMARY KEY, uid TEXT, login TEXT,
                    email TEXT, is_admin INTEGER, is_disabled INTEGER, password TEXT);
                CREATE TABLE user_auth (id INTEGER PRIMARY KEY, user_id INTEGER,
                    user_uid TEXT, auth_module TEXT, auth_id TEXT, created DATETIME);
                CREATE TABLE org_user (user_id INTEGER, org_id INTEGER, role TEXT);
                CREATE TABLE dashboard (id INTEGER PRIMARY KEY, data TEXT);
                INSERT INTO user VALUES (1,'existing-uid','admin','admin@localhost',1,0,'unchanged-hash');
                INSERT INTO org_user VALUES (1,1,'Admin');
                INSERT INTO dashboard VALUES (1,'existing-dashboard');
            ''')

    def execute(self, sql, values=()):
        with sqlite3.connect(self.database) as connection:
            return connection.execute(sql, values).fetchall()

    def link(self):
        with contextlib.redirect_stdout(io.StringIO()):
            LINK.link(self.database)

    def test_preserves_existing_account_and_state_and_is_idempotent(self):
        before = {table: self.execute(f'SELECT * FROM "{table}"')
                  for table in ("user", "org_user", "dashboard")}
        self.link()
        first = self.execute("SELECT * FROM user_auth")
        self.assertEqual(first[0][1:5], (1, "existing-uid", LINK.MODULE, LINK.SUBJECT))
        self.link()
        self.assertEqual(self.execute("SELECT * FROM user_auth"), first)
        for table, rows in before.items():
            self.assertEqual(self.execute(f'SELECT * FROM "{table}"'), rows)

    def test_accepts_profile_after_successful_oauth_sync(self):
        self.link()
        self.execute("UPDATE user SET email=? WHERE id=1", (LINK.OWNER_EMAIL,))
        self.link()
        self.assertEqual(len(self.execute("SELECT * FROM user_auth")), 1)

    def test_refuses_existing_other_identity(self):
        self.execute("INSERT INTO user_auth VALUES (1,1,'existing-uid',?,'other-subject',CURRENT_TIMESTAMP)", (LINK.MODULE,))
        with self.assertRaisesRegex(RuntimeError, "replace or steal"):
            self.link()
        self.assertEqual(self.execute("SELECT auth_id FROM user_auth"), [("other-subject",)])

    def test_refuses_subject_already_bound_to_other_account(self):
        self.execute("INSERT INTO user_auth VALUES (1,2,'other-uid',?,?,CURRENT_TIMESTAMP)", (LINK.MODULE, LINK.SUBJECT))
        with self.assertRaisesRegex(RuntimeError, "replace or steal"):
            self.link()

    def test_refuses_conflicting_email(self):
        self.execute("INSERT INTO user VALUES (2,'other-uid','other',?,0,0,'other-hash')", (LINK.OWNER_EMAIL,))
        with self.assertRaisesRegex(RuntimeError, "another Grafana account"):
            self.link()
        self.assertEqual(self.execute("SELECT * FROM user_auth"), [])

    def test_refuses_unexpected_or_disabled_administrator(self):
        for mutation in ("is_disabled=1", "is_admin=0", "login='other'", "email='other@example.com'"):
            with self.subTest(mutation=mutation):
                self.execute("UPDATE user SET is_disabled=0,is_admin=1,login='admin',email='admin@localhost'")
                self.execute(f"UPDATE user SET {mutation} WHERE id=1")
                with self.assertRaises(RuntimeError):
                    self.link()
                self.assertEqual(self.execute("SELECT * FROM user_auth"), [])

    def test_allows_native_provisioning_on_fresh_install(self):
        self.execute('DELETE FROM "user"')
        self.link()
        self.assertEqual(self.execute("SELECT * FROM user_auth"), [])
        self.database.unlink()
        self.link()
        self.assertFalse(self.database.exists())


if __name__ == "__main__":
    unittest.main()
