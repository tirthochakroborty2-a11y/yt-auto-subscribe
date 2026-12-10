import os
import json
import asyncio
import aiohttp
from dotenv import load_dotenv

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters
)

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from urllib.parse import urlparse
from http.server import BaseHTTPRequestHandler, HTTPServer

load_dotenv()

BOT_TOKEN  = os.getenv("BOT_TOKEN")
ADMIN_ID   = int(os.getenv("ADMIN_ID", "0"))
BASE_URL   = os.getenv("BASE_URL", "http://localhost:8080")
WEB_API    = os.getenv("WEB_API_URL", "http://localhost:8080")
PING_INTERVAL = 300
API_SECRET_KEY = os.getenv("API_SECRET_KEY", "tui hkssu ekta bokar bokaa")

SCOPES = [
    "https://www.googleapis.com/auth/youtube",
    "openid",
    "email",
]

def is_admin(uid):
    return ADMIN_ID != 0 and uid == ADMIN_ID

async def api_get_users():
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(f"{WEB_API}/api/users", headers={"X-API-Key": API_SECRET_KEY}, timeout=aiohttp.ClientTimeout(total=10)) as r:
                if r.status == 200:
                    return await r.json()
    except Exception as e:
        print("api_get_users error:", e)
    return []

async def api_count_users():
    users = await api_get_users()
    return len(users)

async def api_delete_user(uid):
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(f"{WEB_API}/api/users/{uid}/delete", headers={"X-API-Key": API_SECRET_KEY}, timeout=aiohttp.ClientTimeout(total=10)) as r:
                return r.status == 200
    except Exception as e:
        print("api_delete_user error:", e)
    return False

def extract_channel_identifier(text):
    text = text.strip()
    if text.startswith("UC") and len(text) == 24:
        return ("id", text)
    if text.startswith("@"):
        return ("handle", text.split("/")[0])
    if not text.startswith("http"):
        text = "https://" + text
    path = urlparse(text).path.strip("/")
    if path.startswith("channel/"):
        return ("id", path.split("/", 1)[1])
    if path.startswith("@"):
        return ("handle", path.split("/")[0])
    if path.startswith("c/") or path.startswith("user/"):
        return ("username", path.split("/", 1)[1])
    if path:
        return ("username", path.split("/")[0])
    return (None, None)

def resolve_channel(youtube, id_type, value):
    if id_type == "id":
        try:
            r = youtube.channels().list(part="snippet", id=value).execute()
            items = r.get("items", [])
            return items[0] if items else None
        except Exception:
            return None
    if id_type == "handle":
        try:
            r = youtube.channels().list(part="snippet", forHandle=value).execute()
            if r.get("items"):
                return r["items"][0]
        except Exception:
            pass
    if id_type == "username":
        try:
            r = youtube.channels().list(part="snippet", forUsername=value).execute()
            if r.get("items"):
                return r["items"][0]
        except Exception:
            pass
    try:
        r = youtube.search().list(part="snippet", q=value, type="channel", maxResults=1).execute()
        items = r.get("items", [])
        if items:
            ch_id = items[0]["snippet"]["channelId"]
            r2 = youtube.channels().list(part="snippet", id=ch_id).execute()
            return r2["items"][0] if r2.get("items") else None
    except Exception:
        pass
    return None

async def get_admin_youtube():
    users = await api_get_users()
    for u in users:
        try:
            creds = Credentials.from_authorized_user_info(json.loads(u["token_json"]), SCOPES)
            if creds.expired and creds.refresh_token:
                await asyncio.to_thread(creds.refresh, Request())
            return build("youtube", "v3", credentials=creds, cache_discovery=False)
        except Exception:
            continue
    return None

def subscribe_user_sync(token_json, channel_id):
    import time
    import random
    
    try:
        creds = Credentials.from_authorized_user_info(json.loads(token_json), SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
    except Exception as e:
        return "error", f"token: {e}"

    try:
        yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
        
        # 1. Check if already subscribed
        chk = yt.subscriptions().list(part="id", forChannelId=channel_id, mine=True).execute()
        if chk.get("items"):
            return "already", "already subscribed"

        # 2. ULTIMATE ANTI-SPAM: Get latest video, like it, and "watch" it
        search_res = yt.search().list(
            part="id", channelId=channel_id, maxResults=3, order="date", type="video"
        ).execute()
        
        if search_res.get("items"):
            # Pick a random video from the latest 3
            video_item = random.choice(search_res["items"])
            video_id = video_item["id"]["videoId"]
            
            try:
                # Like the video
                yt.videos().rate(id=video_id, rating="like").execute()
                # Wait 3-5 seconds to simulate a real human watching
                time.sleep(random.uniform(3.0, 5.0)) 
            except Exception:
                pass 

        # 3. Subscribe to the channel
        yt.subscriptions().insert(
            part="snippet",
            body={"snippet": {"resourceId": {"kind": "youtube#channel", "channelId": channel_id}}}
        ).execute()
        
        # 4. Wait a bit so YouTube doesn't flag the rapid actions
        time.sleep(random.uniform(1.0, 2.0))
        
        return "ok", "subscribed"
    except HttpError as e:
        return "error", f"HTTP {e.resp.status}: {e.content[:200]}"
    except Exception as e:
        return "error", str(e)

async def subscribe_user(token_json, channel_id):
    return await asyncio.to_thread(subscribe_user_sync, token_json, channel_id)

def admin_keyboard(count):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"👥 View All Users ({count})", callback_data="list_all")],
        [InlineKeyboardButton("📊 Stats", callback_data="stats")],
    ])

def user_list_keyboard(users, page=0, per_page=10):
    start = page * per_page
    end = start + per_page
    page_users = users[start:end]
    total_pages = (len(users) + per_page - 1) // per_page
    buttons = []
    for u in page_users:
        label = f"👤 {u['email'] or 'unknown'}"
        buttons.append([InlineKeyboardButton(label, callback_data=f"user:{u['id']}")])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀ Prev", callback_data=f"page:{page-1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton("Next ▶", callback_data=f"page:{page+1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton("🔙 Back", callback_data="stats")])
    return InlineKeyboardMarkup(buttons)

def user_detail_keyboard(uid):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🗑 Delete this user", callback_data=f"del:{uid}")],
        [InlineKeyboardButton("🔙 Back to list", callback_data="list_all")],
    ])

def confirm_delete_keyboard(uid):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Yes, delete", callback_data=f"delok:{uid}")],
        [InlineKeyboardButton("❌ Cancel", callback_data=f"user:{uid}")],
    ])

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_admin(uid):
        await update.message.reply_text("🔒 This bot is admin-only.\n\n" f"To connect your Google account, visit:\n{BASE_URL}")
        return
    total = await api_count_users()
    await update.message.reply_text("👑 ADMIN PANEL\n\n" f"Connected users: {total}\n\n" "• Send a YouTube channel link to mass-subscribe\n" "• Tap a button below to manage users", reply_markup=admin_keyboard(total))

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    data = q.data
    if data == "stats":
        users = await api_get_users()
        msg = f"📊 STATS\n\n👥 Total users: {len(users)}\n"
        if users:
            latest = users[-1].get("connected_at", "unknown")
            msg += f"\n🕒 Latest: {latest}"
        await q.edit_message_text(msg, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👥 View All Users", callback_data="list_all")], [InlineKeyboardButton("🔙 Back", callback_data="back_main")]]))
    elif data == "back_main":
        total = await api_count_users()
        await q.edit_message_text("👑 ADMIN PANEL\n\n" f"Connected users: {total}\n\n" "• Send a YouTube channel link to mass-subscribe\n" "• Tap a button below to manage users", reply_markup=admin_keyboard(total))
    elif data == "list_all":
        users = await api_get_users()
        if not users:
            await q.edit_message_text("No users yet.")
            return
        await q.edit_message_text(f"👥 ALL USERS ({len(users)})\n\n" "Tap a user to see details:", reply_markup=user_list_keyboard(users, page=0))
    elif data.startswith("page:"):
        page = int(data.split(":")[1])
        users = await api_get_users()
        await q.edit_message_text(f"👥 ALL USERS ({len(users)})\n\n" "Tap a user to see details:", reply_markup=user_list_keyboard(users, page=page))
    elif data.startswith("user:"):
        uid_str = data.split(":")[1]
        users = await api_get_users()
        target = next((u for u in users if str(u["id"]) == uid_str), None)
        if not target:
            await q.edit_message_text("User not found.")
            return
        await q.edit_message_text(f"👤 USER DETAILS\n\n" f"🆔 DB ID: {target['id']}\n" f"📧 Email: {target['email'] or 'unknown'}\n" f"🕒 Connected: {target.get('connected_at', 'unknown')}\n\n" f"Token is stored — this user will be included " f"in mass-subscribe.", reply_markup=user_detail_keyboard(target["id"]))
    elif data.startswith("del:"):
        uid_str = data.split(":")[1]
        await q.edit_message_text(f"⚠️ Are you sure you want to delete user #{uid_str}?\n" f"This removes their token permanently.", reply_markup=confirm_delete_keyboard(uid_str))
    elif data.startswith("delok:"):
        uid_str = data.split(":")[1]
        ok = await api_delete_user(int(uid_str))
        if ok:
            await q.edit_message_text(f"✅ User #{uid_str} deleted.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👥 View All Users", callback_data="list_all")], [InlineKeyboardButton("🔙 Back", callback_data="back_main")]]))
        else:
            await q.edit_message_text("❌ Failed to delete user.")

async def receive_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(f"🔒 Admin-only bot.\nConnect here: {BASE_URL}")
        return
    text = update.message.text.strip()
    yt = await get_admin_youtube()
    if not yt:
        await update.message.reply_text("❌ No connected users yet. Cannot resolve channel.")
        return
    id_type, value = extract_channel_identifier(text)
    if not id_type:
        await update.message.reply_text("❌ Invalid link/format.")
        return
    status = await update.message.reply_text("🔎 Detecting channel...")
    ch = await asyncio.to_thread(resolve_channel, yt, id_type, value)
    if not ch:
        await status.edit_text("❌ Channel not found.")
        return
    ch_id = ch["id"]
    title = ch["snippet"]["title"]
    total = await api_count_users()
    confirm = InlineKeyboardMarkup([[InlineKeyboardButton(f"🚀 Mass-subscribe ALL {total} users", callback_data=f"mass:{ch_id}")], [InlineKeyboardButton("❌ Cancel", callback_data="cancel")]])
    await status.edit_text("🔍 CHANNEL DETECTED\n\n" f"📛 Name: {title}\n" f"🆔 ID: {ch_id}\n" f"🔗 https://youtube.com/channel/{ch_id}\n\n" f"Connected users: {total}\n\n" "Press below to subscribe every connected user.", reply_markup=confirm)

async def mass_subscribe_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        await q.edit_message_text("Access denied.")
        return
    ch_id = q.data.split(":", 1)[1]
    users = await api_get_users()
    if not users:
        await q.edit_message_text("No users connected.")
        return
    await q.edit_message_text(f"⏳ Subscribing {len(users)} users...\n" "This may take a while.")
    ok = already = err = 0
    err_lines = []
    ok_emails = []
    already_emails = []
    for u in users:
        st, msg = await subscribe_user(u["token_json"], ch_id)
        await asyncio.sleep(2)  # 2 second gap between each user to avoid YouTube spam filter
        if st == "ok":
            ok += 1
            ok_emails.append(u["email"] or f"#{u['id']}")
        elif st == "already":
            already += 1
            already_emails.append(u["email"] or f"#{u['id']}")
        else:
            err += 1
            if len(err_lines) < 10:
                err_lines.append(f"• {u['email'] or 'unknown'}: {msg[:80]}")
    report = (f"✅ DONE\n\n" f"Subscribed:  {ok}\n" f"Already:     {already}\n" f"Failed:      {err}\n" f"Total:       {len(users)}\n")
    if ok_emails:
        report += "\n🆕 Newly subscribed:\n"
        report += "\n".join(f"• {e}" for e in ok_emails[:15])
        if len(ok_emails) > 15:
            report += f"\n...and {len(ok_emails)-15} more"
    if already_emails:
        report += "\n\n🔁 Already subscribed:\n"
        report += "\n".join(f"• {e}" for e in already_emails[:10])
        if len(already_emails) > 10:
            report += f"\n...and {len(already_emails)-10} more"
    if err_lines:
        report += "\n\n❌ Errors (first 10):\n" + "\n".join(err_lines)
    await q.message.reply_text(report)

async def cancel_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.edit_message_text("Cancelled.")

async def self_ping(app):
    while True:
        await asyncio.sleep(PING_INTERVAL)
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(f"{WEB_API}/api/ping", timeout=aiohttp.ClientTimeout(total=10)) as r:
                    print(f"self-ping status: {r.status}")
        except Exception as e:
            print("self-ping error:", e)


# =====================================
# DUMMY WEB SERVER (for Render Free Tier)
# =====================================
class DummyHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is alive!")

    def do_POST(self):
        if self.path == "/new-user":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data)
                email = data.get("email", "Unknown")
                time_str = data.get("time", "Unknown")
                
                # Send telegram message
                import urllib.request
                msg = (
                    f"🔔 <b>New User Connected!</b>\n\n"
                    f"📧 <b>Email:</b> {email}\n"
                    f"🕒 <b>Time:</b> {time_str}"
                )
                url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
                payload = json.dumps({"chat_id": ADMIN_ID, "text": msg, "parse_mode": "HTML"}).encode()
                req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=10)
                
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"OK")
            except Exception as e:
                print("Handler error:", e)
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b"Error")
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass # Prevent spamming logs

def run_dummy_server():
    port = int(os.environ.get("PORT", 8080))
    server = HTTPServer(("0.0.0.0", port), DummyHandler)
    server.serve_forever()

def main():
    import threading
    threading.Thread(target=run_dummy_server, daemon=True).start()
    
    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN missing")
    if not ADMIN_ID:
        raise ValueError("ADMIN_ID missing")
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(mass_subscribe_handler, pattern=r"^mass:"))
    app.add_handler(CallbackQueryHandler(cancel_handler, pattern=r"^cancel$"))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_channel))
    async def post_init(application):
        asyncio.create_task(self_ping(application))
    app.post_init = post_init
    print("Bot started!")
    app.run_polling()

if __name__ == "__main__":
    main()
