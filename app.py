import os
import hashlib
import time
import logging
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from flask import Flask, request, jsonify

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024

logging.basicConfig(level=logging.INFO)

DB_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": int(os.getenv("DB_PORT", "5432")),
    "dbname": os.getenv("DB_NAME", "documents"),
    "user": os.getenv("DB_USER", "docuser"),
    "password": os.getenv("DB_PASSWORD", ""),
    "connect_timeout": 3,
}


@contextmanager
def get_db():
    with psycopg.connect(
        **DB_CONFIG,
        row_factory=dict_row
    ) as conn:
        yield conn


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS documents (
                id SERIAL PRIMARY KEY,
                title VARCHAR(255) NOT NULL,
                content TEXT NOT NULL,
                words INTEGER NOT NULL,
                characters INTEGER NOT NULL,
                lines INTEGER NOT NULL,
                checksum VARCHAR(64) NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)


@app.get("/")
def index():
    return jsonify({
        "service": "DocAnalyzer",
        "hostname": os.getenv("HOSTNAME", "unknown"),
        "version": "1.0.0"
    })


@app.get("/healthz")
def health():
    return jsonify({"status": "ok"})


@app.get("/readyz")
def readiness():
    try:
        with get_db() as conn:
            conn.execute("SELECT 1")
        return jsonify({"status": "ready"})
    except psycopg.Error:
        return jsonify({"status": "not ready"}), 503


@app.post("/api/documents")
def create_document():
    data = request.get_json(silent=True) or {}

    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON"}), 400

    title = data.get("title", "")
    content = data.get("content", "")

    if not isinstance(title, str) or not isinstance(content, str):
        return jsonify({"error": "Invalid field types"}), 400

    title = title.strip()

    if not title or len(title) > 255 or not content.strip():
        return jsonify({"error": "Invalid title or content"}), 400

    words = len(content.split())
    characters = len(content)
    lines = len(content.splitlines())
    checksum = hashlib.sha256(
        content.encode("utf-8")
    ).hexdigest()

    with get_db() as conn:
        document = conn.execute("""
            INSERT INTO documents (
                title, content, words,
                characters, lines, checksum
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id, title, words, characters,
                      lines, checksum, created_at
        """, (
            title, content, words,
            characters, lines, checksum
        )).fetchone()

    app.logger.info("Document created: %s", document["id"])

    return jsonify(document), 201


@app.get("/api/documents")
def list_documents():
    with get_db() as conn:
        documents = conn.execute("""
            SELECT id, title, words, characters,
                   lines, checksum, created_at
            FROM documents
            ORDER BY id DESC
            LIMIT 100
        """).fetchall()

    return jsonify(documents)


@app.get("/api/documents/<int:document_id>")
def get_document(document_id):
    with get_db() as conn:
        document = conn.execute("""
            SELECT * FROM documents WHERE id = %s
        """, (document_id,)).fetchone()

    if document is None:
        return jsonify({"error": "Document not found"}), 404

    return jsonify(document)


@app.delete("/api/documents/<int:document_id>")
def delete_document(document_id):
    with get_db() as conn:
        result = conn.execute(
            "DELETE FROM documents WHERE id = %s",
            (document_id,)
        )

        if result.rowcount == 0:
            return jsonify({"error": "Document not found"}), 404

    return "", 204


@app.get("/api/compute")
def compute():
    try:
        duration = float(request.args.get("seconds", "0.5"))

        if not 0.1 <= duration <= 2:
            raise ValueError
    except ValueError:
        return jsonify({"error": "Use seconds between 0.1 and 2"}), 400

    start = time.monotonic()
    iterations = 0
    payload = b"docanalyzer"

    while time.monotonic() - start < duration:
        payload = hashlib.sha256(payload).digest()
        iterations += 1

    return jsonify({
        "hostname": os.getenv("HOSTNAME", "unknown"),
        "iterations": iterations,
        "duration": round(time.monotonic() - start, 3)
    })


@app.errorhandler(psycopg.Error)
def database_error(error):
    app.logger.error("Database operation failed: %s", type(error).__name__)
    return jsonify({"error": "Database unavailable"}), 503


def wait_for_db():
    for attempt in range(30):
        try:
            init_db()
            app.logger.info("Database initialized")
            return
        except psycopg.Error:
            app.logger.warning(
                "Waiting for database: attempt %s",
                attempt + 1
            )
            time.sleep(2)

    raise RuntimeError("Database unavailable")


wait_for_db()