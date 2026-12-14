import os
import json
import base64
import secrets

from flask import Flask, request, redirect, session, render_template, url_for, jsonify
from dotenv import load_dotenv

from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request

from urllib.parse import urlparse


# =====================================
# CONFIG
# =====================================

load_dotenv()

BASE_URL     = os.getenv("BASE_URL", "http://localhost:8080")
REDIRECT_URI = f"{BASE_URL}/api/oauth2callback"

CLIENT_FILE = "client_secret.json"

TURSO_URL   = os.getenv("TURSO_DB_URL", "")
TURSO_TOKEN = os.getenv("TURSO_AUTH_TOKEN", "")

# libsql:// → https:// for HTTP client
if TURSO_URL.startswith("libsql://"):
    TURSO_HTTP_URL = "https://" + TURSO_URL[len("libsql://"):]
elif TURSO_URL.startswith("wss://"):
    TURSO_HTTP_URL = "https://" + TURSO_URL[len("wss://"):]
else:
    TURSO_HTTP_URL = TURSO_URL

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
API_SECRET_KEY = os.getenv("API_SECRET_KEY", "tui hkssu ekta bokar bokaa")


# =====================================
# DB — libsql-client (HTTP, no compile)
# =====================================

from libsql_client import create_client_sync


def _client():
    if TURSO_HTTP_URL and TURSO_TOKEN:
        return create_client_sync(
            url=TURSO_HTTP_URL,
            auth_token=TURSO_TOKEN,
        )
    # Local fallback: sqlite via libsql-client file:// scheme
    return create_client_sync(url="file:users.db")


def _exec(sql, args=None):
    args = args or []
    with _client() as client:
        rs = client.execute(sql, args)
        # rs: ResultSet — .rows gives list of rows, .columns names
        return rs


def init_db():
    with _client() as client:
        client.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                google_sub    TEXT UNIQUE NOT NULL,
                google_email  TEXT,
                token_json    TEXT NOT NULL,
                connected_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)


def save_user(google_sub, email, token_json):
    with _client() as client:
        # libsql doesn't support ON CONFLICT DO UPDATE in a single exec on
        # all versions; do it manually.
        rs = client.execute(
            "SELECT id FROM users WHERE google_sub=?", [google_sub]
        )
        if rs.rows:
            client.execute(
                "UPDATE users SET token_json=?, "
                "google_email=COALESCE(?, google_email), "
                "connected_at=CURRENT_TIMESTAMP WHERE google_sub=?",
                [token_json, email, google_sub],
            )
        else:
            client.execute(
                "INSERT INTO users (google_sub, google_email, token_json) "
                "VALUES (?, ?, ?)",
                [google_sub, email, token_json],
            )


def get_user_by_sub(google_sub):
    with _client() as client:
        rs = client.execute(
            "SELECT id, google_email, token_json FROM users WHERE google_sub=?",
            [google_sub],
        )
        return tuple(rs.rows[0]) if rs.rows else None


def get_all_users():
    with _client() as client:
        rs = client.execute(
            "SELECT id, google_email, token_json, connected_at "
            "FROM users ORDER BY id ASC"
        )
        return [tuple(r) for r in rs.rows]


def delete_user_by_id(uid):
    with _client() as client:
        client.execute("DELETE FROM users WHERE id=?", [uid])


def count_users():
    with _client() as client:
        rs = client.execute("SELECT COUNT(*) FROM users")
        return rs.rows[0][0]


init_db()


# =====================================
# OAUTH
# =====================================






def notify_admin_telegram(email):
    import threading
    import requests
    import datetime
    
    bot_token = os.getenv("BOT_TOKEN")
    admin_id = os.getenv("ADMIN_ID")
    
    if not bot_token or not admin_id:
        print("NOTIFY ERROR: BOT_TOKEN or ADMIN_ID missing!")
        return

    def _send():
        now = datetime.datetime.now().strftime("%d-%b-%Y, %I:%M %p")
        msg = f"🔔 <b>New User Connected!</b>\n\n📧 <b>Email:</b> {email}\n🕒 <b>Time:</b> {now}\n🌐 <b>Total Users:</b> {count_users()}"
        
        try:
            url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            payload = {"chat_id": admin_id, "text": msg, "parse_mode": "HTML"}
            requests.post(url, json=payload, timeout=10)
        except Exception as e:
            print("Notify Error:", e)

    threading.Thread(target=_send, daemon=True).start()


def build_flow(state):
    # Read from environment variable first (Vercel), fallback to file
    client_json_str = os.getenv("GOOGLE_CLIENT_JSON")
    if client_json_str:
        client_config = json.loads(client_json_str)
        flow = Flow.from_client_config(
            client_config, scopes=SCOPES, state=state
        )
    else:
        flow = Flow.from_client_secrets_file(
            CLIENT_FILE, scopes=SCOPES, state=state
        )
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






def notify_bot_new_user(email):
    import threading
    import urllib.request
    
    RENDER_BOT_URL = os.getenv("RENDER_BOT_URL", "https://yt-auto-subscribe.onrender.com")
    
    def _send():
        import datetime
        now = datetime.datetime.now().strftime("%d-%b-%Y, %I:%M %p")
        data = json.dumps({"email": email, "time": now}).encode()
        req = urllib.request.Request(
            f"{RENDER_BOT_URL}/new-user", 
            data=data, 
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        try:
            urllib.request.urlopen(req, timeout=15)
        except Exception as e:
            print("Notify bot error:", e)

    threading.Thread(target=_send, daemon=True).start()

@web.route("/")
@web.route("/api")
def home():
    import traceback
    try:
        c = count_users()
        return render_template("index.html",
                               count=c,
                               connected=session.get("email"))
    except Exception as e:
        # Vercel-এ আসল error দেখার জন্য
        return f"<h2>Error Details:</h2><pre>{traceback.format_exc()}</pre>", 500


@web.route("/login")
@web.route("/api/login")
def login():
    state = secrets.token_urlsafe(24)
    flow = build_flow(state)
    url, _ = flow.authorization_url(
        access_type="offline",
        prompt="consent",
        include_granted_scopes="true",
    )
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
        notify_admin_telegram(email or "Unknown")
        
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


# =====================================
# API for bot
# =====================================

@web.route("/api/ping")
def ping():
    return jsonify({"ok": True})


@web.route("/api/users")
def api_users():
    if request.headers.get("X-API-Key") != API_SECRET_KEY:
        return jsonify({"error": "Unauthorized"}), 401
    rows = get_all_users()
    return jsonify([
        {
            "id": r[0],
            "email": r[1],
            "token_json": r[2],
            "connected_at": str(r[3]),
        }
        for r in rows
    ])


@web.route("/api/users/<int:uid>/delete", methods=["POST"])
def api_delete_user(uid):
    if request.headers.get("X-API-Key") != API_SECRET_KEY:
        return jsonify({"error": "Unauthorized"}), 401
    delete_user_by_id(uid)
    return jsonify({"ok": True})


# Local testing


# =====================================
# LEGAL PAGES (for Google quota form)
# =====================================

@web.route("/privacy")
def privacy_policy():
    return """
<!DOCTYPE html>
<html>
<head>
<title>Privacy Policy - YT Auto Subscribe</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { font-family: sans-serif; max-width: 800px; margin: 40px auto; padding: 20px; line-height: 1.6; color: #333; }
  h1, h2 { color: #1e293b; }
  a { color: #3b82f6; }
</style>
</head>
<body>
<h1>Privacy Policy</h1>
<p><strong>Last updated:</strong> December 2026</p>

<h2>1. What We Do</h2>
<p>YT Auto Subscribe is a service that allows users to voluntarily connect their Google account to have YouTube channels subscribed on their behalf by an administrator.</p>

<h2>2. What Data We Access</h2>
<p>When you sign in with Google, we request only the following permission:</p>
<ul>
  <li><strong>YouTube scope</strong> (<code>https://www.googleapis.com/auth/youtube</code>) — to subscribe you to channels chosen by the administrator.</li>
  <li><strong>Email address</strong> — to identify your account in our system.</li>
</ul>

<h2>3. What We Do NOT Do</h2>
<ul>
  <li>We do NOT read, edit, or delete your videos or playlists.</li>
  <li>We do NOT access your Gmail, Google Drive, Google Photos, or any other Google service.</li>
  <li>We do NOT change your password or account settings.</li>
  <li>We do NOT share your data with third parties.</li>
</ul>

<h2>4. Data Storage</h2>
<p>Your email address and OAuth refresh token are stored securely in our Turso cloud database. The token is used only to perform the YouTube subscription actions you have opted into.</p>

<h2>5. How to Disconnect</h2>
<p>You can disconnect your account at any time by clicking the "Disconnect" button on your dashboard, or by revoking access directly in your Google account at <a href="https://myaccount.google.com/permissions">myaccount.google.com/permissions</a>.</p>

<h2>6. Contact</h2>
<p>For questions about this policy, contact: <strong>tirthochakroborty2@gmail.com</strong></p>
</body>
</html>
"""


@web.route("/terms")
def terms_of_service():
    return """
<!DOCTYPE html>
<html>
<head>
<title>Terms of Service - YT Auto Subscribe</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { font-family: sans-serif; max-width: 800px; margin: 40px auto; padding: 20px; line-height: 1.6; color: #333; }
  h1, h2 { color: #1e293b; }
</style>
</head>
<body>
<h1>Terms of Service</h1>
<p><strong>Last updated:</strong> December 2026</p>

<h2>1. Acceptance</h2>
<p>By using YT Auto Subscribe, you agree to these terms.</p>

<h2>2. Service Description</h2>
<p>YT Auto Subscribe is a free service that lets users connect their Google account so that an administrator can subscribe them to YouTube channels they approve.</p>

<h2>3. User Responsibilities</h2>
<ul>
  <li>You must own the Google account you connect.</li>
  <li>You may disconnect at any time.</li>
  <li>Do not use the service for spam or fraudulent activity.</li>
</ul>

<h2>4. Service Availability</h2>
<p>The service is provided "as is" without warranties. We are not responsible for any YouTube account issues caused by Google's own policies.</p>

<h2>5. Termination</h2>
<p>We reserve the right to remove any user at any time if abuse is detected.</p>

<h2>6. Contact</h2>
<p>Questions: <strong>tirthochakroborty2@gmail.com</strong></p>
</body>
</html>
"""


if __name__ == "__main__":
    web.run(host="0.0.0.0", port=8080, debug=False)


# Vercel entrypoint alias
app = web
