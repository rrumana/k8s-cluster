"""Bounded durable cache of public sources fetched by the research service.

Only the fetch/reader paths insert records. Callers cannot upload evidence.
Session ownership and reading receipts remain in the private runtime.
"""
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

MAX_BYTES = 2 * 1024**3
_lock = threading.RLock()


def connect():
    directory = os.environ.get('RESEARCH_EVIDENCE_DIRECTORY')
    if not directory:
        return None
    Path(directory).mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(Path(directory) / 'public-evidence.sqlite3'), timeout=30)
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, body TEXT NOT NULL, bytes INTEGER NOT NULL, accessed REAL NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS passages (id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE, start INTEGER NOT NULL, end INTEGER NOT NULL)')
    return db


def save_document(document):
    with _lock:
        db = connect()
        if db is None:
            return
        try:
            body = json.dumps(document, ensure_ascii=False)
            with db:
                db.execute('INSERT INTO documents VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body, bytes=excluded.bytes, accessed=excluded.accessed',
                           (document['document_id'], body, len(body.encode()), time.time()))
                size = db.execute('SELECT COALESCE(SUM(bytes),0) FROM documents').fetchone()[0]
                if size > MAX_BYTES:
                    for identifier, count in db.execute('SELECT id,bytes FROM documents ORDER BY accessed').fetchall():
                        db.execute('DELETE FROM documents WHERE id=?', (identifier,))
                        size -= count
                        if size <= MAX_BYTES:
                            break
        finally:
            db.close()


def load_document(identifier):
    with _lock:
        db = connect()
        if db is None:
            return None
        try:
            with db:
                row = db.execute('SELECT body FROM documents WHERE id=?', (identifier,)).fetchone()
                if row:
                    db.execute('UPDATE documents SET accessed=? WHERE id=?', (time.time(), identifier))
                    return json.loads(row[0])
        finally:
            db.close()


def save_passage(identifier, document_id, start, end):
    with _lock:
        db = connect()
        if db is None:
            return
        try:
            with db:
                db.execute('INSERT OR IGNORE INTO passages VALUES (?,?,?,?)', (identifier, document_id, start, end))
        finally:
            db.close()


def load_passage(identifier):
    with _lock:
        db = connect()
        if db is None:
            return None
        try:
            return db.execute('SELECT document_id,start,end FROM passages WHERE id=?', (identifier,)).fetchone()
        finally:
            db.close()
