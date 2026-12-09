import os
import json
import base64
import sqlite3
import secrets
from pathlib import Path

from flask import Flask, request, redirect, session, render_template, url_for, jsonify
from dotenv import load_dotenv

from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request

from urllib.parse import urlparse

load_dotenv()

BASE_URL     = os.getenv("BASE_URL", "http://localhost:8080")
REDIRECT_URI = f"{BASE_URL}/api/oauth2callback"

CLIENT_FILE = "client_secret.json"
DB_FILE     = os.getenv("DB_FILE", "/tmp/users.db")

SCOPES = [
    "https://www.googleapis.com/auth/youtube",
    "openid",
    "email",
]

os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

web = Flask(
    __name__,
    template_folder=os.path.join(os.path.dirname(__file__), "..", "templates"),
    static_folder=os.path.join(os.path.dirname(__file__), "..", "static"),
)
web.secret_key = os.getenv("SECRET_KEY", "dev-secret-change-me")

oauth_states = {}

def init_db():
    conn = sqlite3.connect(DB_FILE)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            google_sub    TEXT UNIQUE NOT NULL,
            google_email  TEXT,
            token_json    TEXT NOT NULL,
            connected_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    conn.close()

def save_user(google_sub, email, token_json):
    conn = sqlite3.connect(DB_FILE)
    conn.execute("""
        INSERT INTO users (google_sub, google_email, token_json)
        VALUES (?, ?, ?)
        ON CONFLICT(google_sub) DO UPDATE SET
            token_json   = excluded.token_json,
            google_email = COALESCE(excluded.google_email, users.google_email),
            connected_at = CURRENT_TIMESTAMP
    """, (google_sub, email, token_json))
    conn.commit()
    conn.close()

def get_user_by_sub(google_sub):
    conn = sqlite3.connect(DB_FILE)
    row = conn.execute("SELECT id, google_email, token_json FROM users WHERE google_sub=?", (google_sub,)).fetchone()
    conn.close()
    return row

def get_all_users():
    conn = sqlite3.connect(DB_FILE)
    rows = conn.execute("SELECT id, google_email, token_json, connected_at FROM users ORDER BY id ASC").fetchall()
    conn.close()
    return rows

def delete_user_by_id(uid):
    conn = sqlite3.connect(DB_FILE)
    conn.execute("DELETE FROM users WHERE id=?", (uid,))
    conn.commit()
    conn.close()

def count_users():
    conn = sqlite3.connect(DB_FILE)
    n = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    conn.close()
    return n

init_db()

def build_flow(state):
    flow = Flow.from_client_secrets_file(CLIENT_FILE, scopes=SCOPES, state=state)
    flow.redirect_uri = REDIRECT_URI
    return flow

def decode_id_token(id_token):
    try:
        payload_b64 = id_token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        return json.loads(base64.urlsafe_b64decode(payload_b64))
    except Exception as e:
        print("id_token decode error:", e)
        return None

@web.route("/")
@web.route("/api")
def home():
    return render_template("index.html", count=count_users(), connected=session.get("email"))

@web.route("/login")
@web.route("/api/login")
def login():
    state = secrets.token_urlsafe(24)
    flow = build_flow(state)
    url, _ = flow.authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true",)
    oauth_states[state] = flow.code_verifier
    return redirect(url)

@web.route("/api/oauth2callback")
@web.route("/oauth2callback")
def oauth_callback():
    state = request.args.get("state")
    if not state or state not in oauth_states:
        return "Invalid or expired state. Try again from the homepage.", 400
    code_verifier = oauth_states.pop(state)
    if request.args.get("error"):
        return "Authorization cancelled.", 400
    try:
        flow = build_flow(state)
        flow.code_verifier = code_verifier
        flow.fetch_token(authorization_response=request.url)
        creds = flow.credentials
        email, sub = None, None
        if creds.id_token:
            payload = decode_id_token(creds.id_token)
            if payload:
                email = payload.get("email")
                sub = payload.get("sub")
        if not sub:
            return "Could not read Google account info.", 400
        save_user(sub, email, creds.to_json())
        session["email"] = email or "Connected"
        session["sub"] = sub
        return redirect(url_for("dashboard"))
    except Exception as e:
        print("OAuth error:", e)
        return f"Auth failed: {e}", 400

@web.route("/dashboard")
@web.route("/api/dashboard")
def dashboard():
    if "sub" not in session:
        return redirect(url_for("home"))
    row = get_user_by_sub(session["sub"])
    if not row:
        session.clear()
        return redirect(url_for("home"))
    return render_template("dashboard.html", email=row[1] or "your account")

@web.route("/disconnect", methods=["POST"])
@web.route("/api/disconnect", methods=["POST"])
def disconnect():
    session.clear()
    return redirect(url_for("home"))

@web.route("/api/ping")
def ping():
    return jsonify({"ok": True})

@web.route("/api/users")
def api_users():
    rows = get_all_users()
    return jsonify([{"id": r[0], "email": r[1], "token_json": r[2], "connected_at": r[3]} for r in rows])

@web.route("/api/users/<int:uid>/delete", methods=["POST"])
def api_delete_user(uid):
    delete_user_by_id(uid)
    return jsonify({"ok": True})

if __name__ == "__main__":
    web.run(host="0.0.0.0", port=8080, debug=False)
