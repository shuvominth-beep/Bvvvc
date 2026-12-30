import requests
import time
import json
import os
import uuid
import threading
import random
import re
import copy
import html
import pyotp
import unicodedata
import signal
import sys
from flask import Flask
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from bs4 import BeautifulSoup
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin, urlparse, parse_qs

# ==========================================
# Firebase Setup
# ==========================================

try:
    import firebase_admin
    from firebase_admin import credentials, db as firebase_db
    # Firebase তথ্য Environment Variable (FIREBASE_CREDENTIALS, FIREBASE_URL) থেকে আসে
    _cred_json = os.environ.get("FIREBASE_CREDENTIALS", "").strip()
    _db_url = os.environ.get("FIREBASE_URL", "").strip()
    if _cred_json and not firebase_admin._apps:
        _cred_dict = json.loads(_cred_json)
        if "private_key" in _cred_dict:
            _cred_dict["private_key"] = _cred_dict["private_key"].replace("\\n", "\n")
        _cred = credentials.Certificate(_cred_dict)
        firebase_admin.initialize_app(_cred, {"databaseURL": _db_url})
    FIREBASE_ENABLED = bool(firebase_admin._apps)
    if FIREBASE_ENABLED:
        print("✅ Firebase connected!", flush=True)
    else:
        print("⚠️ Firebase apps empty!", flush=True)
except Exception as _fe:
    FIREBASE_ENABLED = False
    print(f"⚠️ Firebase not available: {_fe}", flush=True)

# ==========================================
# 🔒 Single-instance guard — একই Firebase-এ একসাথে দুটো বট চললে পুরনো ডাটা নতুন ডাটার উপর বসে যায়।
# এই গার্ড Firebase-এ একটা "লক" রাখে: লক যার কাছে সে-ই চলবে, অন্যটা চালু হতে পারবে না (বা চলতে চলতে বন্ধ হয়ে যাবে)।
# ==========================================
_INSTANCE_ID = uuid.uuid4().hex
_LOCK_TTL = 40            # এত সেকেন্ড হার্টবিট না এলে লক "মৃত" ধরা হয় (বট ক্র্যাশ করলে নতুনটা চালু হতে পারবে)
_FB_WRITES_BLOCKED = False

def _lock_ref():
    return firebase_db.reference("/bot_instance_lock")

def _release_instance_lock():
    try:
        if FIREBASE_ENABLED and (_lock_ref().get() or {}).get("id") == _INSTANCE_ID:
            _lock_ref().delete()
    except Exception:
        pass

def _acquire_instance_lock():
    if not FIREBASE_ENABLED:
        return
    waited = 0
    while True:
        try:
            cur = _lock_ref().get() or {}
        except Exception as e:
            print(f"⚠️ Instance lock check failed (continuing): {e}", flush=True)
            return
        age = time.time() - float(cur.get("ts", 0) or 0)
        if (not cur) or cur.get("id") == _INSTANCE_ID or age > _LOCK_TTL:
            break
        if waited >= 50:
            print("🛑 আরেকটা বট ইনস্ট্যান্স (যেমন Render/অন্য সার্ভার) এখনো চলছে — ডাটা নষ্ট হওয়া ঠেকাতে এই বট বন্ধ হচ্ছে। অন্যটা বন্ধ করে আবার চালাও।", flush=True)
            os._exit(1)
        if waited == 0:
            print("⏳ আরেকটা ইনস্ট্যান্সের লক পাওয়া গেছে, কিছুক্ষণ অপেক্ষা করছি...", flush=True)
        time.sleep(5)
        waited += 5
    try:
        _lock_ref().set({"id": _INSTANCE_ID, "ts": time.time()})
    except Exception as e:
        print(f"⚠️ Instance lock set failed: {e}", flush=True)

def _lock_heartbeat():
    global _FB_WRITES_BLOCKED
    while True:
        time.sleep(10)
        try:
            cur = _lock_ref().get() or {}
            if cur and cur.get("id") != _INSTANCE_ID:
                _FB_WRITES_BLOCKED = True
                print("🛑 অন্য একটা বট ইনস্ট্যান্স লক নিয়ে নিয়েছে — ডাটা ওভাররাইট ঠেকাতে এই বট বন্ধ হচ্ছে।", flush=True)
                os._exit(1)
            _lock_ref().set({"id": _INSTANCE_ID, "ts": time.time()})
        except Exception:
            pass

_acquire_instance_lock()
if FIREBASE_ENABLED:
    threading.Thread(target=_lock_heartbeat, daemon=True).start()

# ==========================================
# Configuration (Token & Owner ID)
# ==========================================
# এখানে আপনার আগের বটের আসল TOKEN/OWNER_ID ডিফল্ট হিসেবে বসানো আছে (env var সেট থাকলে সেটাই ব্যবহার হবে, না থাকলে এই ডিফল্টটা কাজ করবে)
TOKEN = os.environ.get("BOT_TOKEN", "").strip()   # টোকেন কোডে নেই — Environment Variable BOT_TOKEN থেকে আসে
if not TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is not set. Set BOT_TOKEN in your host Environment settings.")
BASE_URL = f"https://api.telegram.org/bot{TOKEN}"
FILE_URL = f"https://api.telegram.org/file/bot{TOKEN}/"

try:
    OWNER_ID = int(os.environ.get("OWNER_ID", "").strip())
except ValueError:
    raise RuntimeError("OWNER_ID environment variable must be set and must be a number")
BOT_USERNAME = ""

# ==========================================
# Premium Emoji Database
# ==========================================
PEM = {
    "ok": '<tg-emoji emoji-id="5352694861990501856">✅</tg-emoji>',
    "no": '<tg-emoji emoji-id="6267000941547885720">❌</tg-emoji>',
    "warn": '<tg-emoji emoji-id="5336944168944047463">⚠️</tg-emoji>',
    "admin": '<tg-emoji emoji-id="5353032893096567467">📊</tg-emoji>',
    "user": '<tg-emoji emoji-id="5352861489541714456">👤</tg-emoji>',
    "file": '<tg-emoji emoji-id="5352721946054268944">📁</tg-emoji>',
    "rocket": '<tg-emoji emoji-id="5352597830089347330">🚀</tg-emoji>',
    "graph": '<tg-emoji emoji-id="5352877703043258544">📊</tg-emoji>',
    "money": '<tg-emoji emoji-id="5348469219761626211">💸</tg-emoji>',
    "gift": '<tg-emoji emoji-id="5420396762189831222">🎁</tg-emoji>',
    "msg": '<tg-emoji emoji-id="5337302974806922068">💬</tg-emoji>',
    "gear": '<tg-emoji emoji-id="5420155432272438703">⚙️</tg-emoji>',
    "link": '<tg-emoji emoji-id="5420517437885943844">🔗</tg-emoji>',
    "trash": '<tg-emoji emoji-id="5422557736330106570">🗑</tg-emoji>',
    "upload": '<tg-emoji emoji-id="5353001161878182134">📤</tg-emoji>',
    "world": '<tg-emoji emoji-id="5336972142066047577">🌐</tg-emoji>',
    "lock": '<tg-emoji emoji-id="5353022963132174959">🔐</tg-emoji>',
    "phone": '<tg-emoji emoji-id="4969841369850840381">📱</tg-emoji>',
    "num": '<tg-emoji emoji-id="5352862640592949843">🔢</tg-emoji>',
    "pin": '<tg-emoji emoji-id="5352922460897452503">📍</tg-emoji>',
    "star": '<tg-emoji emoji-id="5352552689983067014">✨</tg-emoji>',
    "hi": '<tg-emoji emoji-id="5353027129250453493">👋</tg-emoji>'
}

GLOBAL_BODY_EMOJIS = {
    "➖": "5870818207383686839", "🚫": "5334807341109908955", "😒": "5334763399299506604",
    "🖥": "6235307467337635626", "🌐": "5334590977837403844", "🌟": "5337102391244263212",
    "🕓": "5336983442125001376", "⌛": "4958503072801228000", "💬": "5337302974806922068",
    "🔐": "5337255927735163754", "🍏": "5337132498965010628", "❔": "5336850036145823599",
    "⚠️": "5336944168944047463", "🔥": "5337267511261960341", "💸": "5348469219761626211",
    "🥚": "5348390922507817684", "👨‍⚖": "5334763399299506604", "🐁": "5348494358205207761",
    "🧻": "5348486915026884464", "⚗": "5346311574221000149", "🛴": "5348075478634766440",
    "📊": "5353032893096567467", "🔢": "5352862640592949843", "👤": "5352861489541714456",
    "📁": "5352721946054268944", "🚀": "5352597830089347330", "💎": "5352838545826420397",
    "📍": "5352922460897452503", "👋": "5353027129250453493", "✅": "5352694861990501856",
    "1️⃣": "5352651766288652742", "2️⃣": "5355186458418257716", "3️⃣": "5352867219028091093",
    "4️⃣": "5352566657216714037", "5️⃣": "5353086880835474989", "6️⃣": "5354859211975071385",
    "7️⃣": "5352859127309707652", "8️⃣": "5352957533600389988", "9️⃣": "5353060913463204207",
    "🔤": "5352727417842606016", "📣": "5352980533150259581", "📤": "5353001161878182134",
    "✨": "5352552689983067014", "🔹": "5352638632278660622", "🎙": "5355102594886833928",
    "💴": "5352985330628730418", "📅": "5352585194295564660", "📴": "5352974971167611327",
    "✏️": "5395444784611480792", "📱": "5337132498965010628", "🔗": "5420517437885943844",
    "❌": "5420130255174145507", "⚙️": "5420155432272438703", "🫂": "5420145051336485498",
    "➕": "5420323438508155202", "🗑": "5422557736330106570", "🎁": "5420396762189831222",
    "➤": "5420618897898381296", "🏢": "5420156334215565595", "💳": "5190899075968441286",
    "📝": "5192739271886282680", "🛡": "5190447043545438788", "🤝": "5192805934073685937",
    "💰": "5190576863226933563", "👀": "5190645917711114179", "🕹": "5193100774988617665",
    "🟢": "5192812028632274956", "🧪": "5190781475468915802", "🎨": "5190751148704833975",
    "📂": "5257969839313526622", "🌍": "5780471598922337683", "📌": "5318986077455795572",
    "📢": "5789428375261023681", "🆔": "5352862640592949843", "📈": "5352877703043258544",
    "🔔": "5352980533150259581", "🏦": "5348469219761626211", "🧾": "5192739271886282680",
    "👨‍⚖️": "5334763399299506604", "🤔": "5370919202796348364", "😮": "5391090636961099009",
    "♾": "5212980778442435830", "♾️": "5212980778442435830"
}

DEFAULT_CUSTOM_MESSAGES = {
    "start": {"text": f"{PEM['hi']} Welcome! Please choose an option from the menu below:", "buttons": []},
    "get_number": {"text": f"{PEM['pin']} Select a service:", "buttons": []},
    "select_country": {"text": f"📌 Select a country for {{service}}:", "buttons": []}, 
    "search_number": {"text": f"{PEM['num']} <b>Search Number</b>\n\nEnter 3 to 9 digits to search for a number (e.g., 880, 9227373):", "buttons": []},
    "traffic": {"text": f"{PEM['graph']} <b>Traffic Overview</b>\n\n{PEM['ok']} Available Numbers: {{avail}}\n{PEM['rocket']} Assigned Numbers: {{assigned}}", "buttons": []},
    "refer": {"text": f"➖➖➖➖➖➖➖\n« {PEM['gift']} REFER & EARN »\n➖➖➖➖➖➖➖\n{PEM['link']} YOUR LINK:\n<code>{{ref_link}}</code>\n➖➖➖➖➖➖➖\n{PEM['user']} TOTAL REFERS: <b>{{total_ref}}</b>\n➖➖➖➖➖➖➖\n{PEM['money']} PER REFER: <b>{{ref_reward}} ৳</b>\n➖➖➖➖➖➖➖", "buttons": []},
    "withdrawal": {"text": "➖➖➖➖➖➖➖\n《 😒 WITHDRAWAL 》\n➖➖➖➖➖➖➖\n👋 Total Otp: {total_otp}\n➖➖➖➖➖➖➖\n🫂 Total Reffer :{total_ref}\n➖➖➖➖➖➖➖\n📅 BALANCE: {bal}৳\n➖➖➖➖➖➖➖\n🔐 MINIMUM: {min_w} ৳\n➖➖➖➖➖➖➖\nSELECT METHOD:", "buttons": []},
    "support": {"text": f"{PEM['msg']} 𝑪𝒐𝒏𝒕𝒂𝒄𝒕 𝑼𝒔 𝑭𝒐𝒓 𝑨𝒏𝒚 𝑯𝒆𝒍𝒑", "buttons": []}
}

# ==========================================
# Database Mode (Firebase Only)
# ==========================================
print("✅ Running in Firebase Mode")

bot_settings = {
    "admins": [OWNER_ID],
    "panels": [], 
    "lb_otp_baseline": {},
    "fw_groups": [], 
    "otp_link": "https://t.me/range_channele",
    "withdraw_on": True,
    "tiktok_otp_money": True,
    "min_withdraw": 30.0,
    "otp_reward": 0.1,
    "country_prices": {},
    "refer_reward": 0.2,
    "cooldown": 10,
    "num_req": 3,
    "num_share": 1, 
    "support_link": "https://t.me/your_support",
    "w_methods": ["Bikash", "Nogot"],
    "w_group": "", 
    
    "fj_on": False,
    "fj_channels": [], 
    "nexa_keys": [], 
    "search_countries": [],
    "nexa_services": {},
    "voltx_services": {},
    "premium_flags": {
        "1": {"char": "🇺🇸", "iso": "US", "name": "United States", "id": "5913463998522592692"},
        "880": {"char": "🇧🇩", "iso": "BD", "name": "Bangladesh", "id": "5911365056594973179"},
        "91": {"char": "🇮🇳", "iso": "IN", "name": "India", "id": "5913754823643107921"},
        "92": {"char": "🇵🇰", "iso": "PK", "name": "Pakistan", "id": "5913705895375672082"},
        "44": {"char": "🇬🇧", "iso": "GB", "name": "United Kingdom", "id": "5913443365499703513"}
    },
    "premium_apps": {
        "FACEBOOK": {"char": "🚫", "id": "5334807341109908955", "name": "Facebook"},
        "WHATSAPP": {"char": "🚫", "id": "5334759662677957452", "name": "WhatsApp"}
    },
    "custom_messages": DEFAULT_CUSTOM_MESSAGES.copy()
}


number_batches = {}
used_numbers_list = []
nexa_assigned_numbers = {} 
voltx_assigned_numbers = {}  # 🌟 VoltX number tracking
NEXA_BASE_URL = "http://63.141.255.227"
total_uploaded_stats = 0
total_assigned_stats = 0
processed_otps = set()
processed_otps_order = deque()  # FIFO eviction — prevents duplicate OTP delivery after clear
recent_traffic = []
user_banned_cache = {}
otp_received_numbers = set()
number_otp_counts = {}   # "ইউজার_নাম্বার" -> এই নাম্বারে ওই ইউজার কয়টা OTP পেয়েছে (Programme n/99)
OTP_RECEIVED_CAP = 5000  # 🌟 Memory cap — prevents unbounded growth on long-running hosts
otp_received_order = deque()  # tracks insertion order so we can evict the oldest entries

def _track_processed_otp(uid):
    """Add a unique_id to processed_otps with FIFO eviction (no dangerous clear())."""
    global processed_otps, processed_otps_order
    processed_otps.add(uid)
    processed_otps_order.append(uid)
    while len(processed_otps_order) > 5000:
        oldest = processed_otps_order.popleft()
        processed_otps.discard(oldest)

def _track_otp_received(num):
    """Add a number to otp_received_numbers with a hard memory cap (FIFO eviction)."""
    global otp_received_numbers, otp_received_order
    if not num or num in otp_received_numbers:
        return
    otp_received_numbers.add(num)
    otp_received_order.append(num)
    while len(otp_received_order) > OTP_RECEIVED_CAP:
        oldest = otp_received_order.popleft()
        otp_received_numbers.discard(oldest)

panel_warmup_done = False
nexa_warmup_done = False

# Active HTTP sessions for Auto Captcha Panels
panel_sessions = {}

# 🌟 sAjaxSource (AJAX/DataTable) and Fallback HTML Parser Helper Function
def fetch_cpt_panel_cdrs(p, session, check_url):
    res = session.get(check_url, timeout=15)
    html_text = res.text
    
    # Check if session expired or redirected to login page
    if "login" in html_text.lower() or "signin" in html_text.lower() or any(x in html_text for x in ["Sign in to your account", "Please sign in", "Welcome back!"]):
        raise Exception("Session expired")
        
    soup = BeautifulSoup(html_text, 'html.parser')

    # Count columns from HTML table header (to set iColumns correctly)
    detected_col_count = 7
    for table in soup.find_all('table'):
        header_rows = table.find_all('tr')
        if header_rows:
            first_row_cols = header_rows[0].find_all(['th', 'td'])
            if len(first_row_cols) > detected_col_count:
                detected_col_count = len(first_row_cols)
                break

    s_ajax_source = ""
    for script in soup.find_all("script"):
        script_text = script.string or ""
        # Pattern 1: sAjaxSource (legacy DataTables)
        match = re.search(r'sAjaxSource"?\s*:\s*"([^"]+)"', script_text)
        if match:
            s_ajax_source = match.group(1)
            break
        # Pattern 2: ajax: "url" (DataTables 1.10+)
        match = re.search(r'["\']ajax["\']\s*:\s*["\']([^"\']+)["\']', script_text)
        if match:
            s_ajax_source = match.group(1)
            break
        # Pattern 3: ajax: { url: "..." }
        match = re.search(r'["\']?ajax["\']?\s*:\s*\{[^}]*["\']?url["\']?\s*:\s*["\']([^"\']+)["\']', script_text)
        if match:
            s_ajax_source = match.group(1)
            break
        # Pattern 4: url: "..." inside DataTable/dataTable call context
        if 'DataTable' in script_text or 'dataTable' in script_text:
            match = re.search(r'"url"\s*:\s*"([^"]+)"', script_text)
            if match:
                s_ajax_source = match.group(1)
                break
            
    results = []
    
    n_col_name = p.get("num_col_name", "number").lower()
    m_col_name = p.get("msg_col_name", "message").lower()
    n_idx = int(p.get("num_col_idx", 1)) - 1 if p.get("num_col_idx") else 1
    m_idx = int(p.get("msg_col_idx", 2)) - 1 if p.get("msg_col_idx") else 2
    try:
        cli_idx = int(p.get("cli_col_idx")) - 1 if p.get("cli_col_idx") else None
    except (ValueError, TypeError):
        cli_idx = None

    # 5.1 If sAjaxSource AJAX link is found
    if s_ajax_source:
        baseUrl = p.get("login_url", "").split("/client")[0].split("/login")[0].strip()
        if not baseUrl.startswith("http"):
            baseUrl = "http://" + baseUrl
            
        full_ajax_url = ""
        if s_ajax_source.startswith("http"):
            full_ajax_url = s_ajax_source
        elif s_ajax_source.startswith("/"):
            full_ajax_url = f"{baseUrl}{s_ajax_source}"
        else:
            last_slash_idx = check_url.rfind("/")
            if last_slash_idx > 0:
                current_dir = check_url[:last_slash_idx]
            else:
                current_dir = check_url.rstrip("/")
            full_ajax_url = f"{current_dir}/{s_ajax_source}"

        if "iDisplayLength" not in full_ajax_url:
            col_search = "&".join([f"sSearch_{i}=&bRegex_{i}=false&bSearchable_{i}=true&bSortable_{i}=true" for i in range(detected_col_count)])
            query_params = f"sEcho=1&iColumns={detected_col_count}&iDisplayStart=0&iDisplayLength=9999&sSearch=&bRegex=false&iSortingCols=1&iSortCol_0=0&sSortDir_0=desc&{col_search}"
            divider = "&" if "?" in full_ajax_url else "?"
            full_ajax_url += f"{divider}{query_params}"

        ajax_headers = {
            "Referer": check_url,
            "X-Requested-With": "XMLHttpRequest"
        }
        
        ajax_res = session.get(full_ajax_url, headers=ajax_headers, timeout=15)
        # Rate limit detection — wait and retry once
        rate_limit_phrases = ["too many times", "try again", "rate limit", "slow down", "429", "blocked"]
        if not ajax_res.text.strip():
            raise Exception("AJAX URL returned empty response. Check your Msg Link / check_url setting.")
        if any(ph in ajax_res.text.lower() for ph in rate_limit_phrases) and ajax_res.text.strip()[0] != '{':
            time.sleep(6)
            ajax_res = session.get(full_ajax_url, headers=ajax_headers, timeout=15)
        try:
            data_dict = ajax_res.json()
        except Exception:
            raise Exception(f"AJAX response is not valid JSON. Got: {ajax_res.text[:120]!r}")
        rows = data_dict.get("aaData", [])
        for row_val in rows:
            if not isinstance(row_val, list):
                continue
                
            if len(row_val) < max(n_idx, m_idx) + 1:
                continue
                
            num_val = row_val[n_idx] if (0 <= n_idx < len(row_val)) else row_val[2]
            msg_val = row_val[m_idx] if (0 <= m_idx < len(row_val)) else row_val[4]
            
            clean_num = re.sub(r'\D', '', str(num_val))
            if clean_num and 5 <= len(clean_num) <= 18:
                otp = extract_otp_or_link(msg_val)
                if len(msg_val) > 4:
                    svc_val = clean_client_name(row_val[cli_idx]) if (cli_idx is not None and 0 <= cli_idx < len(row_val)) else ""
                    results.append({"number": clean_num, "message": msg_val, "otp": otp, "service": svc_val})
                    
    else:
        # 5.2 Backup logic to read from direct HTML table
        tables = soup.find_all('table')
        for table in tables:
            rows = table.find_all('tr')
            if not rows: continue
            
            final_n_idx = n_idx
            final_m_idx = m_idx
            
            header_cells = rows[0].find_all(['th', 'td'])
            for i, cell in enumerate(header_cells):
                c_text = cell.get_text(strip=True).lower()
                if n_col_name in c_text: final_n_idx = i
                if m_col_name in c_text: final_m_idx = i

            for row in rows:
                cols = row.find_all(['td', 'th'])
                if all(c.name == 'th' for c in cols): continue
                
                if len(cols) > max(final_n_idx, final_m_idx):
                    num_text = cols[final_n_idx].get_text(separator=" ", strip=True)
                    msg_text = cols[final_m_idx].get_text(separator=" ", strip=True)
                    
                    clean_num = re.sub(r'\D', '', num_text)
                    if clean_num and 5 <= len(clean_num) <= 18:
                        otp = extract_otp_or_link(msg_text)
                        if len(msg_text) > 4:
                            svc_val = clean_client_name(cols[cli_idx].get_text(separator=" ", strip=True)) if (cli_idx is not None and 0 <= cli_idx < len(cols)) else ""
                            results.append({"number": clean_num, "message": msg_text, "otp": otp, "service": svc_val})
                            
    return results, html_text

# Track active number sessions to expire them automatically
user_active_sessions = {}

# ==========================================
# 🔐 Firebase key সুরক্ষা — Firebase-এর key-তে  .  $  #  [  ]  /  থাকলে পুরো লেখাটাই রিজেক্ট হয় (তখন সেই বারের সব সেটিংস, ইমোজি সহ, সেভ হয় না)।
# তাই সেভের সময় এই চিহ্নগুলো %XX কোডে বদলে লেখা হয়, লোডের সময় আবার আগের রূপে ফেরানো হয়।
# ==========================================
def _fb_enc_key(k):
    return re.sub(r"[%.$#\[\]/\x00-\x1f\x7f]", lambda mo: "%%%02X" % ord(mo.group(0)), str(k))

def _fb_dec_key(k):
    return re.sub(r"%(25|2E|2F|24|23|5B|5D|[01][0-9A-F]|7F)", lambda mo: chr(int(mo.group(1), 16)), str(k))

def _fb_enc(o):
    if isinstance(o, dict):
        return {_fb_enc_key(k): _fb_enc(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_fb_enc(v) for v in o]
    return o

def _fb_dec(o):
    if isinstance(o, dict):
        return {_fb_dec_key(k): _fb_dec(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_fb_dec(v) for v in o]
    return o

def load_db():
    """Load bot state from Firebase only."""
    global bot_settings, number_batches, used_numbers_list
    global total_uploaded_stats, total_assigned_stats, recent_traffic
    global nexa_assigned_numbers, voltx_assigned_numbers
    global otp_received_numbers, otp_received_order, number_otp_counts
    if not FIREBASE_ENABLED:
        raise RuntimeError("Firebase is not connected. Set FIREBASE_CREDENTIALS and FIREBASE_URL.")
    try:
        data = firebase_db.reference("/bot_data").get() or {}
        saved_settings = _fb_dec(data.get("bot_settings", {}))
        for key, val in saved_settings.items():
            if key == "custom_messages" and isinstance(val, dict):
                bot_settings["custom_messages"].update(val)
            else:
                bot_settings[key] = val
        for m_key, m_val in DEFAULT_CUSTOM_MESSAGES.items():
            if m_key not in bot_settings["custom_messages"]:
                bot_settings["custom_messages"][m_key] = m_val
        number_batches = data.get("number_batches") or {}
        # Firebase খালি লিস্ট (numbers: []) বা খালি used_by সেভ করে না — লোড হলে চাবি হারিয়ে যায় (KeyError: 'numbers'/'used_by')। তাই এখানে ঠিক করে নিচ্ছি।
        if isinstance(number_batches, list):
            number_batches = {str(i): b for i, b in enumerate(number_batches) if b}
        for _bk in list(number_batches.keys()):
            _b = number_batches[_bk]
            if not isinstance(_b, dict):
                number_batches.pop(_bk, None); continue
            _nums = _b.get("numbers") or []
            if isinstance(_nums, dict): _nums = list(_nums.values())
            _fixed = []
            for _n in _nums:
                if isinstance(_n, dict):
                    _n.setdefault("shares", 0)
                    _ub = _n.get("used_by") or []
                    _n["used_by"] = list(_ub.values()) if isinstance(_ub, dict) else list(_ub)
                    if "num" in _n: _fixed.append(_n)
                elif _n:
                    _fixed.append({"num": str(_n), "shares": 0, "used_by": []})
            _b["numbers"] = _fixed
            _b.setdefault("service", "Unknown"); _b.setdefault("country", ""); _b.setdefault("price", 0.0); _b.setdefault("filename", str(_bk))
        # used_numbers_list বিশাল হয়ে গেলে Firebase একসাথে লিখতে দেয় না — তাই ১০ হাজার করে টুকরোয় (used_chunks/c0, c1...) রাখা হয়।
        # পুরোনো একক তালিকা (used_numbers_list) থাকলে সেটাও আগে বসিয়ে মিলিয়ে নেওয়া হয় (কিছু হারায় না, ডুপ্লিকেট বাদ)।
        _legacy_used = data.get("used_numbers_list") or []
        if isinstance(_legacy_used, dict):
            _legacy_used = list(_legacy_used.values())
        _ch = data.get("used_chunks") or {}
        if isinstance(_ch, list):
            _ch_items = [(i, c) for i, c in enumerate(_ch) if c]
        else:
            _ch_items = sorted(((int(k[1:]), v) for k, v in _ch.items() if str(k)[1:].isdigit() and v), key=lambda x: x[0])
        used_numbers_list, _seen_u = [], set()
        for _src in [_legacy_used] + [(c if isinstance(c, list) else list(c.values())) for _, c in _ch_items]:
            for _x in _src:
                _x = str(_x)
                if _x not in _seen_u:
                    _seen_u.add(_x)
                    used_numbers_list.append(_x)
        total_uploaded_stats = data.get("total_uploaded_stats") or 0
        total_assigned_stats = data.get("total_assigned_stats") or 0
        recent_traffic = data.get("recent_traffic") or []
        nexa_assigned_numbers = data.get("nexa_assigned_numbers") or {}
        voltx_assigned_numbers = data.get("voltx_assigned_numbers") or {}
        number_otp_counts = dict(data.get("number_otp_counts") or {})
        loaded_otp_nums = data.get("otp_received_numbers") or []
        loaded_otp_nums = loaded_otp_nums[-OTP_RECEIVED_CAP:]
        otp_received_numbers = set(loaded_otp_nums)
        otp_received_order = deque(loaded_otp_nums)
        migrated = False
        new_fj = []
        for entry in bot_settings.get("fj_channels", []):
            if isinstance(entry, str):
                new_fj.append({"chat_id": entry, "type": "channel", "title": entry, "invite_link": "", "is_private": False})
                migrated = True
            else:
                new_fj.append(entry)
        if migrated:
            bot_settings["fj_channels"] = new_fj
        inr_migrated = False
        # 🌟 Withdraw method: UPI/Paytm (বা পুরনো bkash/nagad) বাদ, Bikash + Nogot যোগ (একবারই)
        _old_wm = [str(m) for m in bot_settings.get("w_methods", [])]
        _wm = [m for m in _old_wm if m.strip().lower() not in ("upi", "paytm", "bkash", "nagad")]
        for _need in ("Bikash", "Nogot"):
            if _need.lower() not in [m.strip().lower() for m in _wm]:
                if not bot_settings.get("wm_bdt_migrated"):
                    _wm.append(_need)
        if not bot_settings.get("wm_bdt_migrated") or _wm != _old_wm:
            bot_settings["w_methods"] = _wm
            bot_settings["wm_bdt_migrated"] = True
            inr_migrated = True
        # 🌟 সেভ করা মেসেজ টেক্সটে ৳ থাকলে ৳ করে দিচ্ছি (বাকি টেক্সট অপরিবর্তিত)
        cm = bot_settings.get("custom_messages", {})
        for m_key, m_val in cm.items():
            if isinstance(m_val, dict) and isinstance(m_val.get("text"), str) and "\u20b9" in m_val["text"]:
                m_val["text"] = m_val["text"].replace("\u20b9", "\u09f3")
                inr_migrated = True
        cli_migrated = False
        for _p in bot_settings.get("panels", []):
            if isinstance(_p, dict) and _p.get("type") == "Auto Captcha Panel" and not _p.get("cli_col_idx"):
                _p["cli_col_idx"] = 4
                cli_migrated = True
        if cli_migrated:
            migrated = True
        # 🌟 Linebet এর প্রিমিয়াম ইমুজি একবার জোর করে সেট (এরপর অ্যাডমিন প্যানেল থেকে বদলালে সেটাই থাকবে, রিস্টার্টে আর ওভাররাইট হবে না)
        if not bot_settings.get("linebet_emoji_v1"):
            bot_settings.setdefault("premium_apps", {})["LINEBET"] = {"char": "👈", "id": "6224136214451069617", "name": "Linebet"}
            bot_settings["linebet_emoji_v1"] = True
            migrated = True
        print("✅ Firebase bot data loaded!", flush=True)
        if migrated or inr_migrated:
            save_firebase_db()
    except Exception as e:
        raise RuntimeError(f"Firebase DB load failed: {e}") from e


_firebase_save_lock = threading.RLock()

_FB_LAST_SIG = {}
_USED_CHUNK = 10000   # একবারে এর বেশি এন্ট্রি লিখলে Firebase "exceeds the maximum size" দেয়

def save_firebase_db():
    """Save bot state to Firebase only. No local JSON fallback. (আসল ব্লকিং লজিক — ব্যাকগ্রাউন্ড থ্রেড থেকে কল হয়)"""
    if not FIREBASE_ENABLED:
        raise RuntimeError("Firebase is not connected; local saving is disabled.")
    if _FB_WRITES_BLOCKED:
        return
    with _firebase_save_lock:
        def _fb_snapshot():
            _bs0 = _fb_enc(dict(bot_settings))
            _d0 = {
                "bot_settings": _bs0,
                "number_batches": number_batches,
                "total_uploaded_stats": total_uploaded_stats,
                "total_assigned_stats": total_assigned_stats,
                "recent_traffic": recent_traffic,
                "nexa_assigned_numbers": nexa_assigned_numbers,
                "voltx_assigned_numbers": voltx_assigned_numbers,
                "otp_received_numbers": list(otp_received_numbers) if otp_received_numbers else [],
                "number_otp_counts": dict(number_otp_counts)
            }
            # JSON-এ না যাওয়া মান (সেট/তারিখ) স্ট্রিং হয়ে যায়; এতে একটা স্থির কপিও পাওয়া যায়
            return json.loads(json.dumps(_d0, default=str))
        # অন্য থ্রেড একই সময়ে ডাটা বদলালে "dictionary changed size during iteration" আসে — অল্প অপেক্ষা করে আবার চেষ্টা
        firebase_data = None
        for _try in range(10):
            try:
                firebase_data = _fb_snapshot()
                break
            except RuntimeError:
                time.sleep(0.2)
        if firebase_data is None:
            raise RuntimeError("ডাটা বারবার বদলাচ্ছিল, কপি নেওয়া যায়নি (আবার চেষ্টা হবে)")
        # প্রতিটা key আলাদা আলাদা লেখা হয় — একসাথে পুরোটা পাঠালে সাইজ লিমিট পার হয়ে যেত
        _failed = []
        for _k, _v in firebase_data.items():
            # যে অংশ আগের সেভের পর বদলায়নি সেটা আবার পাঠানো হয় না — নেটওয়ার্ক চাপ কমে
            try:
                _sig = hash(json.dumps(_v, sort_keys=True, default=str))
            except Exception:
                _sig = None
            if _sig is not None and _FB_LAST_SIG.get(_k) == _sig:
                continue
            try:
                firebase_db.reference("/bot_data/" + _k).set(_v)
                if _sig is not None:
                    _FB_LAST_SIG[_k] = _sig
            except Exception as _e:
                try:
                    _sz = len(json.dumps(_v, ensure_ascii=False)) // 1024
                except Exception:
                    _sz = -1
                print(f"⚠️ Firebase save failed for '{_k}' (~{_sz} KB): {_e}", flush=True)
                _failed.append(_k)
        # 🌟 used_numbers_list: ১০ হাজার করে টুকরো; বদলানো টুকরোটাই শুধু আবার পাঠানো হয়
        try:
            for _t in range(10):
                try:
                    _ul = [str(x) for x in list(used_numbers_list) if x is not None]
                    break
                except RuntimeError:
                    time.sleep(0.2)
            else:
                raise RuntimeError("used_numbers_list কপি নেওয়া যায়নি")
            _nch = max(1, (len(_ul) + _USED_CHUNK - 1) // _USED_CHUNK)
            for _ci in range(_nch):
                _chunk = _ul[_ci * _USED_CHUNK:(_ci + 1) * _USED_CHUNK]
                _ck = "used_chunks/c%d" % _ci
                _csig = hash((len(_chunk), _chunk[0] if _chunk else "", _chunk[-1] if _chunk else "", hash(tuple(_chunk)) if _ci == _nch - 1 else 0))
                if _FB_LAST_SIG.get(_ck) == _csig:
                    continue
                try:
                    firebase_db.reference("/bot_data/" + _ck).set(_chunk)
                    _FB_LAST_SIG[_ck] = _csig
                except Exception as _e:
                    print(f"⚠️ Firebase save failed for '{_ck}' ({len(_chunk)} items): {_e}", flush=True)
                    _failed.append(_ck)
        except Exception as _e:
            print(f"⚠️ used_numbers chunk save error: {_e}", flush=True)
            _failed.append("used_chunks")
        if _failed:
            raise RuntimeError("Firebase save incomplete: " + ", ".join(_failed))


# ==========================================
# 🌟 Non-blocking / Debounced Firebase Save System
# ------------------------------------------
# আগে প্রতিটা save_db() কল সাথে সাথে পুরো ডাটাবেজ Firebase এ পাঠাতো (ব্লকিং) —
# ডাটা বাড়ার সাথে সাথে এটা ধীরে ধীরে স্লো হয়ে যাচ্ছিল কারণ প্রতিবার পুরো জিনিস আবার আপলোড হতো।
# এখন save_db() শুধু একটা ফ্ল্যাগ সেট করে সাথে সাথেই রিটার্ন করে (ইউজারের রেসপন্স আটকায় না),
# আর একটা আলাদা ব্যাকগ্রাউন্ড থ্রেড অল্প কিছুক্ষণ (debounce) অপেক্ষা করে একসাথে অনেকগুলো
# পরিবর্তন থাকলে সবগুলোকে একটা মাত্র Firebase রাইটে পাঠিয়ে দেয়।
# ==========================================
_db_dirty_event = threading.Event()
_db_seq = 0            # প্রতিবার save_db() কল হলে বাড়ে
_db_saved_seq = 0      # যে সংখ্যা পর্যন্ত Firebase-এ সফলভাবে সেভ হয়েছে
_db_last_alert = 0.0
_db_fail_streak = 0    # পরপর কতবার সেভ ব্যর্থ হয়েছে

def _db_alert_owner(err):
    """সেভ ব্যর্থ হলে মালিককে জানায় (৩০ মিনিটে একবার) — যাতে চুপচাপ ডাটা হারানো না যায়।"""
    global _db_last_alert
    try:
        if time.time() - _db_last_alert < 1800:
            return
        _db_last_alert = time.time()
        api_call("sendMessage", {"chat_id": OWNER_ID, "text": f"⚠️ Firebase সেভ ব্যর্থ হয়েছে:\n{str(err)[:300]}\n\nবট রিস্টার্ট দিলে সাম্প্রতিক পরিবর্তন (যেমন ইমোজি) হারাতে পারে। বট নিজে ৩০ সেকেন্ড পরপর আবার চেষ্টা করছে।"})
    except Exception:
        pass

def _db_autosave_worker():
    global _db_saved_seq, _db_fail_streak
    while True:
        _db_dirty_event.wait()          # কোনো পরিবর্তন না হওয়া পর্যন্ত থ্রেড ঘুমিয়ে থাকে (CPU খরচ হয় না)
        _db_dirty_event.clear()
        time.sleep(1.5)                 # debounce window — এই সময়ে যত পরিবর্তন হবে সব একসাথে ধরা হবে
        _seq_now = _db_seq
        try:
            save_firebase_db()
            _db_saved_seq = max(_db_saved_seq, _seq_now)
            _db_fail_streak = 0
        except Exception as e:
            _db_fail_streak += 1
            print(f"⚠️ Background Firebase save failed ({_db_fail_streak}): {e}", flush=True)
            # ছোটখাটো সাময়িক সমস্যায় মেসেজ নয় — পরপর ৪ বার ব্যর্থ হলে তবেই মালিককে জানানো হয়
            if _db_fail_streak >= 4:
                _db_alert_owner(e)
            threading.Timer(5 if _db_fail_streak < 4 else 30, _db_dirty_event.set).start()

def save_db():
    """এখন থেকে non-blocking — সাথে সাথে রিটার্ন করে, আসল সেভ ব্যাকগ্রাউন্ডে হয়।"""
    global _db_seq
    _db_seq += 1
    _db_dirty_event.set()


load_db()
print("✅ Firebase-only database mode enabled!", flush=True)

# 🌟 বাগ ফিক্স: Withdrawal মেসেজ টেমপ্লেটে {total_otp}/{total_ref}/{bal}/{min_w} প্লেসহোল্ডার না থাকলে
# (যেমন কোনোভাবে ভুলে লিটারেল সংখ্যা দিয়ে ওভাররাইট হয়ে গেলে), সব ইউজারকে একই সংখ্যা দেখানো হতো —
# এখানে স্টার্টআপে চেক করে দরকার হলে অটোমেটিক ডিফল্ট টেমপ্লেটে ঠিক করে দেওয়া হচ্ছে।
_wd_msg = bot_settings.get("custom_messages", {}).get("withdrawal", {})
_wd_text = _wd_msg.get("text", "")
_required_placeholders = ["{total_otp}", "{total_ref}", "{bal}", "{min_w}"]
if not all(ph in _wd_text for ph in _required_placeholders):
    print(f"⚠️ Withdrawal message template placeholder ভাঙা পাওয়া গেছে (সবার জন্য একই সংখ্যা দেখানোর কারণ) — ডিফল্টে রিসেট করা হলো। আগের ভাঙা টেক্সট ছিল: {_wd_text!r}", flush=True)
    bot_settings.setdefault("custom_messages", {})["withdrawal"] = {
        "text": "➖➖➖➖➖➖➖\n《 😒 WITHDRAWAL 》\n➖➖➖➖➖➖➖\n👋 Total Otp: {total_otp}\n➖➖➖➖➖➖➖\n🫂 Total Reffer :{total_ref}\n➖➖➖➖➖➖➖\n📅 BALANCE: {bal}৳\n➖➖➖➖➖➖➖\n🔐 MINIMUM: {min_w} ৳\n➖➖➖➖➖➖➖\nSELECT METHOD:",
        "buttons": _wd_msg.get("buttons", [])
    }
    save_db()

threading.Thread(target=_db_autosave_worker, daemon=True).start()

# 🌟 বট বন্ধ হওয়ার আগে (রিস্টার্ট/রিডিপ্লয়ের সময়) যদি কোনো পরিবর্তন এখনো Firebase এ সেভ হতে বাকি থাকে,
# সেটা জোর করে সাথে সাথে সেভ করিয়ে নেওয়া হবে — যাতে debounce এর মাঝে বন্ধ হয়ে গেলে কোনো পরিবর্তন হারিয়ে না যায়।
def _graceful_shutdown(signum, frame):
    print("🛑 Shutdown signal received — flushing pending Firebase changes...", flush=True)
    try:
        if _db_dirty_event.is_set() or _db_seq > _db_saved_seq:
            save_firebase_db()
            print("✅ Pending changes flushed to Firebase before exit.", flush=True)
    except Exception as e:
        print(f"⚠️ Failed to flush pending changes on shutdown: {e}", flush=True)
    _release_instance_lock()
    sys.exit(0)

signal.signal(signal.SIGTERM, _graceful_shutdown)
signal.signal(signal.SIGINT, _graceful_shutdown)

user_states = {}
temp_data = {}
user_cooldowns = {}
pending_withdrawals = {}

# ==========================================
# Telegram API & Helpers
# ==========================================
tg_session = requests.Session() # 🌟 Keep-Alive Connection (Makes bot 10x faster)
# 🌟 স্পিড ফিক্স: requests এর ডিফল্ট কানেকশন পুল মাত্র ১০টা। বটে একসাথে অনেক থ্রেড (৫০০ পর্যন্ত) Telegram কল করে,
# তাই ১০ এর বেশি হলেই বাড়তি কানেকশন প্রতিবার নতুন করে খুলে (TLS handshake সহ) ফেলে দেওয়া হতো — ধীর হতো।
# এখন পুল বড় করা হয়েছে, কানেকশন ঠিকমতো রিইউজ হবে।
from requests.adapters import HTTPAdapter
_tg_adapter = HTTPAdapter(pool_connections=20, pool_maxsize=200, max_retries=0)
tg_session.mount("https://", _tg_adapter)
tg_session.mount("http://", _tg_adapter)

# 🌟 VoltX/Nexa থেকে নাম্বার আনার সময়ও কানেকশন রিইউজ (প্রতিবার নতুন TLS handshake না করে) — GET NUMBER এ সময় বাঁচে
ext_session = requests.Session()
_ext_adapter = HTTPAdapter(pool_connections=10, pool_maxsize=100, max_retries=0)
ext_session.mount("https://", _ext_adapter)
ext_session.mount("http://", _ext_adapter)

# 🌟 OTP গ্রুপে পাঠানো ব্যাকগ্রাউন্ডে — একটা গ্রুপ আটকে গেলেও ইউজারের ইনবক্সে OTP দেরি হয় না
_fwd_executor = ThreadPoolExecutor(max_workers=8)

def _tg_download_text(file_id, chat_id=None):
    """Telegram থেকে TXT ফাইল নামায় — নেটওয়ার্ক টাইমআউটে ৩ বার চেষ্টা করে, ব্যর্থ হলে None দেয়।"""
    last = None
    for _i in range(3):
        try:
            fi = requests.get(f"{BASE_URL}/getFile?file_id={file_id}", timeout=(10, 30)).json()
            fp = fi["result"]["file_path"]
            return requests.get(f"{FILE_URL}{fp}", timeout=(10, 40)).text
        except Exception as e:
            last = e
            time.sleep(1.5)
    print(f"⚠️ TXT download failed: {last}", flush=True)
    return None

def api_call(method, payload=None, timeout=15):
    url = f"{BASE_URL}/{method}"
    try:
        # 🌟 Added timeout to prevent hanging! (caller can pass a longer
        # timeout for long-polling calls like getUpdates so our own HTTP
        # client doesn't cut the connection before Telegram responds)
        res = tg_session.post(url, json=payload, timeout=timeout)
        return res.json()
    except Exception as e:
        return {}

_UNICODE_BOLD_MAP = {}
for _c in range(26):
    _UNICODE_BOLD_MAP[chr(ord('A') + _c)] = chr(0x1D5D4 + _c)  # Mathematical Sans-Serif Bold Capital
    _UNICODE_BOLD_MAP[chr(ord('a') + _c)] = chr(0x1D5EE + _c)  # Mathematical Sans-Serif Bold Small
for _c in range(10):
    _UNICODE_BOLD_MAP[chr(ord('0') + _c)] = chr(0x1D7EC + _c)  # Mathematical Sans-Serif Bold Digit

def to_unicode_bold(text):
    """A-Z/a-z/0-9 কে Unicode Mathematical Sans-Serif Bold ক্যারেক্টারে বদলে দেয় (𝗔𝗟𝗜𝗣𝗔𝗬 স্টাইল) —
    এটা আসল টেক্সট ক্যারেক্টার (HTML/Markdown ফরম্যাটিং না), তাই বাটনের প্লেইন-টেক্সট লেবেলেও Bold এর মতো
    দেখাবে (যেখানে আসল HTML <b> ট্যাগ Telegram বাটনে কাজ করে না)। বড়-ছোট হাতের (case) অপরিবর্তিত থাকে।"""
    return "".join(_UNICODE_BOLD_MAP.get(ch, ch) for ch in text)

def _uppercase_buttons(reply_markup):
    """বাটনের লেখা Bold-দেখতে (Unicode bold characters) করে দেয় — বড়-ছোট হাতের (case) যেমন ছিল তেমনই থাকবে।
    এটা দুই ধরনের কীবোর্ডই হ্যান্ডেল করে — "inline_keyboard" (ইনলাইন বাটন) আর "keyboard" (নিচের মেনু বাটন)।"""
    if not reply_markup:
        return reply_markup
    for key in ("inline_keyboard", "keyboard"):
        if key in reply_markup:
            for row in reply_markup[key]:
                for btn in row:
                    if isinstance(btn, dict) and btn.pop("_raw", False):
                        continue  # এই বাটনের লেখা যেমন দেওয়া হয়েছে তেমনই থাকবে (bold হবে না)
                    if isinstance(btn, dict) and isinstance(btn.get("text"), str):
                        _lbl = btn["text"].strip().lower()
                        if _lbl == "close":
                            btn["icon_custom_emoji_id"] = "5420130255174145507"   # ❌ (সব Close বাটন)
                        elif _lbl == "cancel":
                            btn["icon_custom_emoji_id"] = "6113891550788324241"   # ❌
                        elif _lbl == "back":
                            btn["icon_custom_emoji_id"] = "5390885122775985914"   # 👈
                    if isinstance(btn, dict) and "text" in btn and isinstance(btn["text"], str):
                        btn["text"] = to_unicode_bold(btn["text"])
                    elif isinstance(btn, str):
                        pass  # plain string বাটন খুব কমই ব্যবহার হয়
    return reply_markup

def send_message(chat_id, text, reply_markup=None, parse_mode="HTML"):
    reply_markup = _uppercase_buttons(reply_markup)
    payload = {"chat_id": chat_id, "text": text, "parse_mode": parse_mode, "disable_web_page_preview": True}
    if reply_markup: payload["reply_markup"] = reply_markup
    return api_call("sendMessage", payload)

def send_photo(chat_id, photo_url_or_file_id, caption="", reply_markup=None, parse_mode="HTML"):
    reply_markup = _uppercase_buttons(reply_markup)
    payload = {"chat_id": chat_id, "photo": photo_url_or_file_id, "caption": caption, "parse_mode": parse_mode}
    if reply_markup: payload["reply_markup"] = reply_markup
    return api_call("sendPhoto", payload)

def edit_message(chat_id, message_id, text, reply_markup=None, parse_mode="HTML"):
    reply_markup = _uppercase_buttons(reply_markup)
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": parse_mode, "disable_web_page_preview": True}
    if reply_markup: payload["reply_markup"] = reply_markup
    return api_call("editMessageText", payload)

def delete_message(chat_id, message_id):
    return api_call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})

def answer_callback(callback_id, text="", show_alert=False):
    api_call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text, "show_alert": show_alert})

def send_document(chat_id, filename, text_content):
    url = f"{BASE_URL}/sendDocument"
    files = {'document': (filename, text_content)}
    data = {'chat_id': chat_id}
    try: requests.post(url, data=data, files=files, timeout=20)
    except Exception as e:
        print(f"⚠️ send_document failed: {e}")

def generate_emoji_txt(mode):
    """Admin Panel "Download Flags / Apps" — প্রিমিয়াম ফ্ল্যাগ/অ্যাপের তালিকা .txt হিসেবে। এই ফাইলই আবার Upload করা যায় (একই ফরম্যাট)।
    ফ্ল্যাগ: 🇧🇩 Bangladesh (880) (BD) {"emoji": "🇧🇩", "id": "..."}   অ্যাপ: 🚫 Facebook {"emoji": "🚫", "id": "..."}"""
    lines = []
    try:
        if mode == "flags":
            for key, d in list(bot_settings.get("premium_flags", {}).items()):
                if not isinstance(d, dict) or not d.get("id") or not d.get("char"):
                    continue
                code = "".join(ch for ch in str(key).split("_")[0] if ch.isdigit())
                iso = str(d.get("iso", "")).strip()
                if not code or not iso:
                    continue
                name = str(d.get("name", "") or iso).replace("(", "").replace(")", "").strip()
                lines.append(f'{d["char"]} {name} ({code}) ({iso}) ' + json.dumps({"emoji": d["char"], "id": str(d["id"])}, ensure_ascii=False))
        else:
            for key, d in list(bot_settings.get("premium_apps", {}).items()):
                if not isinstance(d, dict) or not d.get("id") or not d.get("char"):
                    continue
                name = str(d.get("name") or key).strip()
                lines.append(f'{d["char"]} {name} ' + json.dumps({"emoji": d["char"], "id": str(d["id"])}, ensure_ascii=False))
    except Exception as e:
        print(f"⚠️ generate_emoji_txt failed: {e}", flush=True)
        return ""
    return "\n".join(lines)

# ==========================================
# 🌟 User & Withdrawal Database — Firebase only
# ==========================================
local_users_db = {}
local_withdrawals_db = {}

def _load_firebase_users_db():
    global local_users_db, local_withdrawals_db
    if not FIREBASE_ENABLED:
        raise RuntimeError("Firebase is not connected.")
    try:
        local_users_db = firebase_db.reference("/users_db").get() or {}
        local_withdrawals_db = firebase_db.reference("/withdrawals_db").get() or {}
        print(f"✅ Users DB loaded from Firebase! ({len(local_users_db)} users)", flush=True)
        print(f"✅ Withdrawals DB loaded from Firebase! ({len(local_withdrawals_db)} records)", flush=True)
    except Exception as e:
        raise RuntimeError(f"Firebase users/withdrawals load failed: {e}") from e

# 🌟 প্রতিটা ইউজারের ডাটা আলাদাভাবে Firebase এ পাঠানোর জন্য একটা ছোট থ্রেড-পুল (এতে একজনের ব্যালেন্স বদলালে
# আর সবার ডাটা আবার পাঠাতে হয় না, শুধু সেই একজনেরটাই যায় — এবং ব্যাকগ্রাউন্ডে হয় বলে ইউজারকে অপেক্ষা করতে হয় না)
_user_save_executor = ThreadPoolExecutor(max_workers=8)

def _save_firebase_user(uid):
    try:
        firebase_db.reference(f"/users_db/{uid}").set(local_users_db.get(uid, {}))
    except Exception as e:
        print(f"⚠️ Firebase single-user save failed [{uid}]: {e}", flush=True)

def _save_firebase_users_db(uid=None):
    if not FIREBASE_ENABLED:
        raise RuntimeError("Firebase is not connected; local saving is disabled.")
    if uid:
        # 🌟 শুধু এই একজন ইউজারের এন্ট্রি আপডেট হবে, ব্যাকগ্রাউন্ডে (non-blocking)
        _user_save_executor.submit(_save_firebase_user, str(uid))
    else:
        # সম্পূর্ণ ইউজার-ডাটাবেজ পাঠানো — শুধু বাল্ক/মাইগ্রেশন পরিস্থিতিতে ব্যবহার হয়, সাধারণ ব্যবহারে না
        firebase_db.reference("/users_db").set(local_users_db)

def _save_firebase_withdrawal(req_id):
    try:
        firebase_db.reference(f"/withdrawals_db/{req_id}").set(local_withdrawals_db.get(req_id, {}))
    except Exception as e:
        print(f"⚠️ Firebase single-withdrawal save failed [{req_id}]: {e}", flush=True)

def _save_firebase_withdrawals_db(req_id=None):
    if not FIREBASE_ENABLED:
        raise RuntimeError("Firebase is not connected; local saving is disabled.")
    if req_id:
        _user_save_executor.submit(_save_firebase_withdrawal, str(req_id))
    else:
        firebase_db.reference("/withdrawals_db").set(local_withdrawals_db)

_load_firebase_users_db()

def _get_local_user(user_id):
    uid = str(user_id)
    if uid not in local_users_db:
        local_users_db[uid] = {"user_id": int(user_id), "balance": 0.0, "total_refers": 0, "total_otps": 0, "banned": False, "verified": False}
        register_user_local(uid)
        _save_firebase_users_db(uid)
    return local_users_db[uid]

def _update_local_user(user_id, updates):
    uid = str(user_id)
    if uid not in local_users_db:
        _get_local_user(user_id)
    local_users_db[uid].update(updates)
    register_user_local(uid)
    _save_firebase_users_db(uid)

def _bd_now():
    return datetime.now(timezone(timedelta(hours=6)))

def _bd_day_key():
    """বাংলাদেশ সময়ে সকাল ৬টায় দিন বদলায় — ৬টার আগে পর্যন্ত আগের দিনের তারিখ ধরা হয়।"""
    return (_bd_now() - timedelta(hours=6)).strftime("%Y-%m-%d")

def _bd_week_key():
    """সপ্তাহ শুরু সোমবার সকাল ৬টায় (বাংলাদেশ সময়) — সেই সোমবারের তারিখই সপ্তাহের key।"""
    s = _bd_now() - timedelta(hours=6)
    return (s.date() - timedelta(days=s.weekday())).strftime("%Y-%m-%d")

_MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July",
              "August", "September", "October", "November", "December"]

def _increment_local_user(user_id, field, amount):
    uid = str(user_id)
    if uid not in local_users_db:
        _get_local_user(user_id)
    local_users_db[uid][field] = local_users_db[uid].get(field, 0) + amount
    if field == "total_otps":
        # আজকের (বাংলাদেশ সময় সকাল ৬টা থেকে ৬টা) OTP সংখ্যা — নতুন দিনে নিজে থেকে ০ থেকে শুরু
        _dk = _bd_day_key()
        if local_users_db[uid].get("day_key") != _dk:
            local_users_db[uid]["day_key"] = _dk
            local_users_db[uid]["day_otps"] = 0
        local_users_db[uid]["day_otps"] = int(local_users_db[uid].get("day_otps", 0) or 0) + amount
        _wk = _bd_week_key()
        if local_users_db[uid].get("week_key") != _wk:
            local_users_db[uid]["week_key"] = _wk
            local_users_db[uid]["week_otps"] = 0
        local_users_db[uid]["week_otps"] = int(local_users_db[uid].get("week_otps", 0) or 0) + amount
    register_user_local(uid)
    _save_firebase_users_db(uid)

def _local_user_exists(user_id):
    return str(user_id) in local_users_db

def _save_local_withdrawal(req_id, data):
    local_withdrawals_db[req_id] = data
    local_withdrawals_db[req_id]["timestamp"] = time.time()
    _save_firebase_withdrawals_db(req_id)

def _update_local_withdrawal(req_id, updates):
    if req_id in local_withdrawals_db:
        local_withdrawals_db[req_id].update(updates)
        _save_firebase_withdrawals_db(req_id)

# 🌟 User list is rebuilt from Firebase users_db and kept in memory for broadcasts.
all_known_users = set()


def sync_users_list():
    global all_known_users
    all_known_users = set(str(uid) for uid in local_users_db.keys())
    print(f"✅ User list synced from Firebase ({len(all_known_users)} users)", flush=True)


def register_user_local(uid):
    all_known_users.add(str(uid))

sync_users_list()


def broadcast_copymessage(from_chat_id, msg_id):
    success = 0
    failed = 0
    users = list(all_known_users)
    
    # 🌟 Dedicated Connection Pool for Broadcast (Fixes Port Exhaustion & Network Lag)
    b_session = requests.Session()
    url = f"{BASE_URL}/copyMessage"
    
    for user_id in users:
        payload = {"chat_id": user_id, "from_chat_id": from_chat_id, "message_id": msg_id}
        try:
            res = b_session.post(url, json=payload, timeout=5).json()
            if res.get("ok"): success += 1
            else: failed += 1
        except:
            failed += 1
        time.sleep(0.035) # Safe speed (28 msgs/sec) to prevent Telegram Ban
        
    send_message(from_chat_id, render_body_text(f"📢 <b>Broadcast Completed!</b>\n✅ Success: {success}\n❌ Failed: {failed}\n👥 Total Sent: {len(users)}"))

# 🌟 নাম্বার এড করার পর "Add number broadcast" — অ্যাডমিন Yes চাপলে তবেই সব ইউজারের কাছে NEW NUMBERS ADD মেসেজ যাবে।
# টোকেন → {txt, kb} মেমরিতে রাখা হয় (বট রিস্টার্ট হলে পুরনো প্রম্পটের বাটন আর কাজ করবে না, তখন নতুন করে আপলোড করতে হবে)।
pending_num_broadcasts = {}

def broadcast_new_numbers(admin_chat_id, txt, kb):
    success = 0
    failed = 0
    users = [u for u in list(all_known_users) if str(u) != str(admin_chat_id)]  # অ্যাডমিন প্রিভিউ আগেই দেখেছে, তাই তাকে আবার না
    b_session = requests.Session()
    url = f"{BASE_URL}/sendMessage"
    markup = _uppercase_buttons(json.loads(json.dumps(kb)))
    for user_id in users:
        payload = {"chat_id": user_id, "text": txt, "parse_mode": "HTML", "disable_web_page_preview": True, "reply_markup": markup}
        try:
            res = b_session.post(url, json=payload, timeout=5).json()
            if res.get("ok"): success += 1
            else: failed += 1
        except:
            failed += 1
        time.sleep(0.035)  # Telegram ban এড়াতে নিরাপদ গতি (~28 msg/sec)
    send_message(admin_chat_id, render_body_text(f"📢 <b>Broadcast Completed!</b>\n✅ Success: {success}\n❌ Failed: {failed}\n👥 Total Sent: {len(users)}"))

def render_body_text(text):
    if not text: return str(text)
    parts = re.split(r'(<tg-emoji.*?</tg-emoji>)', str(text))
    for i in range(len(parts)):
        if not parts[i].startswith('<tg-emoji'):
            for normal_emj, prem_id in GLOBAL_BODY_EMOJIS.items():
                if normal_emj in parts[i]:
                    parts[i] = parts[i].replace(normal_emj, f'<tg-emoji emoji-id="{prem_id}">{normal_emj}</tg-emoji>')
    joined = "".join(parts)
    return _bold_and_upper(joined)

def _bold_and_upper(html_text):
    """পুরো মেসেজ Bold করে বড় হাতের অক্ষরে দেখায়। ব্যতিক্রম: <code>/<blockquote> এর ভিতরের টেক্সট
    (যেমন আসল SMS/OTP কোড, পাসওয়ার্ড) অক্ষত রাখা হয় (শুধু case অপরিবর্তিত, তবুও Bold হবে) —
    নাহলে case-sensitive কোড বড় হাতের হয়ে গিয়ে ভুল/অকেজো হয়ে যেতে পারে।"""
    protected_pattern = re.compile(r'(<code>.*?</code>|<blockquote>.*?</blockquote>)', re.DOTALL)
    segments = protected_pattern.split(html_text)
    out = []
    for seg in segments:
        if not seg:
            continue
        if protected_pattern.fullmatch(seg):
            out.append(seg)
        else:
            tag_split = re.split(r'(<[^>]+>)', seg)
            for i, part in enumerate(tag_split):
                if not (part.startswith('<') and part.endswith('>')):
                    tag_split[i] = part  # 🌟 আর জোর করে বড় হাতের (UPPERCASE) করা হয় না — লেখা যেমন আছে তেমন, শুধু Bold
            out.append("".join(tag_split))
    return f"<b>{''.join(out)}</b>"

def extract_premium_html(msg):
    text = msg.get("text", msg.get("caption", ""))
    entities = msg.get("entities", msg.get("caption_entities", []))
    if not entities: return text
    try:
        b_text = text.encode('utf-16-le')
        c_entities = [e for e in entities if e.get("type") == "custom_emoji"]
        c_entities.sort(key=lambda x: x["offset"], reverse=True)
        for ent in c_entities:
            offset = ent["offset"] * 2
            length = ent["length"] * 2
            eid = ent["custom_emoji_id"]
            emoji_char = b_text[offset:offset+length].decode('utf-16-le')
            html_tag = f'<tg-emoji emoji-id="{eid}">{emoji_char}</tg-emoji>'
            replacement = html_tag.encode('utf-16-le')
            b_text = b_text[:offset] + replacement + b_text[offset+length:]
        return b_text.decode('utf-16-le')
    except Exception as e:
        return text 

def _fm(x):
    """টাকার অঙ্ক দেখানোর জন্য — সবসময় ২ দশমিক (যেমন 200.00), লম্বা দশমিক নয়।"""
    try:
        return f"{float(x):.2f}"
    except Exception:
        return str(x)

def _flag_store_key(code, iso):
    """প্রিমিয়াম ফ্ল্যাগ সেভের key: শুধু সংখ্যা (+/স্পেস বাদ)। একই dial code-এ অন্য দেশ আগে থেকে থাকলে key হবে 880_BD এমন, যাতে আগেরটা মুছে না যায়।"""
    code = "".join(ch for ch in str(code) if ch.isdigit())
    iso = str(iso).strip().upper()
    ex = bot_settings.get("premium_flags", {}).get(code)
    if ex and str(ex.get("iso", "")).upper() != iso:
        return f"{code}_{iso}"
    return code

def _flag_data_for_country(c):
    """দেশের নাম বা ISO থেকে ফ্ল্যাগের ডাটা: আগে হুবহু মিল (ISO/নাম), না পেলে নামের আংশিক মিল (ফাঁকা নাম বাদ)।"""
    t = str(c).strip().upper()
    if not t:
        return None
    flags = bot_settings.get("premium_flags", {})
    for fd in flags.values():
        if t == str(fd.get("iso", "")).strip().upper() or t == str(fd.get("name", "")).strip().upper():
            return fd
    for fd in flags.values():
        nm = str(fd.get("name", "")).strip().upper()
        if nm and (t in nm or nm in t):
            return fd
    return None

def get_flag_info_from_num(num):
    clean = str(num).replace("+", "").replace(" ", "")
    pairs = []
    for k in bot_settings.get("premium_flags", {}).keys():
        nc = str(k).split("_")[0].replace("+", "").replace(" ", "").strip()   # 880_BD / +880 — দুটোই চলবে
        if nc:
            pairs.append((nc, k))
    pairs.sort(key=lambda x: (-len(x[0]), "_" in str(x[1])))
    for nc, k in pairs:
        if clean.startswith(nc):
            data = bot_settings["premium_flags"][k]
            return data["char"], data.get("iso", "XX"), data.get("id")
    return "🌍", "XX", None

def get_flag_and_code(num):
    char, iso, _ = get_flag_info_from_num(num)
    return char, iso

def get_flag_info_html(num_or_iso):
    if len(num_or_iso) == 2:
        for code, data in bot_settings.get("premium_flags", {}).items():
            if data.get("iso") == num_or_iso:
                eid = data.get("id")
                char = data.get("char")
                if eid: return f'<tg-emoji emoji-id="{eid}">{char}</tg-emoji>'
                return char
        return "🌍"
        
    char, _, eid = get_flag_info_from_num(num_or_iso)
    if eid:
        return f'<tg-emoji emoji-id="{eid}">{char}</tg-emoji>'
    return char

def mask_number(num, user_id=None):
    # আসল নাম্বার প্রায় পুরোটাই দেখা যাবে, শুধু মাঝখান থেকে ৩টা সংখ্যা মাস্ক (♾️) হবে
    clean = num.replace("+", "").replace(" ", "")
    length = len(clean)
    if length > 6:
        start = (length - 3) // 2
        return f"{clean[:start]}♾{clean[start+3:]}"
    return clean

# 🌟 "Waiting For SMS" সাধারণ (fallback) টেক্সট — যেখানে country/service নির্দিষ্ট করে জানা নেই
WAITING_SMS_TEXT = ("<tg-emoji emoji-id=\"6260052174089229782\">🔔</tg-emoji>𝐖𝐀𝐈𝐓𝐈𝐍𝐆 𝐅𝐎𝐑 𝐒𝐌𝐒....................<tg-emoji emoji-id=\"5803403369913520877\">🔍</tg-emoji>\n\n"
                    "<tg-emoji emoji-id=\"6159083200971805825\">💬</tg-emoji> 𝐘𝐨𝐮𝐫 𝐍𝐮𝐦𝐛𝐞𝐫 𝐈𝐬 𝐕𝐚𝐥𝐢𝐝 𝐅𝐨𝐫 𝟏𝟓 𝐌𝐢𝐧<tg-emoji emoji-id=\"5116468787377341336\">💬</tg-emoji>")

def strip_country_code(num):
    """নাম্বার থেকে শুধু দেশের কোড (যেমন 95) কেটে বাকিটা ফেরত দেয়। কোড চেনা না গেলে নাম্বার অপরিবর্তিত থাকে।"""
    clean = str(num).replace("+", "").replace(" ", "")
    for code in sorted(bot_settings.get("premium_flags", {}).keys(), key=len, reverse=True):
        if clean.startswith(code) and len(clean) > len(code):
            return clean[len(code):]
    return clean

def user_cc_removed(chat_id):
    """ইউজার Remove CC বেছে নিয়েছে কিনা (পছন্দটা মনে রাখা হয়, Change Number/নতুন নাম্বারেও প্রযোজ্য)।"""
    return bool((bot_settings.get("cc_prefs", {}) or {}).get(str(chat_id), False))

def set_user_cc_removed(chat_id, removed):
    prefs = bot_settings.setdefault("cc_prefs", {})
    if removed:
        prefs[str(chat_id)] = True
    else:
        prefs.pop(str(chat_id), None)
    save_db()

def build_cc_toggle_row(cc_removed=False):
    """Remove CC (লাল) / Add CC (সবুজ) টগল বাটন।"""
    if cc_removed:
        return [{"text": "Add CC", "icon_custom_emoji_id": "5393194986252542669", "callback_data": "cc_add", "style": "success"}]
    return [{"text": "Remove CC", "icon_custom_emoji_id": "5246769556743009585", "callback_data": "cc_remove", "style": "danger"}]

def apply_cc_toggle(kb_rows, nums, remove):
    """কীবোর্ডের নাম্বার বাটনগুলোতে দেশের কোড কেটে/আবার যোগ করে নতুন কীবোর্ড ফেরত দেয়; টগল বাটনও বদলে দেয়।"""
    pairs = []
    for n in nums:
        full = f"+{n}" if not str(n).startswith("+") else str(n)
        pairs.append((full, strip_country_code(n)))
    new_rows = []
    for row in kb_rows:
        new_row = []
        for b in row:
            b2 = dict(b)
            if b2.get("callback_data") in ("cc_remove", "cc_add"):
                b2 = build_cc_toggle_row(remove)[0]
            elif "copy_text" in b2:
                cur = b2.get("copy_text", {}).get("text")
                for full, short in pairs:
                    if cur in (full, short):
                        val = short if remove else full
                        b2["text"] = val
                        b2["copy_text"] = {"text": val}
                        break
            new_row.append(b2)
        new_rows.append(new_row)
    return new_rows

# ==========================================
# 🌟 ADVANCED SERVICE & LANGUAGE DETECTION
# ==========================================

SERVICE_SMS_KEYWORDS = {
    # 🟢 Social Media & Chat (Added Arabic Keywords)
    "whatsapp": ["whatsapp", "wa", "wap", "w/a", "whatsapp business", "wa.me", "wa code", "wh", "واتساب", "واتساپ", "واٹس ایپ", "व्हाट्सएप", "वाट्सएप", "वॉट्सऐप", "व्हाट्सप्प", "হোয়াটসঅ্যাপ", "হোটসঅ্যাপ", "ватсап", "уотсап", "вотсап", "ватс апп", "వాట్సాప్", "വാട്‌സ്ആപ്പ്", "வாட்ஸ்அப்", "ವಾಟ್ಸಾಪ್", "વોટ્સએપ", "ਵਟਸਐਪ", "ହ୍ଵାଟସ୍ ଆପ୍", "වට්ස්ඇප්", "วอตส์แอปป์", "วอทส์แอพ", "ဝက်စ်အက်ပ်", "វ៉តសាប់", "ວອດແອັບ", "ワッツアップ", "왓츠앱", "whatsapp的", "whatsapp验证码", "וואטסאפ", "γουάτσαπ", "ዋትስአፕ", "ვოთსאფი", "վոթսափ"],
    "facebook": ["facebook", "fb", "meta", "fbook", "fb code", "facebook code", "فيسبوك", "فيس بوك"],
    "instagram": ["instagram", "insta", "ig", "ig code", "instagram code", "انستغرام", "انستقرام"],
    "telegram": ["telegram", "tg", "tele", "telegram code", "tg code", "t.me", "تيليجرام", "تليجرام"],
    "tiktok": ["tiktok", "tik tok", "tikvideo", "tiktok code", "tik code", "تيك توك"],
    "snapchat": ["snapchat", "snap", "snap code", "سناب شات"],
    "twitter": ["twitter", "x.com", "x code", "twitter code", "تويتر"],
    "discord": ["discord", "discord code", "ديسكورد"],
    "viber": ["viber", "viber code", "فايبر"],
    "line": ["line", "line code", "line verification", "لاين"],
    "wechat": ["wechat", "we chat", "wechat code", "وي تشات"],
    "signal": ["signal", "signal code", "سيجنال"],
    "linkedin": ["linkedin", "linked in", "لينكد إن"],
    "imo": ["imo", "imo code", "imo verification", "ايمو"],
    "kakaotalk": ["kakao", "kakaotalk", "كاكاو"],
    "qq": ["qq", "tencent qq"],
    "vk": ["vk", "vkontakte"],

    # 🔵 Tech & Mail
    "google": ["google", "gmail", "youtube", "g-", "google voice", "جوجل", "غوغل"],
    "microsoft": ["microsoft", "ms", "outlook", "live.com", "hotmail"],
    "apple": ["apple", "icloud", "itunes", "apple id"],
    "yahoo": ["yahoo", "yahoo code", "ymail"],
    "protonmail": ["proton", "protonmail"],
    
    # 💰 Crypto & Trading
    "binance": ["binance", "bnb", "binances"],
    "coinbase": ["coinbase"],
    "okx": ["okx", "okex"],
    "kucoin": ["kucoin"],
    "bybit": ["bybit"],
    "huobi": ["huobi", "htx"],
    "mexc": ["mexc"],
    "trustwallet": ["trust wallet", "trustwallet"],

    # 💳 Finance & Wallets
    "paytm": ["paytm", "paytm code", "paytm otp"],
    "phonepe": ["phonepe", "phone pe", "phonepe code"],
    "gpay": ["gpay", "google pay", "googlepay"],
    "upi": ["upi", "upi code", "upi otp"],
    "paypal": ["paypal", "pay pal"],
    "cashapp": ["cash app", "cashapp"],
    "wise": ["wise", "transferwise"],

    # 🛒 E-commerce & Delivery
    "amazon": ["amazon", "amzn", "amazon code"],
    "ebay": ["ebay"],
    "aliexpress": ["aliexpress", "ali express"],
    "alibaba": ["alibaba"],
    "daraz": ["daraz", "daraz code"],
    "foodpanda": ["foodpanda", "food panda"],
    "uber": ["uber", "uber code", "uber verification", "uber eats"],
    "pathao": ["pathao", "pathao ride"],

    # 🎮 Gaming & Entertainment
    "netflix": ["netflix", "netflix code"],
    "spotify": ["spotify", "spotify code"],
    "steam": ["steam", "steam guard"],
    "epicgames": ["epic games", "epicgames"],
    "roblox": ["roblox", "roblox code"],
    "riotgames": ["riot", "riot games", "valorant", "league of legends"],
    "garena": ["garena", "free fire", "freefire"],
    "playstation": ["playstation", "psn"],

    # 🎲 Betting & Casino
    "1xbet": ["1xbet", "1x bet"],
    "melbet": ["melbet", "melbet code"],
    "linebet": ["linebet"],
    "bet365": ["bet365"],
    "megapari": ["megapari"],

    # ❤️ Dating
    "tinder": ["tinder", "tinder code"],
    "bumble": ["bumble"],
    "badoo": ["badoo"]
}

def detect_service(text):
    text_lower = str(text).lower()
    # 🌟 একাধিক সার্ভিসের কীওয়ার্ড মিললে সবচেয়ে লম্বা কীওয়ার্ডটা জেতে (যেমন "linebet" এর ভেতরে "line" থাকে, কিন্তু আসল সার্ভিস LINEBET)
    best_key, best_len = None, 0
    for service_key, keywords in SERVICE_SMS_KEYWORDS.items():
        for kw in keywords:
            if kw in text_lower and len(kw) > best_len:
                best_key, best_len = service_key, len(kw)
    return best_key.upper() if best_key else None

_DEFAULT_SVC_ICON = '<tg-emoji emoji-id="5337132498965010628">📱</tg-emoji>'   # সার্ভিসের আইকন না থাকলে এটা দেখাবে

def to_serif_bold(text):
    """A-Z / a-z / 0-9 কে Mathematical Bold (𝟏𝐱𝐂𝐚𝐬𝐢𝐧𝐨 স্টাইল) ক্যারেক্টারে বদলায়।"""
    out = []
    for ch in str(text):
        if "A" <= ch <= "Z": out.append(chr(0x1D400 + ord(ch) - 65))
        elif "a" <= ch <= "z": out.append(chr(0x1D41A + ord(ch) - 97))
        elif "0" <= ch <= "9": out.append(chr(0x1D7CE + ord(ch) - 48))
        else: out.append(ch)
    return "".join(out)

def get_service_info_html(service_text, msg_text=""):
    s = str(service_text).upper().strip()
    m = str(msg_text).lower().strip()
    apps = bot_settings.get("premium_apps", {})
    clean_s_orig = re.sub(r'[^\w\s]', '', s).strip()

    # 🌟 বাগ ফিক্স: আগে service_text (অ্যাডমিন যে সার্ভিস অ্যাসাইন করেছেন) আগে থেকেই সঠিক/পরিচিত হলেও,
    # মেসেজের ভেতরের টেক্সট থেকে কীওয়ার্ড মিলে গেলে জোর করে অন্য সার্ভিসে বদলে দিত।
    # সমস্যা ছিল ছোট কীওয়ার্ড (যেমন "wa", "ig") যেকোনো শব্দের ভিতরে (password -> "wa", login -> "ig")
    # মিলে গিয়ে ভুল সার্ভিস ধরে ফেলত (Facebook->WhatsApp, Alipay->Instagram)।
    # এখন: service_text আগে থেকেই পরিচিত কোনো অ্যাপের সাথে মিললে, সেটাই বিশ্বাস করা হবে —
    # মেসেজ কনটেন্ট দিয়ে আর ওভাররাইড করা হবে না। শুধুমাত্র service_text অপরিচিত/জেনেরিক (যেমন "Panel") হলেই
    # মেসেজের ভেতর থেকে (word-boundary মিলিয়ে, substring না) সার্ভিস বের করার চেষ্টা হবে।
    already_known = False
    for app_name, data in apps.items():
        if app_name == s or app_name == clean_s_orig or app_name in s or s in app_name:
            already_known = True
            break

    detected_service = s
    if m and not already_known:
        # 🌟 একাধিক সার্ভিসের কীওয়ার্ড মিললে সবচেয়ে লম্বা কীওয়ার্ডটা জেতে (LINEBET মেসেজ যেন LINE হয়ে না যায়)
        _best_key, _best_len = None, 0
        for service_key, keywords in SERVICE_SMS_KEYWORDS.items():
            for kw in keywords:
                kw_l = kw.lower()
                # ছোট/সাধারণ ইংরেজি কীওয়ার্ড (৩ অক্ষরের কম/সমান, শুধু ইংরেজি অক্ষর) হলে word-boundary মিলাতে হবে,
                # নাহলে অন্য শব্দের ভিতরে ভুল করে মিলে যায়।
                if len(kw_l) <= 3 and kw_l.isascii() and kw_l.isalpha():
                    hit = re.search(r'\b' + re.escape(kw_l) + r'\b', m) is not None
                else:
                    hit = kw_l in m
                if hit and len(kw_l) > _best_len:
                    _best_key, _best_len = service_key, len(kw_l)
        if _best_key:
            detected_service = _best_key.upper()

    clean_s = re.sub(r'[^\w\s]', '', detected_service).strip()
    
    # 🌟 ম্যাচিং অগ্রাধিকার: ১) হুবহু নাম ২) সবচেয়ে লম্বা যে অ্যাপ-নাম লেখার ভেতরে আছে (LINEBET, LINE এর আগে) ৩) উল্টো ভিতরে থাকা
    _match = None
    for app_name, data in apps.items():
        if app_name == detected_service or app_name == clean_s:
            _match = (app_name, data); break
    if _match is None:
        for app_name, data in apps.items():
            if app_name and app_name in detected_service and (_match is None or len(app_name) > len(_match[0])):
                _match = (app_name, data)
    if _match is None:
        for app_name, data in apps.items():
            if detected_service in app_name:
                _match = (app_name, data); break
    if _match is not None:
        app_name, data = _match
        full_name = data.get("name", app_name.title())
        char = data.get("char") or ""
        eid = data.get("id")
        if eid: return full_name, f'<tg-emoji emoji-id="{eid}">{char or "📱"}</tg-emoji>'
        return full_name, (char or _DEFAULT_SVC_ICON)
            
    if len(detected_service) > 20:
        return "Message", "💬"
        
    return detected_service.title(), _DEFAULT_SVC_ICON

# ==========================================
# 🌟 Panel এর CLI কলাম/ফিল্ড থেকে সার্ভিস চেনা
# নিয়ম: আগে আগের মতো প্যানেলের নাম + SMS লেখা থেকে সার্ভিস খোঁজা হয়।
# কিছুই না মিললে (জেনেরিক 📱/💬 আসলে) CLI এর নাম দিয়ে অ্যাডমিনের প্রিমিয়াম ইমুজি তালিকায় খোঁজা হয়।
# তালিকায় না থাকলে CLI এর নামসহ 📱 মোবাইল আইকন দেখায়।
# ==========================================
_CLIENT_KEYS = ["cli", "client", "service", "service_name", "servicename", "app_name", "appname", "application", "app"]

def clean_client_name(raw):
    """CLI কলামের কাঁচা ভ্যালু থেকে HTML সরিয়ে পরিষ্কার নাম বানায়। শুধু সংখ্যা/চিহ্ন বা অতি লম্বা হলে ফাঁকা দেয়।"""
    if raw is None:
        return ""
    t = re.sub(r'<[^>]+>', ' ', str(raw))
    t = html.unescape(t)
    t = re.sub(r'\s+', ' ', t).strip()
    if not t or len(t) > 30 or re.fullmatch(r'[\d\W_]+', t):
        return ""
    return t

def normalize_client_service(raw):
    """CLI নাম (যেমন "FB", "Facebook") কে পরিচিত সার্ভিস কী-তে (FACEBOOK) বদলায়; না মিললে নামটাই ফেরত দেয়।"""
    name = clean_client_name(raw)
    if not name:
        return ""
    low = name.lower()
    for service_key, keywords in SERVICE_SMS_KEYWORDS.items():
        if low == service_key or low in [k.lower() for k in keywords]:
            return service_key.upper()
    for service_key, keywords in SERVICE_SMS_KEYWORDS.items():
        for kw in keywords:
            kw_l = kw.lower()
            if len(kw_l) > 3 and kw_l in low:
                return service_key.upper()
    return name

def resolve_service_info(panel_name, msg_text="", client_service=""):
    """(সার্ভিসের নাম, আইকন HTML) ফেরত দেয়। আগের নিয়মে সঠিক আইকন পেলে সেটাই; না পেলে CLI নাম দিয়ে চেষ্টা।"""
    name, icon = get_service_info_html(panel_name, msg_text)
    cname = clean_client_name(client_service)
    if cname and icon in ("📱", "💬", _DEFAULT_SVC_ICON):
        n2, i2 = get_service_info_html(normalize_client_service(cname), "")
        if i2 in ("📱", "💬", _DEFAULT_SVC_ICON):
            return cname, _DEFAULT_SVC_ICON
        return n2, i2
    return name, icon

def _lang_has_any(text_a, text_b, words):
    for w in words:
        w_noacc = ''.join(c for c in unicodedata.normalize('NFKD', w) if not unicodedata.combining(c))
        if w in text_a or w_noacc in text_b:
            return True
    return False

def detect_language(text):
    if not text: return "#EN"
    text_str = str(text)

    # 1. Accurate alphabet detection using Unicode Block (100% Accurate for scripts)
    if any('\u0600' <= c <= '\u06ff' for c in text_str): return "#AR" # Arabic / Persian / Urdu
    if any('\u0980' <= c <= '\u09ff' for c in text_str): return "#BN" # Bengali
    if any('\u0900' <= c <= '\u097f' for c in text_str): return "#HI" # Hindi / Marathi / Nepali
    if any('\u0a00' <= c <= '\u0a7f' for c in text_str): return "#PA" # Punjabi (Gurmukhi)
    if any('\u0a80' <= c <= '\u0aff' for c in text_str): return "#GU" # Gujarati
    if any('\u0b00' <= c <= '\u0b7f' for c in text_str): return "#OR" # Odia
    if any('\u0b80' <= c <= '\u0bff' for c in text_str): return "#TA" # Tamil
    if any('\u0c00' <= c <= '\u0c7f' for c in text_str): return "#TE" # Telugu
    if any('\u0c80' <= c <= '\u0cff' for c in text_str): return "#KN" # Kannada
    if any('\u0d00' <= c <= '\u0d7f' for c in text_str): return "#ML" # Malayalam
    if any('\u0d80' <= c <= '\u0dff' for c in text_str): return "#SI" # Sinhala
    if any('\u0e00' <= c <= '\u0e7f' for c in text_str): return "#TH" # Thai
    if any('\u0e80' <= c <= '\u0eff' for c in text_str): return "#LO" # Lao
    if any('\u0f00' <= c <= '\u0fff' for c in text_str): return "#BO" # Tibetan
    if any('\u1000' <= c <= '\u109f' for c in text_str): return "#MY" # Burmese (Myanmar)
    if any('\u1200' <= c <= '\u137f' for c in text_str): return "#AM" # Amharic (Ethiopic)
    if any('\u1780' <= c <= '\u17ff' for c in text_str): return "#KM" # Khmer
    if any('\u10a0' <= c <= '\u10ff' for c in text_str): return "#KA" # Georgian
    if any('\u0530' <= c <= '\u058f' for c in text_str): return "#HY" # Armenian
    if any('\u0590' <= c <= '\u05ff' for c in text_str): return "#HE" # Hebrew
    if any('\u0370' <= c <= '\u03ff' for c in text_str): return "#EL" # Greek
    if any('\u0400' <= c <= '\u04ff' for c in text_str): return "#RU" # Russian / Ukrainian (Cyrillic)
    if any('\u4e00' <= c <= '\u9fff' for c in text_str): return "#ZH" # Chinese
    if any('\u3040' <= c <= '\u309f' or '\u30a0' <= c <= '\u30ff' for c in text_str): return "#JA" # Japanese
    if any('\uac00' <= c <= '\ud7af' for c in text_str): return "#KO" # Korean

    # 2. Language detection using OTP Keywords (Latin script languages)
    text_lower = text_str.lower()
    # অ্যাক্সেন্ট/ডায়াক্রিটিক্স ছাড়া একটা ভার্সনও রাখছি — অনেক SMS গেটওয়ে অ্যাক্সেন্ট বাদ দিয়ে পাঠায় (é->e, ñ->n ইত্যাদি), তাতেও যেন ম্যাচ হয়
    text_noaccent = ''.join(c for c in unicodedata.normalize('NFKD', text_lower) if not unicodedata.combining(c))
    
    # Asian / Pacific
    if _lang_has_any(text_lower, text_noaccent, ["kode verifikasi", "jangan bagikan", "rahasia", "kode anda", "kode rahasia", "kode akses", "berlaku selama"]): return "#ID" # Indonesian
    if _lang_has_any(text_lower, text_noaccent, ["kod pengesahan", "jangan kongsi", "kod anda", "kod sekali guna", "sah untuk"]): return "#MS" # Malay
    if _lang_has_any(text_lower, text_noaccent, ["mã của bạn", "không chia sẻ", "mã xác minh", "mã xác thực", "mã otp của bạn", "có hiệu lực trong"]): return "#VN" # Vietnamese
    if _lang_has_any(text_lower, text_noaccent, ["ang iyong code", "huwag ibahagi", "iyong verification code", "huwag ipakita", "code ay"]): return "#TL" # Tagalog / Filipino
    
    # European / Americas
    if _lang_has_any(text_lower, text_noaccent, ["código", "tu código", "codigo", "verificación", "verificacion", "no compartas", "clave de verificación", "código de acceso", "no lo compartas", "código de un solo uso"]): return "#ES" # Spanish
    if _lang_has_any(text_lower, text_noaccent, ["seu código", "seu codigo", "código de verificação", "codigo de verificacao", "não compartilhe", "nao compartilhe", "código de acesso", "válido por"]): return "#PT" # Portuguese
    if _lang_has_any(text_lower, text_noaccent, ["code secret", "ne partagez pas", "votre code", "code de vérification", "code confidentiel", "valable pendant", "ne le partagez avec personne"]): return "#FR" # French
    if _lang_has_any(text_lower, text_noaccent, ["dein code", "bestätigungscode", "bestaetigungscode", "nicht teilen", "ihr code", "sicherheitscode", "gültig für", "teile diesen code"]): return "#DE" # German
    if _lang_has_any(text_lower, text_noaccent, ["il tuo codice", "codice di verifica", "non condividere", "codice di conferma", "valido per", "non condividerlo"]): return "#IT" # Italian
    if _lang_has_any(text_lower, text_noaccent, ["twój kod", "nie udostępniaj", "kod weryfikacyjny", "twój kod weryfikacyjny", "ważny przez", "nie udostępniaj nikomu"]): return "#PL" # Polish
    if _lang_has_any(text_lower, text_noaccent, ["doğrulama kodu", "paylaşmayın", "onay kodu", "güvenlik kodu", "kodunuz", "kimseyle paylaşmayın"]): return "#TR" # Turkish
    if _lang_has_any(text_lower, text_noaccent, ["jouw code", "verificatiecode", "niet delen", "je code", "beveiligingscode", "deel deze code niet"]): return "#NL" # Dutch
    if _lang_has_any(text_lower, text_noaccent, ["din kod", "verifieringskod", "dela inte", "din verifieringskod", "gäller i"]): return "#SV" # Swedish
    if _lang_has_any(text_lower, text_noaccent, ["bekræftelseskode", "del ikke", "din kode", "din bekræftelseskode"]): return "#DA" # Danish
    if _lang_has_any(text_lower, text_noaccent, ["bekreftelseskode", "ikke del", "din kode", "din bekreftelseskode"]): return "#NO" # Norwegian
    if _lang_has_any(text_lower, text_noaccent, ["vahvistuskoodi", "älä jaa", "koodisi", "vahvistuskoodisi"]): return "#FI" # Finnish
    if _lang_has_any(text_lower, text_noaccent, ["váš kód", "ověřovací kód", "nesdílejte", "bezpečnostní kód", "platný po dobu"]): return "#CS" # Czech
    if _lang_has_any(text_lower, text_noaccent, ["overovací kód", "nezdieľajte", "váš kód", "bezpečnostný kód"]): return "#SK" # Slovak
    if _lang_has_any(text_lower, text_noaccent, ["ellenőrző kód", "ne oszd meg", "a kódod", "biztonsági kód"]): return "#HU" # Hungarian
    if _lang_has_any(text_lower, text_noaccent, ["codul tău", "codul de verificare", "nu partaja", "codul dvs", "cod de securitate"]): return "#RO" # Romanian
    if _lang_has_any(text_lower, text_noaccent, ["kontrolni kod", "kod za potvrdu", "ne delite", "vaš kod", "sigurnosni kod"]): return "#HR" # Croatian/Serbian
    if _lang_has_any(text_lower, text_noaccent, ["код за потвърждение", "не споделяйте", "вашият код"]): return "#BG" # Bulgarian
    if _lang_has_any(text_lower, text_noaccent, ["ваш код", "код підтвердження", "не діліться", "код доступу"]): return "#UK" # Ukrainian
    
    # African
    if _lang_has_any(text_lower, text_noaccent, ["msimbo wako", "usishiriki", "nambari ya uthibitisho", "msimbo wa uthibitisho"]): return "#SW" # Swahili
    if _lang_has_any(text_lower, text_noaccent, ["verifikasiekode", "moenie deel nie", "jou kode"]): return "#AF" # Afrikaans

    # 3. Generic fallback: known English OTP wording, নাহলে ডিফল্ট EN
    if _lang_has_any(text_lower, text_noaccent, ["verification code", "your code", "do not share", "one time password", "otp is", "security code", "access code", "confirmation code"]):
        return "#EN"

    return "#EN"

def parse_chat_id(text):
    text = text.strip()
    if text.startswith("-100") or (text.startswith("-") and text[1:].isdigit()):
        return text
    if "t.me/" in text:
        parts = text.split("/")
        username = parts[-1]
        if username: return "@" + username if not username.startswith("@") else username
    if text.startswith("@"):
        return text
    return "@" + text

LANG_NAMES = {
    "EN": "English", "AR": "Arabic", "BN": "Bengali", "HI": "Hindi", "PA": "Punjabi", "GU": "Gujarati",
    "OR": "Odia", "TA": "Tamil", "TE": "Telugu", "KN": "Kannada", "ML": "Malayalam", "SI": "Sinhala",
    "TH": "Thai", "LO": "Lao", "BO": "Tibetan", "MY": "Burmese", "AM": "Amharic", "KM": "Khmer",
    "KA": "Georgian", "HY": "Armenian", "HE": "Hebrew", "EL": "Greek", "RU": "Russian", "ZH": "Chinese",
    "JA": "Japanese", "KO": "Korean", "ID": "Indonesian", "MS": "Malay", "VN": "Vietnamese", "TL": "Tagalog",
    "ES": "Spanish", "PT": "Portuguese", "FR": "French", "DE": "German", "IT": "Italian", "PL": "Polish",
    "TR": "Turkish", "NL": "Dutch", "SV": "Swedish", "DA": "Danish", "NO": "Norwegian", "FI": "Finnish",
    "CS": "Czech", "SK": "Slovak", "HU": "Hungarian", "RO": "Romanian", "HR": "Croatian", "BG": "Bulgarian",
    "UK": "Ukrainian", "SW": "Swahili", "AF": "Afrikaans",
}

def lang_display_name(lang_code):
    """detect_language() এর কোড (#EN, #AR ...) থেকে ভাষার পুরো নাম (English, Arabic ...) বের করে।"""
    code = str(lang_code).lstrip("#").strip().upper()
    return LANG_NAMES.get(code, code)

def _E(eid, ch):
    return f'<tg-emoji emoji-id="{eid}">{ch}</tg-emoji>'

def _fw_country_info(display_num):
    """(দেশের নাম, ফ্ল্যাগ ক্যারেক্টার, ফ্ল্যাগের প্রিমিয়াম ID) — Emoji settings এর ফ্ল্যাগ ডাটা থেকে।"""
    clean = str(display_num).replace("+", "").replace(" ", "")
    best = None
    for k, data in bot_settings.get("premium_flags", {}).items():
        nc = str(k).split("_")[0].replace("+", "").strip()
        if nc and clean.startswith(nc) and (best is None or len(nc) > len(best[0])):
            best = (nc, data)
    if best:
        d = best[1]
        return (d.get("name") or d.get("iso") or "Unknown"), d.get("char", "🌍"), d.get("id")
    return "Unknown", "🌍", None

def _fw_mask_table(display_num):
    clean = str(display_num).replace("+", "").replace(" ", "").replace("-", "")
    if len(clean) > 6:
        return f"+{clean[:3]}••••{clean[-2:]}"
    return f"+{clean}"

class _KB(list):
    meta = None

def to_sans_bold(text):
    """A-Z / a-z / 0-9 কে 𝗦𝗮𝗻𝘀 𝗕𝗼𝗹𝗱 ক্যারেক্টারে বদলায়।"""
    out = []
    for ch in str(text):
        if "A" <= ch <= "Z": out.append(chr(0x1D5D4 + ord(ch) - 65))
        elif "a" <= ch <= "z": out.append(chr(0x1D5EE + ord(ch) - 97))
        elif "0" <= ch <= "9": out.append(chr(0x1D7EC + ord(ch) - 48))
        else: out.append(ch)
    return "".join(out)

def build_forward_table_kb(display_num, iso, msg_text, otp, app_full_name, owner_id):
    """গ্রুপে OTP ফরওয়ার্ড — ২ ঘরের টেবিল: COUNTRY (দেশের নাম + পতাকা), SERVICE, NUMBER (পুরো নাম্বার), তারপর শুধু OTP।"""
    cname, _fch, f_eid = _fw_country_info(display_num)
    _clean = str(display_num).replace("+", "").replace(" ", "").replace("-", "")
    country_val = {"text": str(cname).upper(), "callback_data": "ignore"}
    if f_eid: country_val["icon_custom_emoji_id"] = str(f_eid)
    _svc_val = {"text": str(app_full_name or "Unknown").upper(), "callback_data": "ignore"}
    try:
        _sid = get_service_emoji_id(app_full_name, msg_text)
    except Exception:
        _sid = None
    if _sid: _svc_val["icon_custom_emoji_id"] = str(_sid)
    _otp_txt = str(otp) if otp else "No Otp"
    _copy = str(otp if otp else msg_text)[:256] or "-"
    try:
        _lang_nm = lang_display_name(detect_language(msg_text))
    except Exception:
        _lang_nm = "English"
    _kb = _KB([
        [{"text": "COUNTRY", "icon_custom_emoji_id": "5364078230426890290", "callback_data": "ignore"}, country_val],
        [{"text": "SERVICE", "icon_custom_emoji_id": "5406809207947142040", "callback_data": "ignore"},
         _svc_val],
        [{"text": "NUMBER", "icon_custom_emoji_id": "5411604122321302582", "callback_data": "ignore"},
         {"text": "+" + str(mask_number(display_num)).replace("♾", "•••"), "callback_data": "ignore"}],
        [{"text": _otp_txt, "icon_custom_emoji_id": "6114136544312824398", "copy_text": {"text": _copy}, "style": "success" if otp else "danger"}],
    ])
    _kb.meta = {"cname": str(cname), "flag_id": f_eid, "svc": str(app_full_name or "Unknown"), "svc_id": _sid,
                "num": "+" + str(mask_number(display_num)).replace("♾", "•••"), "lang": _lang_nm,
                "otp": otp, "full": str(msg_text or "-")[:256] or "-", "otp_copy": _copy}
    return _kb

_RICH_FAILS = 0   # sendRichMessage বারবার ব্যর্থ হলে আর চেষ্টা না করে সরাসরি বাটন-টেবিল পাঠায়

def _rich_table_html(kb):
    """বাটন-টেবিলের (build_forward_table_kb) তথ্য থেকে Telegram Rich Message এর আসল টেবিলের HTML বানায়।"""
    try:
        if not (kb and kb[0][0].get("text") == "COUNTRY"):
            return None
        c_cell, s_cell, n_cell, o_cell = kb[0][1], kb[1][1], kb[2][1], kb[3][0]
        def _em(eid, ch):
            return f'<tg-emoji emoji-id="{eid}">{ch}</tg-emoji>'
        def _pad(t, n):
            t = str(t)
            return t + "\u00a0" * max(0, n - len(t))
        flag = _em(c_cell["icon_custom_emoji_id"], "🏳") + " " if c_cell.get("icon_custom_emoji_id") else ""
        svc_ic = _em(s_cell["icon_custom_emoji_id"], "📱") + " " if s_cell.get("icon_custom_emoji_id") else ""
        num_txt = html.escape(n_cell["text"]).replace("•••", _em("5208575460551710333", "🟢"))
        rows = [
            f'<tr><td>{_em(kb[0][0]["icon_custom_emoji_id"], "🌐")} {_pad("COUNTRY", 10)}</td><td>{flag}{html.escape(_pad(c_cell["text"], 18))}</td></tr>',
            f'<tr><td>{_em(kb[1][0]["icon_custom_emoji_id"], "📲")} {_pad("SERVICE", 10)}</td><td>{svc_ic}{html.escape(_pad(s_cell["text"], 18))}</td></tr>',
            f'<tr><td>{_em(kb[2][0]["icon_custom_emoji_id"], "📞")} {_pad("NUMBER", 10)}</td><td>{num_txt}</td></tr>',
            f'<tr><td colspan="2" align="center">{_em(o_cell.get("icon_custom_emoji_id", "6114136544312824398"), "✅")} <code>{html.escape(o_cell["text"])}</code></td></tr>',
        ]
        _bot_url = f"https://t.me/{BOT_USERNAME.lstrip('@')}"
        rows.append(f'<tr><td>{_em("5210956306952758910", "🔔")} <a href="https://t.me/terxo_update">Main channel</a></td><td>{_em("5352899869369446268", "🤖")} <a href="{_bot_url}">Number Bot</a></td></tr>')
        return "<table bordered>" + "".join(rows) + "</table>"
    except Exception:
        return None

def _ref_layout(kb):
    """রেফারেন্স ছবির লেআউট: হেডার (সার্ভিস আইকন + নাম ‼️) + ২x২ টেবিল + নিচে বাটন সারি। (html, inline_keyboard_rows) বা None।"""
    try:
        m = getattr(kb, "meta", None)
        if not m: return None
        def _em(eid, ch): return f'<tg-emoji emoji-id="{eid}">{ch}</tg-emoji>'
        svc_icon = _em(m["svc_id"], "📱") if m["svc_id"] else "📱"
        head = f'{svc_icon} <b>{html.escape(to_sans_bold(m["svc"].upper()))}</b>{_em("5319186403320411600", "🚁")}'
        _NB = "\u00a0"
        flag = (_em(m["flag_id"], "🏳") + " ") if m.get("flag_id") else ""
        num = html.escape(to_sans_bold(m["num"])).replace("•••", _em("5208575460551710333", "🟢"))
        table = ("<table bordered>"
                 f'<tr><td>{flag}<b>{html.escape(to_serif_bold(m["cname"]))}</b>{_NB * max(0, 14 - len(m["cname"]))}</td><td>{num}{_NB * 6}</td></tr>'
                 f'<tr><td colspan="2">{_em("5105268517691720533", "🤟")} <b>{html.escape(to_sans_bold(m["lang"].upper()))}</b></td></tr>'
                 "</table>")
        rows = [
            [{"text": "SMS", "icon_custom_emoji_id": "5316990468146346495", "copy_text": {"text": m["full"]}, "style": "primary"}],
            [{"text": str(m["otp"]) if m["otp"] else "No Otp", "icon_custom_emoji_id": "6114136544312824398",
              "copy_text": {"text": m["otp_copy"]}, "style": "success" if m["otp"] else "danger"}],
            [{"text": to_serif_bold("Terxo BOT"), "_raw": True, "icon_custom_emoji_id": "5352899869369446268",
              "url": f"https://t.me/{BOT_USERNAME.lstrip('@')}", "style": "primary"},
             {"text": to_serif_bold("METHOD"), "_raw": True, "icon_custom_emoji_id": "5210956306952758910",
              "url": "https://t.me/terxo_update", "style": "primary"}],
        ]
        return head + "\n" + table, rows
    except Exception:
        return None

def _blocks_layout(kb, explicit=False):
    """Telegram Rich Message 'blocks' — টেবিলের ঘরের ভিতরেই SMS বাটন (RichTextButton), নিচে TERXO Code ও Terxo BOT / METHOD বাটন-সারি।
    explicit=False: প্লেইন টেক্সট = স্ট্রিং, একাধিক অংশ = অ্যারে।  explicit=True: {"type":"plain"} / {"type":"concatenation"} ফর্ম।"""
    try:
        m = getattr(kb, "meta", None)
        if not m: return None
        def T(x): return {"type": "plain", "text": x} if explicit else x
        def CAT(parts):
            parts = [T(x) if isinstance(x, str) else x for x in parts]
            return {"type": "concatenation", "texts": parts} if explicit else parts
        def EM(eid, ch): return {"type": "custom_emoji", "custom_emoji_id": str(eid), "alternative_text": ch}
        def B(x): return {"type": "bold", "text": T(x) if isinstance(x, str) else x}
        def BTN(parts, **kw):
            return {"type": "button", "button": dict(text=CAT(parts), **kw)}
        svc_head = [EM(m["svc_id"] or "5337132498965010628", "📱"), " ", B(to_sans_bold(m["svc"].upper())), EM("5319186403320411600", "🚁")]
        n = str(m["num"]); numparts = []
        for k, seg in enumerate(n.split("•••")):
            if k: numparts.append(EM("5208575460551710333", "🟢"))
            if seg: numparts.append(to_sans_bold(seg))
        cname_cell = ([EM(m["flag_id"], "🏳"), " "] if m.get("flag_id") else []) + [B(to_serif_bold(m["cname"]))]
        table = {"type": "table", "is_bordered": True, "cells": [
            [{"text": CAT(cname_cell), "align": "left"}, {"text": CAT(numparts), "align": "left"}],
            [{"text": CAT([EM("5105268517691720533", "🤟"), " ", B(to_sans_bold(m["lang"].upper()))]), "align": "left"},
             {"text": BTN([EM("5316990468146346495", "💙"), " ", "SMS"], copy_text={"text": m["full"]}, style="primary"), "align": "center"}],
        ]}
        code_btn = {"text": CAT([EM("6114136544312824398", "✅"), " ", str(m["otp"]) if m["otp"] else "No Otp"]),
                    "copy_text": {"text": m["otp_copy"]}, "style": "success" if m["otp"] else "danger"}
        bot_btn = {"text": CAT([EM("5355051922862653659", "🤖"), " ", "Number Bot"]),
                   "url": f"https://t.me/{BOT_USERNAME.lstrip('@')}", "style": "primary"}
        met_btn = {"text": CAT([EM("5345905193005371012", "⚡️"), " ", "Main channel"]),
                   "url": "https://t.me/terxo_update", "style": "primary"}
        blocks = [{"type": "paragraph", "text": CAT(svc_head)}, table,
                  {"type": "buttons", "buttons": [code_btn], "align": "center"},
                  {"type": "buttons", "buttons": [bot_btn, met_btn], "align": "center"}]
        return blocks
    except Exception:
        return None

def _retry_429(call, tries=3):
    """টেলিগ্রাম 'Too Many Requests: retry after N' দিলে N সেকেন্ড (সর্বোচ্চ ১৫) অপেক্ষা করে একই মেসেজ আবার পাঠায়। শুধু গ্রুপ-ফরওয়ার্ডের ব্যাকগ্রাউন্ড থ্রেডে ব্যবহার হয়।"""
    res = call()
    for _ in range(tries - 1):
        try:
            _desc = str(res.get("description", "")).lower() if isinstance(res, dict) else ""
            if res.get("ok") or not (res.get("error_code") == 429 or "too many requests" in _desc):
                break
            _ra = float((res.get("parameters") or {}).get("retry_after", 3) or 3)
        except Exception:
            break
        time.sleep(min(_ra + 0.5, 15))
        res = call()
    return res

def _post_rich(payload):
    """sendRichMessage পাঠায়। (উত্তর_dict, এরর_লেখা, নিরাপদে_আবার_চেষ্টা_করা_যায়) ফেরত দেয়।
    শুধু সংযোগই হয়নি (ConnectTimeout) এমন ক্ষেত্রে আবার চেষ্টা নিরাপদ — তখন মেসেজ টেলিগ্রামে পৌঁছায়নি, তাই ডুপ্লিকেট হবে না।"""
    try:
        r = tg_session.post(f"{BASE_URL}/sendRichMessage", json=payload, timeout=(10, 30))
    except Exception as e:
        return {}, f"{type(e).__name__}: {str(e)[:160]}", isinstance(e, requests.exceptions.ConnectTimeout)
    try:
        return r.json(), "", False
    except Exception:
        return {}, f"HTTP {r.status_code}, JSON নয়: {str(r.text)[:160]}", False

def _send_fw_table(chat_id, text, kb):
    """গ্রুপে OTP শুধু একটাই ফরম্যাটে পাঠায় (টেবিলের ভিতরে SMS বাটন + নিচে কোড/বাটন)। কোনো বিকল্প/পুরনো ফরম্যাটে পাঠায় না।
    ব্যর্থ হলে লগে সঠিক কারণ লেখে। উত্তর না এলে আবার পাঠায় না (একই OTP দুবার যাওয়া এড়াতে), শুধু সংযোগই না হলে আবার চেষ্টা করে।"""
    _extra = [r for r in kb[4:] if not any(str(b.get("text", "")) in ("Main channel", "Number  Bot") for b in r)]
    blocks = _blocks_layout(kb, explicit=False)
    if not blocks:
        print(f"⚠️ Forward layout build failed [{chat_id}]", flush=True)
        return {"ok": False, "description": "layout build failed"}
    payload = {"chat_id": chat_id, "rich_message": {"blocks": blocks}}
    if _extra:
        payload["reply_markup"] = _uppercase_buttons(copy.deepcopy({"inline_keyboard": _extra}))
    try:
        res, err, safe = _post_rich(payload)
        if not res and safe:           # সংযোগই হয়নি — আবার চেষ্টায় ডুপ্লিকেটের ভয় নেই
            time.sleep(1.5)
            res, err, safe = _post_rich(payload)
        for _try in range(2):          # Too Many Requests এলে টেলিগ্রামের বলা সময় অপেক্ষা করে আবার (সর্বোচ্চ ২ বার)
            _d = str(res.get("description", "")).lower() if isinstance(res, dict) else ""
            if res.get("ok") or not (res.get("error_code") == 429 or "too many requests" in _d):
                break
            try: _ra = float((res.get("parameters") or {}).get("retry_after", 3) or 3)
            except Exception: _ra = 3.0
            time.sleep(min(_ra + 0.5, 15))
            res, err, safe = _post_rich(payload)
    except Exception as _re:
        print(f"⚠️ Forward error [{chat_id}]: {_re}", flush=True)
        return {"ok": False, "description": str(_re)}
    if res.get("ok"):
        return res
    if not res:
        print(f"⚠️ Forward: no reply from Telegram [{chat_id}] — কারণ: {err} — ডুপ্লিকেট এড়াতে আবার পাঠানো হয়নি", flush=True)
        return {"ok": True, "uncertain": True}
    print(f"⚠️ Forward failed [{chat_id}]: {res.get('description', 'Unknown error')}", flush=True)
    return res

def _send_fw(chat_id, text, kb):
    return _send_fw_classic(chat_id, text, kb) if _fw_format() == "box" else _send_fw_table(chat_id, text, kb)

def _send_fw_classic(chat_id, text, kb):
    """গ্রুপে OTP: আগের বক্স ফরম্যাট (╭──🫀──╮ … ╰──🐋──╯) + নিচে কোড বাটন ও Terxo BOT / METHOD বাটন।
    উত্তর না এলে আবার পাঠায় না (একই OTP দুবার যাওয়া এড়াতে)।"""
    try:
        m = getattr(kb, "meta", None) or {}
        _extra = [r for r in kb[4:] if not any(str(b.get("text", "")) in ("Main channel", "Number  Bot") for b in r)]
        code_btn = {"text": str(m.get("otp") or "No Otp"), "icon_custom_emoji_id": "6114136544312824398",
                    "copy_text": {"text": m.get("otp_copy") or "-"}, "style": "success" if m.get("otp") else "danger"}
        bot_btn = {"text": "Number  Bot", "_raw": True, "icon_custom_emoji_id": "5352899869369446268",
                   "url": f"https://t.me/{BOT_USERNAME.lstrip('@')}", "style": "primary"}
        met_btn = {"text": "Main channel", "_raw": True, "icon_custom_emoji_id": "5210956306952758910",
                   "url": "https://t.me/terxo_update", "style": "primary"}
        rows = [[code_btn], [met_btn, bot_btn]] + _extra
        res = send_message(chat_id, text, reply_markup={"inline_keyboard": rows})
        for _try in range(2):          # Too Many Requests এলে টেলিগ্রামের বলা সময় অপেক্ষা করে আবার
            _d = str(res.get("description", "")).lower() if isinstance(res, dict) else ""
            if res.get("ok") or not (res.get("error_code") == 429 or "too many requests" in _d):
                break
            try: _ra = float((res.get("parameters") or {}).get("retry_after", 3) or 3)
            except Exception: _ra = 3.0
            time.sleep(min(_ra + 0.5, 15))
            res = send_message(chat_id, text, reply_markup={"inline_keyboard": rows})
    except Exception as _re:
        print(f"⚠️ Forward error [{chat_id}]: {_re}", flush=True)
        return {"ok": False, "description": str(_re)}
    if res.get("ok"):
        return res
    if not res:
        print(f"⚠️ Forward: no reply from Telegram [{chat_id}] — ডুপ্লিকেট এড়াতে আবার পাঠানো হয়নি", flush=True)
        return {"ok": True, "uncertain": True}
    print(f"⚠️ Forward failed [{chat_id}]: {res.get('description', 'Unknown error')}", flush=True)
    return res

def _build_forward_text_box(display_num, iso, prem_app_html, masked, lang, msg_text):
    """গ্রুপে ওটিপি ফরওয়ার্ডের বক্স: ╭──🫀──╮ / │ পতাকা ISO | সার্ভিস +মাস্ক-নাম্বার #ভাষা / ╰──🐋──╯"""
    flag_html = get_flag_info_html(display_num)
    num = str(masked).lstrip("+")
    head = (
        f"╭──────{_E('5116512467194741904','🫀')}──────╮\n"
        f"│ {flag_html} {iso} | {prem_app_html} +{num}  #{str(lang).lstrip('#')}\n"
        f"╰──────{_E('5084613633418199991','🐋')}──────╯"
    )
    return render_body_text(head)

def _fw_format():
    f = str(bot_settings.get("fw_format", "table")).lower()
    return "box" if f == "box" else "table"

def build_forward_text(display_num, iso, prem_app_html, masked, lang, msg_text):
    """গ্রুপ ফরওয়ার্ড: Admin-এ বাছাই করা ফরম্যাট অনুযায়ী — box হলে বক্সের লেখা, table হলে শুধু টেবিল-বাটন (লেখা '🔔')।"""
    if _fw_format() == "box":
        return _build_forward_text_box(display_num, iso, prem_app_html, masked, lang, msg_text)
    return "🔔"

def _next_prog(owner_id, display_num):
    """এই ইউজার এই নাম্বারে এখন পর্যন্ত যতগুলো OTP পেয়েছে তার পরের সংখ্যা (১, ২, ৩ …) ফেরত দেয় ও মনে রাখে।"""
    try:
        key = re.sub(r"[^0-9A-Za-z_]", "", f"{owner_id}_{display_num}")   # Firebase চাবিতে . / # $ [ ] চলে না
        n = int(number_otp_counts.get(key, 0)) + 1
        number_otp_counts[key] = n
        if len(number_otp_counts) > 20000:          # মেমোরি/ডাটাবেজ বড় না হওয়ার জন্য পুরনোগুলো বাদ
            for _k in list(number_otp_counts.keys())[:2000]:
                number_otp_counts.pop(_k, None)
        return n
    except Exception:
        return 1

def _sans_bold(t):
    """ASCII অক্ষর/সংখ্যা → 𝗚𝗼𝗼𝗱 𝗺𝘂𝗹𝘁𝗶 ধরনের বোল্ড ইউনিকোড (+ ও স্পেস অপরিবর্তিত)।"""
    out = []
    for ch in str(t):
        o = ord(ch)
        if 65 <= o <= 90: out.append(chr(0x1D5D4 + o - 65))
        elif 97 <= o <= 122: out.append(chr(0x1D5EE + o - 97))
        elif 48 <= o <= 57: out.append(chr(0x1D7EC + o - 48))
        else: out.append(ch)
    return "".join(out)

def build_inbox_otp_text(display_num, lang, app_full_name, prem_app_html, owner_id=None, reward=None, iso=None, prog=None):
    """OTP আসলে নাম্বারের মালিকের ইনবক্সে যে মেসেজ যাবে:
    PK | 🇵🇰 | +নাম্বার
    ⚙️Good multi +n 🌟   (শুধু একই নাম্বারে ২য় বা তার বেশি OTP এলে)"""
    num_txt = "+" + str(display_num).lstrip("+")
    cc_flag_html = get_flag_info_html(str(display_num))
    if prog is None:
        prog = _next_prog(owner_id, display_num) if owner_id else 1
    _iso = str(iso or "").strip().upper()
    head = f"{html.escape(_iso)} | {cc_flag_html} | {num_txt}" if len(_iso) == 2 else f"{cc_flag_html} | {num_txt}"
    txt = head
    if prog >= 2:
        txt += f"\n{_E('5316832430529722441','⚙️')}{_sans_bold('Good multi +' + str(prog))} {_E('6069152890805556671','🌟')}"
    return render_body_text(txt)

def build_inbox_otp_kb(otp, copy_text, reward):
    """[OTP কোড বাটন] [লাল বাটন: +টাকা৳ 💰] — টাকার বাটন OTP বাটনের পাশেই।"""
    row = [{"text": otp if otp else "No Otp", "icon_custom_emoji_id": "5947336266692434723",
            "copy_text": {"text": copy_text}, "style": "success" if otp else "danger"}]
    try:
        _r = float(reward or 0)
    except Exception:
        _r = 0.0
    if _r > 0:
        _amt = f"+{_r:.2f}৳"
        row.append({"text": _amt, "icon_custom_emoji_id": "6068673795793624089",
                    "callback_data": "ignore", "style": "danger"})
    return [row]

def is_admin(user_id):
    return user_id in bot_settings["admins"] or user_id == OWNER_ID

def _get_fj_chat_id(entry):
    if isinstance(entry, dict):
        return entry.get("chat_id", "")
    return entry

def _get_fj_info(entry):
    if isinstance(entry, dict):
        return entry
    return {"chat_id": entry, "type": "channel", "title": str(entry), "invite_link": "", "is_private": False}

def auto_detect_chat(chat_id_raw):
    res = api_call("getChat", {"chat_id": chat_id_raw})
    if not res.get("ok"):
        return None
    chat = res["result"]
    chat_type = chat.get("type", "")
    title = chat.get("title", str(chat_id_raw))
    username = chat.get("username", "")
    is_private = not bool(username)
    if chat_type in ["supergroup", "group"]:
        detected_type = "group"
    else:
        detected_type = "channel"
    invite_link = ""
    if is_private:
        link_res = api_call("exportChatInviteLink", {"chat_id": chat_id_raw})
        if link_res.get("ok"):
            invite_link = link_res["result"]
    else:
        invite_link = f"https://t.me/{username}"
    return {
        "chat_id": str(chat.get("id", chat_id_raw)),
        "type": detected_type,
        "title": title,
        "invite_link": invite_link,
        "is_private": is_private
    }

# 🌟 স্পিড ফিক্স: আগে প্রতিটা বাটন-প্রেস/মেসেজে প্রতিটা Force Join চ্যানেলের জন্য আলাদা করে Telegram এ
# getChatMember কল হতো (একটার পর একটা, অপেক্ষা করে) — এটাই বটকে স্লো লাগার বড় কারণ ছিল।
# এখন কেউ চ্যানেলে জয়েন আছে প্রমাণ হলে সেটা ৬০ সেকেন্ড মনে রাখা হয়। "জয়েন নেই" রেজাল্ট কখনো
# ক্যাশ হয় না, তাই "Check Joined" চাপলে সাথে সাথে নতুন করে চেক হয়। অ্যাডমিন চ্যানেল লিস্ট বদলালে ক্যাশ অটো বাতিল।
_fj_ok_cache = {}
FJ_CACHE_TTL = 60

def check_force_join(user_id):
    if not bot_settings["fj_on"] or not bot_settings["fj_channels"]: return True
    if is_admin(user_id): return True
    sig = tuple(str(_get_fj_chat_id(e)) for e in bot_settings["fj_channels"])
    hit = _fj_ok_cache.get(user_id)
    if hit and hit[1] == sig and time.time() - hit[0] < FJ_CACHE_TTL:
        return True
    for entry in bot_settings["fj_channels"]:
        ch = _get_fj_chat_id(entry)
        res = api_call("getChatMember", {"chat_id": ch, "user_id": user_id})
        if not res.get("ok"):
            # API error হলে (bot not admin বা অন্য কারণ) — skip করুন, block করবেন না
            continue
        status = res["result"].get("status", "left")
        if status in ["left", "kicked"]:
            _fj_ok_cache.pop(user_id, None)
            return False
    if len(_fj_ok_cache) > 50000:
        _fj_ok_cache.clear()
    _fj_ok_cache[user_id] = (time.time(), sig)
    return True

def send_force_join_msg(chat_id):
    kb = []
    for fj_idx, entry in enumerate(bot_settings["fj_channels"], start=1):
        info = _get_fj_info(entry)
        invite_link = info.get("invite_link", "")
        ch_id = info.get("chat_id", "")
        if invite_link:
            url = invite_link
        elif str(ch_id).startswith("@"):
            url = f"https://t.me/{ch_id.replace('@', '')}"
        else:
            url = f"https://t.me/{ch_id}"
        # 🌟 বাটনের লেখা এখন সিরিয়াল নাম্বার দিয়ে: Join Channel 1, Join Channel 2 ...
        btn_text = f"Join Channel {fj_idx}"
        kb.append([{"text": btn_text, "icon_custom_emoji_id": "5789428375261023681", "url": url, "style": "primary"}])
    kb.append([{"text": "Check Joined", "icon_custom_emoji_id": "5352694861990501856", "callback_data": "check_fj", "style": "success"}])
    send_message(chat_id, render_body_text(f"{PEM['warn']} <b>Please join our channels/groups to use the bot!</b>"), reply_markup={"inline_keyboard": kb})

def is_user_banned(user_id):
    if is_admin(user_id): return False
    if user_id in user_banned_cache and time.time() - user_banned_cache[user_id]['time'] < 60:
        return user_banned_cache[user_id]['banned']
    local_u = _get_local_user(user_id)
    banned = local_u.get("banned", False)
    user_banned_cache[user_id] = {'banned': banned, 'time': time.time()}
    return banned

# ==========================================
# Captcha Auto Login & Parsing Core
# ==========================================
def extract_otp_code(text):
    clean_text = re.sub(r'[\u200B-\u200D\uFEFF]', '', str(text))
    # তারিখ/সময় (যেমন 2026-11-04 11:51:51) যেন ভুল করে OTP (যেমন 2026) হিসেবে না ধরা হয়
    clean_text = re.sub(r'\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\b', ' ', clean_text)
    clean_text = re.sub(r'\b\d{1,2}[-/.]\d{1,2}[-/.]\d{4}\b', ' ', clean_text)
    clean_text = re.sub(r'\b\d{1,2}:\d{2}:\d{2}\b', ' ', clean_text)
    clean_text = re.sub(r'\d{4}[-/.]\d{1,2}[-/.]\d{1,2}[T ]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?Z?', ' ', clean_text)
    clean_text = re.sub(r'\b\d{1,2}:\d{2}\b', ' ', clean_text)
    _mon = r'(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?'
    clean_text = re.sub(rf'\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_mon}\s*,?\s*\d{{4}}\b', ' ', clean_text, flags=re.I)
    clean_text = re.sub(rf'\b{_mon}\s+\d{{1,2}}(?:st|nd|rd|th)?\s*,?\s*\d{{4}}\b', ' ', clean_text, flags=re.I)

    # 1. Keyword-based extraction — মেসেজে স্পষ্ট "code:"/"otp:" ইত্যাদি লেখা থাকলে সেটাই
    #    সবচেয়ে নির্ভরযোগ্য আসল OTP, তাই ফোন নাম্বার/অন্য সংখ্যার চেয়ে এটাকে আগে চেক করা হয়
    #    (আগে multi-part চেক আগে হতো বলে "+1 415-237-0403" এর ভেতরের "415-237" কে ভুল করে
    #    OTP ধরে ফেলতো, যদিও মেসেজে "Your code: 6284" স্পষ্ট লেখা থাকতো)
    otp_keywords = ['code', 'is', 'otp', 'pin', 'verification', 'auth', 'رمز', 'your code', 'код', 'kod', 'kode', 'codigo', 'código', 'código', 'รหัส', 'コード', '코드', 'mã']
    keywords_pattern = '|'.join(otp_keywords)
    keyword_match = re.search(rf'(?:{keywords_pattern})\s*(?:is|:|-|=)?\s*([a-z0-9]{{4,10}})', clean_text, re.I)
    if keyword_match and keyword_match.group(1).isdigit():
        return keyword_match.group(1)
        
    keyword_match_rev = re.search(rf'([a-z0-9]{{4,10}})\s*(?:is your|is the|code)', clean_text, re.I)
    if keyword_match_rev and keyword_match_rev.group(1).isdigit():
        return keyword_match_rev.group(1)

    # 2. Google OTP
    g_match = re.search(r'G-(\d{6})', clean_text, re.IGNORECASE)
    if g_match: return g_match.group(1)

    # 3. Multi-part OTPs (e.g. 123-456 or 809-761) — তবে ফোন নাম্বারের অংশ (যেমন +1 415-237-0403)
    #    যেন ভুল করে OTP হিসেবে না ধরা হয়, তাই ম্যাচের ঠিক আগে/পরে আরও digit/dash/+ থাকলে
    #    (মানে এটা আসলে একটা লম্বা ফোন নাম্বারের টুকরো) সেই ম্যাচ বাদ দেওয়া হয়
    for m in re.finditer(r'(\d{3}[-\s]+\d{3})|(\d{2}[-\s]+\d{2}[-\s]+\d{2})', clean_text):
        start, end = m.span()
        before = clean_text[max(0, start - 2):start]
        after = clean_text[end:end + 2]
        if re.search(r'[+\d-]', before) or re.search(r'^[-\s]*\d', after):
            continue  # এটা সম্ভবত ফোন নাম্বারের অংশ, OTP না
        return m.group(0).replace(" ", "")

    # 4. Digit sequences fallback
    digit_matches = re.findall(r'(?<!\d)\d{4,8}(?!\d)', clean_text)
    if digit_matches:
        _non_year = [d for d in digit_matches if not re.fullmatch(r'(?:19|20)\d\d', d)]   # 2026 যেন বছর হিসেবে OTP না হয়
        return (_non_year or digit_matches)[0]

    return None

def extract_otp_or_link(text):
    """আগে শুধু OTP কোড খুঁজতো, কোড না পেলে বাদ দিয়ে দিত।
    এখন কোড না পেলে মেসেজে কোনো লিংক (URL) আছে কিনা খুঁজবে — থাকলে সেটাকেই OTP-এর জায়গায় ব্যবহার করা হবে
    (বাটনে ওই লিংকটাই বসবে, আর রিওয়ার্ডও দেওয়া হবে, কারণ মেসেজে কাজের কিছু একটা পাওয়া গেছে)।
    কোনোটাই না পেলে খালি স্ট্রিং ফেরত দেয় ("No Otp" হিসেবে দেখানো হবে, রিওয়ার্ড ছাড়া)।"""
    code = extract_otp_code(text)
    if code:
        return code
    link_match = re.search(r'https?://\S+', str(text))
    if link_match:
        return link_match.group(0).rstrip(').,!/')
    return ""

def parse_panel_response(response_text, p_config=None):
    results = []
    p_type = p_config.get("type", "API Panel") if p_config else "API Panel"
    
    n_col_name = p_config.get("num_col_name", "number").lower() if p_config else "number"
    m_col_name = p_config.get("msg_col_name", "message").lower() if p_config else "message"
    n_idx = int(p_config.get("num_col_idx", 1)) - 1 if p_config and p_config.get("num_col_idx") else 1
    m_idx = int(p_config.get("msg_col_idx", 2)) - 1 if p_config and p_config.get("msg_col_idx") else 2
    try:
        cli_idx = int(p_config.get("cli_col_idx")) - 1 if p_config and p_config.get("cli_col_idx") else None
    except (ValueError, TypeError):
        cli_idx = None

    if p_type == "Auto Captcha Panel":
        try:
            soup = BeautifulSoup(response_text, 'html.parser')
            tables = soup.find_all('table')
            
            for table in tables:
                rows = table.find_all('tr')
                if not rows: continue
                
                # 🌟 Option 1 + Smart HTML Detection: Find correct position using column name and user-given serial
                final_n_idx = n_idx
                final_m_idx = m_idx
                
                # Check first row (Header) and match actual column serial
                header_cells = rows[0].find_all(['th', 'td'])
                for i, cell in enumerate(header_cells):
                    c_text = cell.get_text(strip=True).lower()
                    if n_col_name in c_text: final_n_idx = i
                    if m_col_name in c_text: final_m_idx = i

                for row in rows:
                    cols = row.find_all(['td', 'th'])
                    
                    # Will not take data from header rows (where all th exist)
                    if all(c.name == 'th' for c in cols): continue
                    
                    if len(cols) > max(final_n_idx, final_m_idx):
                        # Extract text from HTML table
                        num_text = cols[final_n_idx].get_text(separator=" ", strip=True)
                        msg_text = cols[final_m_idx].get_text(separator=" ", strip=True)
                        
                        clean_num = re.sub(r'\D', '', num_text)
                        
                        # Ensure number is actually 5-18 digits (to avoid random text)
                        if clean_num and 5 <= len(clean_num) <= 18:
                            otp = extract_otp_or_link(msg_text)
                            # 🌟 OTP/লিংক কোনোটাই না থাকলেও মেসেজ বাদ দেওয়া হবে না ("No Otp" হিসেবে দেখানো হবে)
                            if len(msg_text) > 4:
                                svc_val = clean_client_name(cols[cli_idx].get_text(separator=" ", strip=True)) if (cli_idx is not None and 0 <= cli_idx < len(cols)) else ""
                                results.append({"number": clean_num, "message": msg_text, "otp": otp, "service": svc_val})
        except Exception as e:
            print(f"⚠️ Panel HTML parse error: {e}")
    else:
        try:
            data = json.loads(response_text)
            temp_results = []
            
            def process_item(item):
                pot_nums_list = []
                pot_msg = None
                pot_msg_has_otp = False
                pot_service = ""
                values = []
                msg_from_key = False
                
                if isinstance(item, dict):
                    # 1. First try searching by known JSON Key (e.g.: num, phone, sms)
                    lower_keys = {str(k).lower(): v for k, v in item.items()}
                    # 🌟 "cli" (বা client/service/app_name) কী থেকে সার্ভিসের নাম
                    for k in _CLIENT_KEYS:
                        if k in lower_keys and not isinstance(lower_keys[k], (dict, list)):
                            cand = clean_client_name(lower_keys[k])
                            if cand:
                                pot_service = cand
                                break
                    for k in ["number", "num", "phone", "msisdn", "sender"]:
                        if k in lower_keys:
                            clean_val = re.sub(r'\D', '', str(lower_keys[k]))
                            if 5 <= len(clean_val) <= 18:
                                if clean_val not in pot_nums_list: pot_nums_list.append(clean_val)
                    for k in ["message", "msg", "sms", "content", "text"]:
                        if k in lower_keys:
                            val = str(lower_keys[k])
                            if len(val) > 4:
                                pot_msg = val
                                pot_msg_has_otp = bool(extract_otp_code(val))
                                msg_from_key = True
                                break
                    values = list(item.values())
                elif isinstance(item, list):
                    values = item

                # 2. If not found by Key, then Smart Blind Scan (check all values)
                for v in values:
                    if isinstance(v, (dict, list)) or v is None: continue
                    v_str = str(v).strip()
                    
                    # Number Detection: 7 to 18 digits
                    clean_v = re.sub(r'\D', '', v_str)
                    if 7 <= len(clean_v) <= 18 and not re.search(r'[a-zA-Z]', v_str):
                        # Logic to skip Date/Time/IP
                        if not re.search(r'\d{4}[-/]\d{2}[-/]\d{2}', v_str) and not re.search(r'\d{2}:\d{2}:\d{2}', v_str) and "." not in v_str:
                            if clean_v not in pot_nums_list:
                                pot_nums_list.append(clean_v)
                    
                    # Message Detection: more than 5 characters and not just numbers
                    # আগে শুধু OTP-ওয়ালা মেসেজকেই "মেসেজ" ধরা হতো — এখন OTP-বিহীন মেসেজও প্রার্থী হিসেবে রাখছি (নিচে প্রায়োরিটি ঠিক করা হয়েছে)
                    if len(v_str) > 4 and not v_str.isdigit() and not msg_from_key:   # "message/content" কী পাওয়া গেলে অন্য ফিল্ড (যেমন time) দিয়ে বদলাব না
                        has_otp_here = bool(extract_otp_code(v_str))
                        if pot_msg is None:
                            pot_msg = v_str
                            pot_msg_has_otp = has_otp_here
                        elif has_otp_here and not pot_msg_has_otp:
                            # OTP-ওয়ালা মেসেজ পেলে সেটাকেই প্রাধান্য দেওয়া হবে OTP-বিহীন মেসেজের চেয়ে
                            pot_msg = v_str
                            pot_msg_has_otp = True
                        elif has_otp_here == pot_msg_has_otp and len(v_str) > len(pot_msg):
                            pot_msg = v_str
                                
                # 🌟 3. Multiple Numbers Logic (User Priority > Second Number > First Number)
                pot_num = None
                if pot_nums_list:
                    matched_user_num = None
                    for n in pot_nums_list:
                        # Check if this number exists in user assigned number list
                        if n in nexa_assigned_numbers or any(n in str(key) for key in nexa_assigned_numbers.keys()):
                            matched_user_num = n
                            break
                    
                    if matched_user_num:
                        pot_num = matched_user_num
                    elif len(pot_nums_list) >= 2:
                        pot_num = pot_nums_list[1] # If not with user, directly take the second number
                    else:
                        pot_num = pot_nums_list[0]
                            
                if pot_num and pot_msg:
                    otp = extract_otp_or_link(pot_msg)
                    # 🌟 OTP/লিংক কোনোটাই না থাকলেও বাদ দেওয়া হবে না — result এ যোগ হবে
                    temp_results.append({"number": pot_num, "message": pot_msg, "otp": otp, "service": pot_service})
                        
            def traverse_json(node):
                if isinstance(node, list):
                    if len(node) > 0 and not isinstance(node[0], (dict, list)):
                        # It's a flat list representing one record
                        process_item(node)
                    for child in node:
                        if isinstance(child, (dict, list)):
                            traverse_json(child)
                elif isinstance(node, dict):
                    process_item(node)
                    for val in node.values():
                        if isinstance(val, (dict, list)):
                            traverse_json(val)

            traverse_json(data)
            
            # Remove duplicates
            seen = set()
            for r in temp_results:
                uid = f"{r['number']}_{r['otp'] or r['message'][:40]}"
                if uid not in seen:
                    seen.add(uid)
                    results.append(r)
        except: pass
        
    return results

# 🌟 Advanced Automated Background Captcha Solver 🌟
def attempt_auto_login(p, idx):
    login_url = p.get("login_url", "").strip()
    if not login_url.startswith("http"):
        login_url = "http://" + login_url
        
    if not login_url.lower().endswith('/login') and not login_url.lower().endswith('.php'):
        login_url = f"{login_url.rstrip('/')}/login"
        
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'
    })
    
    try:
        res = session.get(login_url, timeout=15)
        soup = BeautifulSoup(res.text, 'html.parser')
        all_text = res.text
        
        # 1. SOLVE CAPTCHA (Exact bot 3.py logic)
        captcha_match = re.search(r'(\d+\s*[\+\-\*]\s*\d+)\s*[=\?:]', all_text)
        if not captcha_match:
            captcha_match = re.search(r'what is\s*(\d+\s*[\+\-\*]\s*\d+)', all_text, re.I)
        if not captcha_match:
            elements = soup.find_all(["label", "div", "span", "p", "strong"])
            for el in elements:
                txt = el.get_text(separator=" ", strip=True)
                if any(op in txt for op in ["+", "-", "*"]):
                    m = re.search(r'(\d+\s*[\+\-\*]\s*\d+)', txt)
                    if m:
                        captcha_match = m
                        break
                        
        captcha_text = captcha_match.group(1) if captcha_match else "0 + 0"
        answer = "0"
        m2 = re.search(r'(\d+)\s*([\+\-\*])\s*(\d+)', captcha_text)
        if m2:
            a, op, b = int(m2.group(1)), m2.group(2), int(m2.group(3))
            if op == '+': answer = str(a + b)
            elif op == '-': answer = str(a - b)
            elif op == '*': answer = str(a * b)

        # 2. FIND FORM
        form = soup.find("form")
        if not form:
            p["login_status"] = "❌ No login form found"
            return False
            
        action = form.get("action")
        from urllib.parse import urljoin, urlparse, parse_qs
        post_url = urljoin(login_url, action) if action else login_url

        form_data = {}
        for hidden in form.find_all("input", type="hidden"):
            name = hidden.get("name")
            if name: form_data[name] = hidden.get("value") or ""
        
        def _fmatch(keywords):
            def _check(val):
                if not val: return False
                v = val.lower()
                return any(k in v for k in keywords)
            return _check

        user_input = (
            form.find("input", {"name": _fmatch(["user", "email", "id"])}) or
            form.find("input", {"type": "text", "placeholder": _fmatch(["user", "email"])}) or
            form.find("input", {"type": "text"})
        )

        pass_input = (
            form.find("input", {"name": _fmatch(["pass", "password", "passwd"])}) or
            form.find("input", {"type": "password"})
        )

        captcha_input = (
            form.find("input", {"placeholder": _fmatch(["answer", "ans", "code", "verification", "value", "captcha"])}) or
            form.find("input", {"name": _fmatch(["ans", "captcha", "ver", "code"])})
        )
        
        user_field = user_input.get("name") if user_input else "username"
        pass_field = pass_input.get("name") if pass_input else "password"
        captcha_field = captcha_input.get("name") if captcha_input else "answer"

        form_data[user_field] = p.get("username", "")
        form_data[pass_field] = p.get("password", "")
        if captcha_input and captcha_field:
            form_data[captcha_field] = answer

        # 3. SUBMIT
        login_req = session.post(post_url, data=form_data, allow_redirects=True, timeout=15)
        
        # 4. VERIFY (Exact bot 3.py check logic)
        msg_link = p.get("msg_link", "").strip()
        if not msg_link.startswith("http") and msg_link != "":
            msg_link = "http://" + msg_link
            
        check_url = msg_link if msg_link else f"{login_url.split('/login')[0]}/client/SMSCDRStats"
        
        check_res = session.get(check_url, timeout=10)
        
        login_success_keywords = [
            'logout', 'log out', 'signout', 'sign out',
            'sms reports', 'dashboard', 'cdrs',
            'welcome', 'profile', 'panel', 'inbox',
            'number', 'report', 'home', 'account',
            'client', 'smscdr', 'numberpanel'
        ]
        combined_text = (login_req.text + check_res.text).lower()
        if any(kw in combined_text for kw in login_success_keywords):
            panel_sessions[idx] = session
            p["login_status"] = "✅ Active & Fetching"
            return True
        else:
            # Show detected field names to help debug
            uf = user_input.get("name") if user_input else "NOT FOUND"
            pf = pass_input.get("name") if pass_input else "NOT FOUND"
            cf = captcha_input.get("name") if captcha_input else "none"
            p["login_status"] = f"❌ Login Failed (fields: user={uf}, pass={pf}, captcha={cf})"
            return False
            
    except Exception as e:
        p["login_status"] = f"❌ Error: {str(e)[:50]}"
        
    return False

PANEL_POLL_SECONDS = 1    # প্যানেল কতক্ষণ পরপর চেক হবে (আগে ৩ সেকেন্ড ছিল)
_otp_dedupe_lock = threading.Lock()    # একাধিক প্যানেল-থ্রেড একই OTP দুইবার না ধরার জন্য
_traffic_lock = threading.Lock()

def panel_monitor_thread(only_idx=None):
    """only_idx দিলে শুধু ওই নম্বরের প্যানেল দেখে (প্রতিটা প্যানেলের নিজস্ব থ্রেড — একটা ধীর হলে অন্যগুলো আটকায় না)।"""
    global processed_otps, recent_traffic, panel_sessions, panel_warmup_done
    first_run = True
    warmed_panels = set()  # যে প্যানেলের প্রথম সফল ফেচে পুরনো OTP স্কিপ হয়ে গেছে
    while True:
        try:
            for idx, p in enumerate(bot_settings.get("panels", [])):
                if only_idx is not None and idx != only_idx:
                    continue
                if p.get("status") == "ON":
                    
                    if p.get("type") == "Auto Captcha Panel":
                        sess = panel_sessions.get(idx)
                        
                        if not sess:
                            now = time.time()
                            if now - p.get("last_login_attempt", 0) < 30: 
                                continue 
                            p["last_login_attempt"] = now
                            
                            success = attempt_auto_login(p, idx)
                            save_db() # Save login status text to show in settings
                            if not success:
                                continue 
                            sess = panel_sessions.get(idx)
                            
                        try:
                            # 🌟 auto sessions with sAjaxSource and Fallback HTML Parser
                            parsed_data, res_text = fetch_cpt_panel_cdrs(p, sess, p["msg_link"])
                            p["login_status"] = "✅ Active & Fetching"
                        except Exception as e:
                            p["login_status"] = "❌ Session Expired (Retrying...)"
                            del panel_sessions[idx]
                            save_db()
                            continue

                    elif p.get("api_url") or p.get("full_api_url"): 
                        full_url = p.get("full_api_url", "").strip()
                        url = p.get("api_url", "").strip()
                        token = p.get("token", "").strip()
                        if not full_url and not url: continue
                        
                        urls_to_try = []
                        if full_url:
                            urls_to_try.append(full_url)
                        else:
                            if "{token}" in url or "{key}" in url:
                                urls_to_try.append(url.replace("{token}", token).replace("{key}", token))
                            elif "token=" in url or "key=" in url:
                                urls_to_try.append(url)
                            else:
                                sep = '&' if '?' in url else '?'
                                urls_to_try.append(f"{url}{sep}token={token}")
                                urls_to_try.append(f"{url}{sep}key={token}&start=0")
                                urls_to_try.append(f"{url}{sep}key={token}")
                            
                        parsed_data = []
                        # 🌟 Browser Bypass (403 Forbidden Fix)
                        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'}
                        # 🌟 Zenex Network requires the API key via a "mapikey" header, not a URL param
                        zenex_target = full_url or url
                        if "zenexnetwork.com" in zenex_target:
                            zenex_key = token
                            if not zenex_key:
                                try:
                                    zenex_key = parse_qs(urlparse(zenex_target).query).get('key', [''])[0]
                                except Exception:
                                    zenex_key = ""
                            if zenex_key:
                                headers['mapikey'] = zenex_key
                        for try_url in urls_to_try:
                            try:
                                res = requests.get(try_url, headers=headers, timeout=10)
                                parsed_data = parse_panel_response(res.text, p)
                                if parsed_data:
                                    if not full_url and try_url != url and token:
                                        p["api_url"] = try_url.replace(token, "{token}")
                                        save_db()
                                    break
                            except: continue
                        if not parsed_data: continue
                    elif p.get("type") == "VoltX Panel":
                        # 🌟 VoltX SMS API Panel Monitoring
                        parsed_data = []
                        base_url = p.get("base_url", "").strip()
                        api_key = p.get("api_key", "").strip()
                        if not base_url or not api_key:
                            continue
                        getmsg_url = p.get("getmsg_url", "").strip() or f"{base_url.rstrip('/')}/success-otp"
                        headers_vx = {"Content-Type": "application/json", "mauthapi": api_key}
                        try:
                            otp_res = requests.get(getmsg_url, headers=headers_vx, timeout=15)
                            if otp_res.status_code == 200:
                                otp_data = otp_res.json()
                                otps = otp_data.get("data", {}).get("otps", [])
                                if not isinstance(otps, list):
                                    continue
                                if "lastSeenGetnumIds" not in p or not isinstance(p["lastSeenGetnumIds"], list):
                                    p["lastSeenGetnumIds"] = []
                                is_initial = len(p["lastSeenGetnumIds"]) == 0
                                updated = False
                                for item in otps:
                                    unique_key = str(item.get("otp_id", ""))
                                    msg_body = str(item.get("message", "")).strip()
                                    raw_num = str(item.get("number", ""))
                                    if unique_key and msg_body and unique_key not in p["lastSeenGetnumIds"]:
                                        p["lastSeenGetnumIds"].append(unique_key)
                                        updated = True
                                        if not is_initial:
                                            parsed_data.append({"number": raw_num, "otp": extract_otp_or_link(msg_body), "message": msg_body, "service": next((str(item.get(_k)) for _k in _CLIENT_KEYS if item.get(_k)), "")})
                                if len(p["lastSeenGetnumIds"]) > 300:
                                    p["lastSeenGetnumIds"] = p["lastSeenGetnumIds"][-300:]
                                if updated:
                                    save_db()
                                if not parsed_data:
                                    continue
                            else:
                                continue
                        except Exception as e:
                            continue

                    else:
                        continue
                    
                    if p.get("type") != "Auto Captcha Panel" and p.get("type") != "VoltX Panel":
                        limit = p.get("records", 0)
                        if limit > 0: parsed_data = parsed_data[:limit]
                        
                    # Per-panel warmup: naye panel ke purane OTPs skip karo
                    _pkey = f"{idx}_{p.get('name','')}"
                    panel_needs_warmup = p.get("needs_warmup", False) or (_pkey not in warmed_panels)
                    warmed_panels.add(_pkey)
                    for item in parsed_data:
                        num = item["number"]
                        otp = item["otp"]
                        msg_text = item["message"]
                        unique_id = f"{num}_{otp or msg_text[:40]}"
                        
                        with _otp_dedupe_lock:
                            _is_new_otp = unique_id not in processed_otps
                            if _is_new_otp:
                                _track_processed_otp(unique_id)
                        if _is_new_otp:
                            
                            # Warmup: first run ya naye panel ke purane OTPs skip karo
                            if first_run or panel_needs_warmup:
                                continue
                                 
                            char, iso = get_flag_and_code(num)
                            app_full_name, prem_app_html = resolve_service_info(p.get("name", "Panel"), msg_text, item.get("service", ""))
                            current_time = time.time()
                            
                            with _traffic_lock:
                                recent_traffic = [t for t in recent_traffic if current_time - t.get("time", 0) <= 3600]
                                recent_traffic.append({
                                    "service": app_full_name,
                                    "iso": iso,
                                    "flag": char,
                                    "number": num,
                                    "time": current_time
                                })
                                _note_today_traffic(app_full_name, iso)
                            # Save to local file
                            save_db()  # non-blocking, debounced
                                 
                            display_num = f"+{num}" if not str(num).startswith("+") else str(num)
                            lang = detect_language(msg_text)
                            
                            owners = []
                            clean_api_num = str(num).replace("+", "").replace(" ", "").replace("-", "").strip()
                            
                            # 🌟 ALGORITHM FIX: Find owner directly from Active Sessions 
                            # (Because number gets deleted from Local Stock as soon as it is Assigned)
                            for uid, session_data in (user_active_sessions.items() if clean_api_num else []):
                                for act_num in session_data.get("nums", []):
                                    act_clean = str(act_num).replace("+", "").replace(" ", "").replace("-", "").strip()
                                    if act_clean == clean_api_num or (len(act_clean) >= 8 and act_clean.endswith(clean_api_num[-8:])) or (len(clean_api_num) >= 8 and clean_api_num.endswith(act_clean[-8:])):
                                        owners.append(uid)
                                        break
                                        
                            # Check in Nexa as backup 
                            if not owners:
                                for nexa_n, n_owner in (nexa_assigned_numbers.items() if clean_api_num else []):
                                    clean_nexa = str(nexa_n).replace("+", "").replace(" ", "").replace("-", "").strip()
                                    if clean_nexa == clean_api_num or (len(clean_nexa) >= 8 and clean_nexa.endswith(clean_api_num[-8:])) or (len(clean_api_num) >= 8 and clean_api_num.endswith(clean_nexa[-8:])):
                                        owners.append(n_owner)
                                        
                            if not owners and clean_api_num:
                                _ro = _find_released_owner(clean_api_num)
                                if _ro: owners.append(_ro)
                            owners = list(set(owners))
                            
                            first_owner = owners[0] if owners else None
                            masked = mask_number(display_num, user_id=first_owner).replace("♾", '<tg-emoji emoji-id="5208575460551710333">🟢</tg-emoji>')
                            
                            display_msg = build_forward_text(display_num, iso, prem_app_html, masked, lang, msg_text)
                            
                            # Service-এর premium emoji ID বের করছি
                            _svc_upper = app_full_name.upper() if app_full_name else ""
                            _apps_db = bot_settings.get("premium_apps", {})
                            _svc_emoji_id = None
                            for _k, _v in _apps_db.items():
                                if _k in _svc_upper or _svc_upper in _k:
                                    _svc_emoji_id = _v.get("id")
                                    break
                            
                            def _fw_job(_fws=list(bot_settings["fw_groups"]), display_msg=display_msg, otp=otp, msg_text=msg_text, _dn=display_num, _iso=iso, _an=app_full_name, _ow=first_owner):
                                for fw in _fws:
                                    _otp_btn_text = otp if otp else "No Otp"
                                    _otp_copy_text = otp if otp else msg_text
                                    kb = build_forward_table_kb(_dn, _iso, msg_text, otp, _an, _ow)
                                    _get_num_btn = {"text": "Number  Bot", "_raw": True, "icon_custom_emoji_id": "5352899869369446268", "url": f"https://t.me/{BOT_USERNAME.lstrip('@')}", "style": "primary"}
                                    _method_btn = {"text": "Main channel", "_raw": True, "icon_custom_emoji_id": "5210956306952758910", "url": "https://t.me/terxo_update", "style": "primary"}
                                    kb.append([_method_btn, _get_num_btn])
                                    for btn in fw.get("buttons", []):
                                        b_obj = {"text": btn["text"], "url": btn["url"]}
                                        kb.append([b_obj])
                                    res = _send_fw(fw["chat_id"], display_msg, kb)
                                    if not res.get("ok"):
                                        print(f"❌ Group send failed [{fw['chat_id']}]: {res.get('description', 'Unknown error')}")
                            _fwd_executor.submit(_fw_job)  # গ্রুপে পাঠানো ব্যাকগ্রাউন্ডে — ইউজারের ইনবক্সে OTP আটকে থাকে না
                            
                            for owner_id in owners:
                                _prog = _next_prog(owner_id, display_num) if owner_id else 1
                                _rw = _reward_limited(display_num, iso, app_full_name, _prog)
                                inbox_msg = build_inbox_otp_text(display_num, lang, app_full_name, prem_app_html, owner_id, _rw, iso=iso, prog=_prog)
                                _otp_btn_text = otp if otp else "No Otp"
                                _otp_copy_text = otp if otp else msg_text
                                inbox_kb = build_inbox_otp_kb(otp, _otp_copy_text, _rw)
                                
                                # Reward addition logic (দেশ + সার্ভিস ভিত্তিক Country Price থাকলে সেটা, নাহলে সাধারণ otp_reward) — OTP/লিংক থাকুক বা না থাকুক (No Otp), মেসেজ আসলেই টাকা যোগ হবে
                                reward = _rw
                                if reward > 0:
                                    _lb_add_earn(owner_id, reward); update_balance(owner_id, reward)
                                
                                send_message(owner_id, inbox_msg, reply_markup={"inline_keyboard": inbox_kb})
                                _increment_local_user(owner_id, "total_otps", 1)
                            try:
                                clean_num = str(num).replace("+", "").replace(" ", "").replace("-", "").strip()
                                _track_otp_received(clean_num)
                            except: pass
        except Exception as e:
            print(f"⚠️ Panel monitor error: {str(e)[:80]}")
        if first_run:
            first_run = False
            panel_warmup_done = True
            print("🧹 Panel warmup done — old OTPs skipped, now processing new ones only.")
        # Per-panel warmup complete — flag hatao
        for _pi, p in enumerate(bot_settings.get("panels", [])):
            if only_idx is not None and _pi != only_idx:
                continue
            if p.get("needs_warmup"):
                p["needs_warmup"] = False
                save_db()
                print(f"🧹 Panel '{p.get('name')}' warmup done — old OTPs skipped.")
        time.sleep(PANEL_POLL_SECONDS)

_panel_threads = {}
def panel_monitor_manager():
    """প্রতিটা প্যানেলের জন্য আলাদা থ্রেড চালু রাখে; নতুন প্যানেল যোগ হলে তার থ্রেডও চালু করে।"""
    while True:
        try:
            for _i in range(len(bot_settings.get("panels", []))):
                _t = _panel_threads.get(_i)
                if _t is None or not _t.is_alive():
                    _t = threading.Thread(target=panel_monitor_thread, args=(_i,), daemon=True)
                    _panel_threads[_i] = _t
                    _t.start()
        except Exception as _e:
            print(f"⚠️ panel manager error: {str(_e)[:80]}", flush=True)
        time.sleep(5)

# ==========================================
# User Management
# ==========================================
# 🌟 (আগে এখানে একটা এক্সট্রা cache layer ছিল — ঝুঁকি কমাতে বাদ দেওয়া হলো,
#     এখন সরাসরি local_users_db থেকে প্রতিবার তাজা ডাটা আনা হয়)
def get_user(user_id):
    return _get_local_user(user_id)

def update_balance(user_id, amount):
    _increment_local_user(user_id, "balance", float(amount))

def add_referral(inviter_id, new_user_id):
    u_data = _get_local_user(new_user_id)
    if not u_data.get("ref_paid"):
        _update_local_user(new_user_id, {"referred_by": inviter_id, "ref_paid": True})
        reward = bot_settings.get("refer_reward", 0.2)
        update_balance(inviter_id, reward)
        _increment_local_user(inviter_id, "total_refers", 1)
        
        ref_msg = (
            f"{PEM['gift']} <b>New Referral !</b>\n"
            f"------------------\n"
            f"\U0001f525 <b>You Received {reward} INR</b>\n"
            f"------------------\n"
            f"{PEM['user']} <b>From User ID:</b> <code>{new_user_id}</code>"
        )
        send_message(inviter_id, render_body_text(ref_msg))

# ==========================================
# UI Keyboards & Menu Builders
# ==========================================
def get_cancel_kb():
    return {"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "cancel_state", "style": "danger"}]]}

def main_menu(user_id):
    _traffic_btn = {"text": "TRAFFIC", "icon_custom_emoji_id": "6206515969385308049", "style": "success"}
    _wu = _webapp_url()
    if _wu:
        _traffic_btn["web_app"] = {"url": _wu}   # চাপলে সরাসরি Mini App খুলবে
    _top_btn = {"text": "TOP USERS", "icon_custom_emoji_id": "5260300812554364652", "style": "success"}
    _lbu = _lb_url_for(user_id)
    if _lbu:
        _top_btn["web_app"] = {"url": _lbu}   # চাপলে সরাসরি লিডারবোর্ড Mini App খুলবে
    kb = [
        [
            {"text": "GET NUMBER", "icon_custom_emoji_id": "6204108584381322968", "style": "primary"}
        ],
        [
            _traffic_btn,
            _top_btn
        ],
        [
            {"text": "REFER", "icon_custom_emoji_id": "5814575623527469396", "style": "success"},
            {"text": "WITHDRAWAL", "icon_custom_emoji_id": "6190336264940559752", "style": "success"}
        ],
        [
            {"text": "SUPPORT", "icon_custom_emoji_id": "6206495649895028694", "style": "primary"}
        ]
    ]
    if is_admin(user_id): 
        kb.append([{"text": "Admin Panel", "icon_custom_emoji_id": "5420155432272438703", "style": "danger"}])
    return {"keyboard": kb, "resize_keyboard": True}

def get_admin_text():
    users_count = len(all_known_users) # 🌟 Zero Cost User Count!
    total_files = len(number_batches)
    available_nums = sum(len(b["numbers"]) for b in number_batches.values())

    txt = f"""
{PEM['admin']} <b>ADMIN CONTROL PANEL</b> {PEM['admin']}
━━━━━━━━━━━━━━━━━━

{PEM['graph']} <b>DATABASE OVERVIEW</b>
— — — — — — — — — —
{PEM['user']} Users      » {users_count}
{PEM['file']} Files      » {total_files}
{PEM['num']} Numbers    » {total_uploaded_stats}
{PEM['ok']} Assigned   » {total_assigned_stats}
{PEM['rocket']} Available  » {available_nums}

{PEM['graph']} <b>STOCK LEVEL</b>
— — — — — — — — — —
[██████░░░░░░░░░] {available_nums} free
"""
    return render_body_text(txt)

def admin_panel_keyboard():
    return {"inline_keyboard": [
        [{"text": "LEADER BOARD SYSTEM", "icon_custom_emoji_id": "5353032893096567467", "callback_data": "lb_main", "style": "success"}],
        [{"text": "Upload Number", "icon_custom_emoji_id": "5353001161878182134", "callback_data": "upload_num", "style": "primary"},
         {"text": "Delete files", "icon_custom_emoji_id": "5422557736330106570", "callback_data": "delete_files", "style": "danger"}],
        [{"text": "Broadcast", "icon_custom_emoji_id": "5789428375261023681", "callback_data": "broadcast_msg", "style": "success"},
         {"text": "System", "icon_custom_emoji_id": "5420155432272438703", "callback_data": "system_settings", "style": "primary"}],
        [{"text": "Used (OTP Received)", "icon_custom_emoji_id": "5352694861990501856", "callback_data": "show_used", "style": "success"},
         {"text": "Unused (No OTP)", "icon_custom_emoji_id": "5352597830089347330", "callback_data": "show_unused", "style": "success"}],
        [{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]
    ]}

def system_settings_keyboard():
    return {"inline_keyboard": [
        [{"text": "Nexa Control", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "nexa_control", "style": "success"}],
        [{"text": "Force Join System", "icon_custom_emoji_id": "5420517437885943844", "callback_data": "manage_fj", "style": "primary"},
         {"text": "Admin Management", "icon_custom_emoji_id": "5420145051336485498", "callback_data": "manage_admins", "style": "danger"}],
        [{"text": "OTP Group", "icon_custom_emoji_id": "5190447043545438788", "callback_data": "manage_otp_groups", "style": "danger"},
         {"text": "User Management", "icon_custom_emoji_id": "5193063022226086560", "callback_data": "user_management", "style": "primary"}], 
        [{"text": "Panel MANAGEMENT", "icon_custom_emoji_id": "5336879280578138635", "callback_data": "manage_panels", "style": "danger"},
         {"text": "Subscription", "icon_custom_emoji_id": "5190899075968441286", "callback_data": "dummy_alert", "style": "success"}],
        [{"text": "Shuvo Control", "icon_custom_emoji_id": "5193100774988617665", "callback_data": "abhi_control", "style": "primary"},
         {"text": "Premium Emoji", "icon_custom_emoji_id": "5352552689983067014", "callback_data": "manage_emojis", "style": "success"}],
        [{"text": "Menu Design", "icon_custom_emoji_id": "5190751148704833975", "callback_data": "menu_design_list", "style": "primary"},
         {"text": "Test", "icon_custom_emoji_id": "5190781475468915802", "callback_data": "test_message_flow", "style": "primary"}], 
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]
    ]}

def get_user_management_text():
    # 🌟 Fast & Free User Management Stats!
    total = len(all_known_users)
    
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    txt = f"""➖➖➖➖➖➖➖➖
《 👋 USER VIEW 》
➖➖➖➖➖➖➖➖
📊 LIVE STATISTICS:
➖➖➖➖➖➖➖➖
🫂 TOTAL USERS: {total}
✅ VERIFIED USERS: (Hidden to save DB Cost)
🚫 BANNED USERS: (Hidden to save DB Cost)
➖➖➖➖➖➖➖➖
⌛ UPDATED: {now_str}"""
    return render_body_text(txt)

def user_management_keyboard():
    return {"inline_keyboard": [
        [{"text": "Manage Balance", "icon_custom_emoji_id": "5190576863226933563", "callback_data": "um_manage_balance", "style": "primary"},
         {"text": "Ban/Unban User", "icon_custom_emoji_id": "5334807341109908955", "callback_data": "um_ban_unban", "style": "danger"}],
        [{"text": "User Profile", "icon_custom_emoji_id": "5352861489541714456", "callback_data": "um_user_profile", "style": "success"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "primary"}]
    ]}

def menu_design_list_keyboard():
    return {"inline_keyboard": [
        [{"text": "Edit /start Menu", "icon_custom_emoji_id": "5395444784611480792", "callback_data": "md_edit_start", "style": "primary"}],
        [{"text": "Edit GET NUMBER", "icon_custom_emoji_id": "5337132498965010628", "callback_data": "md_edit_get_number", "style": "success"}],
        [{"text": "Edit Select Country", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "md_edit_select_country", "style": "primary"}],
        [{"text": "Edit TRAFFIC", "icon_custom_emoji_id": "5353032893096567467", "callback_data": "md_edit_traffic", "style": "primary"},
         {"text": "Edit Refer", "icon_custom_emoji_id": "5420396762189831222", "callback_data": "md_edit_refer", "style": "primary"}],
        [{"text": "Edit WITHDRAWAL", "icon_custom_emoji_id": "5352585194295564660", "callback_data": "md_edit_withdrawal", "style": "danger"},
         {"text": "Edit SUPPORT", "icon_custom_emoji_id": "5420145051336485498", "callback_data": "md_edit_support", "style": "danger"}],
        [{"text": "Reset Defaults", "icon_custom_emoji_id": "5192812028632274956", "callback_data": "md_reset_defaults", "style": "success"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "primary"}]
    ]}

def menu_edit_options_keyboard(menu_key):
    return {"inline_keyboard": [
        [{"text": "Edit Body (Text)", "icon_custom_emoji_id": "5395444784611480792", "callback_data": f"md_text_{menu_key}", "style": "primary"}],
        [{"text": "Edit Inline Buttons", "icon_custom_emoji_id": "5420155432272438703", "callback_data": f"md_btns_{menu_key}", "style": "success"}],
        [{"text": "Back to Menus", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "menu_design_list", "style": "danger"}]
    ]}

def menu_buttons_list_keyboard(menu_key):
    kb = []
    btns = bot_settings["custom_messages"].get(menu_key, {}).get("buttons", [])
    for idx, btn in enumerate(btns):
        kb.append([{"text": f"Del: {btn['text']}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"md_delbtn_{menu_key}_{idx}", "style": "danger"}])
    kb.append([{"text": "Add Inline Button", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"md_addbtn_{menu_key}", "style": "success"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"md_edit_{menu_key}", "style": "primary"}])
    return {"inline_keyboard": kb}

def emoji_settings_keyboard():
    return {"inline_keyboard": [
        [{"text": "Upload Flags (TXT)", "icon_custom_emoji_id": "5353001161878182134", "callback_data": "up_flags_txt", "style": "primary"},
         {"text": "Download Flags", "icon_custom_emoji_id": "5257969839313526622", "callback_data": "dl_flags_txt", "style": "success"}],
        [{"text": "Upload Services (TXT)", "icon_custom_emoji_id": "5353001161878182134", "callback_data": "up_apps_txt", "style": "primary"},
         {"text": "Download Services", "icon_custom_emoji_id": "5257969839313526622", "callback_data": "dl_apps_txt", "style": "success"}],
        [{"text": "Delete All Flags", "icon_custom_emoji_id": "5422557736330106570", "callback_data": "del_all_flags", "style": "danger"},
         {"text": "Add Single Emoji", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_single_emoji", "style": "success"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "danger"}]
    ]}

def fj_settings_keyboard():
    status_text = 'ON' if bot_settings['fj_on'] else 'OFF'
    status_icon = "5352694861990501856" if bot_settings['fj_on'] else "5318840353510408444"
    kb = [[{"text": f"STATUS: {status_text}", "icon_custom_emoji_id": status_icon, "callback_data": "toggle_fj", "style": "primary"}]]
    for idx, entry in enumerate(bot_settings["fj_channels"]):
        info = _get_fj_info(entry)
        ch_type = info.get("type", "channel")
        title = info.get("title", str(info.get("chat_id", "")))
        is_priv = info.get("is_private", False)
        type_tag = "Channel" if ch_type == "channel" else "Group"
        priv_tag = "Private" if is_priv else "Public"
        btn_label = f"{title} [{type_tag} | {priv_tag}]"
        kb.append([{"text": btn_label, "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_fj_{idx}", "style": "danger"}])
    kb.append([{"text": "Add Channel / Group", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_fj", "style": "success"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "primary"}])
    return {"inline_keyboard": kb}

def admin_settings_keyboard():
    kb = []
    for idx, adm in enumerate(bot_settings["admins"]):
        text_btn = f"Owner: {adm}" if adm == OWNER_ID else f"Delete: {adm}"
        icon_id = "5353032893096567467" if adm == OWNER_ID else "5420130255174145507"
        cb_data = "ignore" if adm == OWNER_ID else f"del_adm_{idx}"
        kb.append([{"text": text_btn, "icon_custom_emoji_id": icon_id, "callback_data": cb_data, "style": "danger" if adm != OWNER_ID else "primary"}])
    kb.append([{"text": "Add Admin", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_adm", "style": "success"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "primary"}])
    return {"inline_keyboard": kb}

def otp_groups_list_keyboard():
    kb = [[{"text": "Edit OTP Button Link", "icon_custom_emoji_id": "5420517437885943844", "callback_data": "edit_otp_link", "style": "primary"}]]
    for idx, fg in enumerate(bot_settings["fw_groups"]):
        kb.append([{"text": f"Group: {fg['chat_id']}", "icon_custom_emoji_id": "5193063022226086560", "callback_data": f"manage_fw_{idx}", "style": "primary"}])
    kb.append([{"text": "Add Forward Group", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_fw", "style": "success"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "danger"}])
    return {"inline_keyboard": kb}

def nexa_control_keyboard():
    return {"inline_keyboard": [
        [{"text": "Add Nexa Key", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_nexa_key", "style": "success"},
         {"text": "View/Del Keys", "icon_custom_emoji_id": "5422557736330106570", "callback_data": "view_nexa_keys", "style": "danger"}],
        [{"text": "Manage Nexa Services", "icon_custom_emoji_id": "5192739271886282680", "callback_data": "manage_nexa_srv", "style": "success"}],
        [{"text": "Search Country", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "nexa_search_country", "style": "primary"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "primary"}]
    ]}

def specific_fw_group_keyboard(idx):
    group = bot_settings["fw_groups"][idx]
    kb = []
    for b_idx, btn in enumerate(group.get("buttons", [])):
        kb.append([{"text": f"Del: {btn['text']}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_fwbtn_{idx}_{b_idx}", "style": "danger"}])
    
    kb.append([{"text": "Add Inline Button", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"add_fwbtn_{idx}", "style": "success"}])
    kb.append([{"text": "Delete Entire Group", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"del_fw_{idx}", "style": "danger"}])
    kb.append([{"text": "Back to Groups", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_otp_groups", "style": "primary"}])
    return {"inline_keyboard": kb}

def abhi_control_keyboard():
    w_status = "ON" if bot_settings["withdraw_on"] else "OFF"
    sup_status = "ON" if bot_settings.get("support_link") else "OFF"
    grp_status = "ON" if bot_settings.get("w_group") else "OFF"
    tt_status = "ON" if bot_settings.get("tiktok_otp_money", True) else "OFF"
    _fwf = _fw_format()
    return {"inline_keyboard": [
        [{"text": f"WITHDRAW: {w_status}", "icon_custom_emoji_id": "5348469219761626211", "callback_data": "abhi_toggle_w", "style": "primary"}],
        [{"text": f"MIN WITHDRAW: {bot_settings['min_withdraw']}", "icon_custom_emoji_id": "5352877703043258544", "callback_data": "abhi_min_w", "style": "success"},
         {"text": "Country Prices", "icon_custom_emoji_id": "5190576863226933563", "callback_data": "abhi_otp_r", "style": "primary"}],
        [{"text": f"REFER REWARD: {bot_settings['refer_reward']}", "icon_custom_emoji_id": "5420396762189831222", "callback_data": "abhi_ref_r", "style": "success"},
         {"text": f"COOLDOWN: {bot_settings['cooldown']}s", "icon_custom_emoji_id": "5337172996211648018", "callback_data": "abhi_cool", "style": "primary"}],
        [{"text": f"NUM/REQ: {bot_settings['num_req']}", "icon_custom_emoji_id": "5337132498965010628", "callback_data": "abhi_num_req", "style": "success"},
         {"text": f"NUM/SHARE: {bot_settings['num_share']}", "icon_custom_emoji_id": "5352862640592949843", "callback_data": "abhi_num_share", "style": "primary"}],
        [{"text": f"SUPPORT LINK: {sup_status}", "icon_custom_emoji_id": "5420145051336485498", "callback_data": "abhi_sup_link", "style": "success"},
         {"text": "W. METHODS", "icon_custom_emoji_id": "5190899075968441286", "callback_data": "manage_w_methods", "style": "primary"}],
        [{"text": f"W. GROUP: {grp_status}", "icon_custom_emoji_id": "5420517437885943844", "callback_data": "abhi_w_group", "style": "success"},
         {"text": "Clear Pending W.", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "clear_pending_w_confirm", "style": "danger"}],
        [{"text": f"MYANMAR TIKTOK OTP MONEY: {tt_status}", "icon_custom_emoji_id": "6190336264940559752", "callback_data": "abhi_toggle_tiktok", "style": "success" if tt_status == "ON" else "danger"}],
        [{"text": "Bot Balance", "icon_custom_emoji_id": "5352877703043258544", "callback_data": "abhi_bot_balance", "style": "primary"},
         {"text": "OTP Limit", "icon_custom_emoji_id": "5337132498965010628", "callback_data": "abhi_otp_limit", "style": "danger"}],
        [{"text": "TABLE ✅" if _fwf == "table" else "TABLE", "icon_custom_emoji_id": "5337132498965010628", "callback_data": "abhi_fw_table", "style": "success" if _fwf == "table" else "primary"},
         {"text": "BOX ✅" if _fwf == "box" else "BOX", "icon_custom_emoji_id": "5337132498965010628", "callback_data": "abhi_fw_box", "style": "success" if _fwf == "box" else "primary"}],
        [{"text": "BACK", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "danger"}]
    ]}

def get_country_price(country, service=None):
    """একই দেশের ভিন্ন ভিন্ন সার্ভিসের জন্য আলাদা দাম সাপোর্ট করে।
    country_prices[country] এখন একটা dict হতে পারে {service: price}, অথবা পুরনো ফরম্যাটে সরাসরি একটা সংখ্যাও হতে পারে
    (পুরনো ডাটা যেন ভেঙে না যায় তাই দুই ফরম্যাটই handle করা হচ্ছে)।"""
    prices = bot_settings.setdefault("country_prices", {})
    entry = prices.get(country)
    if entry is None:
        target = str(country).strip().upper()
        for saved_country, saved_entry in prices.items():
            if str(saved_country).strip().upper() == target:
                entry = saved_entry
                break
    if entry is None:
        return 0.0

    # পুরনো ফরম্যাট: সরাসরি একটা সংখ্যা (সব সার্ভিসের জন্য একই দাম)
    if isinstance(entry, (int, float)):
        return float(entry)

    if isinstance(entry, dict):
        if service:
            if service in entry:
                return float(entry[service] or 0.0)
            target_s = str(service).strip().upper()
            for saved_service, saved_price in entry.items():
                if saved_service != "_default" and str(saved_service).strip().upper() == target_s:
                    return float(saved_price or 0.0)
        # সার্ভিস-নির্দিষ্ট দাম না পেলে দেশের ডিফল্ট দাম (যদি সেট করা থাকে)
        if "_default" in entry:
            return float(entry["_default"] or 0.0)
        return 0.0

    return 0.0

def get_display_price(country, service):
    """সার্ভিস/দেশ বাটনে ও Waiting মেসেজে দেখানোর দাম — দেশ+সার্ভিসের সেট করা দাম, না থাকলে সাধারণ otp_reward (যেটা আসলে যোগ হয়)।"""
    p = get_country_price(country, service)
    return p if p > 0 else float(bot_settings.get("otp_reward", 0.0) or 0.0)

def get_service_emoji_id(service, msg_text=""):
    """সার্ভিসের Premium ইমুজি ID (প্যানেল/Premium Emoji সেটিং থেকে)। ইমুজি সেট না থাকলে None — তখন কলার পতাকা দেখায়।"""
    if not service:
        return None
    try:
        _, icon_html = get_service_info_html(service, msg_text)
    except Exception:
        return None
    if icon_html == _DEFAULT_SVC_ICON:
        return None   # আইকন নেই → নাম্বার বাটনে আগের মতো পতাকা দেখাবে
    m = re.search(r'emoji-id="(\d+)"', str(icon_html))
    return m.group(1) if m else None

def get_flag_html_for_country_name(country):
    """country_prices/services ডিকশনারিতে country কখনো পুরো নাম, কখনো ISO কোড হিসেবে সেভ থাকে —
    দুটোই মিলিয়ে চেক করে সঠিক প্রিমিয়াম ফ্ল্যাগ ইমোজি HTML রিটার্ন করে।"""
    fd = _flag_data_for_country(country)
    if fd:
        eid = fd.get("id")
        char = fd.get("char", "🌍")
        if eid: return f'<tg-emoji emoji-id="{eid}">{char}</tg-emoji>'
        return char
    return "🌍"

def _country_iso_code(country):
    """country (পুরো নাম বা ISO) থেকে (ISO, dial code) বের করে — premium_flags এর key-ই dial code।"""
    target = str(country).strip().upper()
    for code, fd in bot_settings.get("premium_flags", {}).items():
        iso = str(fd.get("iso", "")).upper()
        name = str(fd.get("name", "")).upper()
        if target == iso or target == name or (name and (target in name or name in target)):
            return (iso or target[:2]), re.split(r"\D", str(code))[0]
    return (target if len(target) <= 3 else target[:2]), ""

def build_waiting_sms_text(country, service, rate=None):
    """নাম্বার দেওয়ার পর 'Waiting For SMS' স্ক্রিনের টেক্সট — দেশের পতাকা + নাম | সার্ভিসের আইকন + নাম, তার নিচে ⚡ Valid For 15 Min লাইন।"""
    app_full_name, svc_icon = get_service_info_html(service)
    flag_html = get_flag_html_for_country_name(country)
    _fd = _flag_data_for_country(country)
    c_name = str((_fd or {}).get("name") or country).strip().upper()
    return (
        "<tg-emoji emoji-id=\"5316742794562254812\">✨</tg-emoji>𝐖𝐀𝐈𝐓𝐈𝐍𝐆 𝐅𝐎𝐑 𝐒𝐌𝐒...............<tg-emoji emoji-id=\"5316738057213327417\">❓</tg-emoji>\n\n"
        f"{flag_html} {html.escape(c_name)}  | {svc_icon} {html.escape(to_serif_bold(app_full_name))}\n"
        "<tg-emoji emoji-id=\"5085022089103016925\">⚡️</tg-emoji>𝐘𝐨𝐮𝐫 𝐍𝐮𝐦𝐛𝐞𝐫 𝐈𝐬 𝐕𝐚𝐥𝐢𝐝 𝐅𝐨𝐫 𝟏𝟓 𝐌𝐢𝐧<tg-emoji emoji-id=\"5116468787377341336\">💬</tg-emoji>"
    )

def _is_myanmar_iso(iso):
    """এই ISO কোডটা Myanmar এর কিনা — সরাসরি MM হলে, অথবা Premium Flag লিস্টে এই ISO এর নাম Myanmar/Burma হলে (বা calling code 95)।"""
    iso_u = str(iso).upper()
    if iso_u in ("MM", "MMR"):
        return True
    for code, data in bot_settings.get("premium_flags", {}).items():
        if str(data.get("iso", "")).upper() == iso_u:
            nm = str(data.get("name", "")).upper()
            if "MYANMAR" in nm or "BURMA" in nm or str(code) == "95":
                return True
    return False

_PRICE_WARN_SEEN = {}

def get_otp_reward(iso, service=None):
    """OTP পাওয়ার পর মেম্বারকে কত টাকা দেওয়া হবে সেটা বের করে।
    Admin Panel > Shuvo Control > Country Prices এ যে দেশ + সার্ভিসের জন্য যে দাম সেট করা আছে,
    সেই কম্বিনেশনে OTP আসলে সেই দামটাই দেওয়া হবে।
    কোনো দাম সেট করা না থাকলে (বা 0 থাকলে) সাধারণ otp_reward ব্যবহার হবে।"""
    # 🌟 TikTok OTP Money টগল OFF থাকলে শুধু MYANMAR এর TikTok OTP তে কোনো টাকা যোগ হবে না।
    # অন্য সব দেশের TikTok OTP এবং অন্য সব সার্ভিসে আগের মতোই টাকা যোগ হবে।
    if service and "TIKTOK" in str(service).upper() and not bot_settings.get("tiktok_otp_money", True) and _is_myanmar_iso(iso):
        return 0.0
    flags_db = bot_settings.get("premium_flags", {})
    country_name = None
    for _, data in flags_db.items():
        if str(data.get("iso", "")).upper() == str(iso).upper():
            # 🌟 বাগ ফিক্স: bulk import করা কিছু flag এন্ট্রির "name" ফিল্ড ফাঁকা থাকে (শুধু iso/char সেট থাকে)।
            # আগে এক্ষেত্রে country_name ফাঁকা থেকে যেত, আর সাথে সাথে গ্লোবাল otp_reward এ ফলব্যাক করে ফেলত —
            # নির্দিষ্ট দেশের জন্য সেট করা দাম (Country Prices) কখনো চেকই হতো না। এখন name ফাঁকা হলে iso নিজেই
            # (যেমন "CM") একটা candidate country name হিসেবে ব্যবহার হবে।
            country_name = data.get("name") or iso
            break

    price = 0.0
    # 🌟 বাগ ফিক্স: Country Prices এ একই দেশের একাধিক এন্ট্রি থাকতে পারে (যেমন "CAMEROON", "Cameroon", "CAMERON")।
    # আগে পতাকার নাম ("Cameroon") দিয়ে হুবহু মিলে যাওয়া এন্ট্রি আগে ধরা হতো — সেটা অনেক সময় পুরনো/অন্য এন্ট্রি, ফলে
    # অ্যাডমিন যে এন্ট্রিতে দাম বসিয়েছেন (ব্যাচ/সার্ভিসে ব্যবহৃত দেশের নাম) সেটা বাদ পড়ত। এখন আগে ব্যাচ/Nexa/VoltX এর আসল
    # দেশের নাম (যা Country Prices স্ক্রিনে এডিট হয়) দিয়ে খোঁজা হয়; না পেলে আগের নিয়ম চলে।
    for _cn in _countries_for_iso(iso):
        price = get_country_price(_cn, service)
        if price > 0:
            break
    if price <= 0 and country_name:
        # Bulk txt import করা flag-এর নামে মাঝে মাঝে অতিরিক্ত স্পেস/অক্ষর থেকে যায়, তাই আগে পরিষ্কার করে নিচ্ছি
        clean_name = re.sub(r'[^A-Za-z ]', '', str(country_name)).strip()
        price = get_country_price(clean_name, service)

        if price <= 0:
            # সরাসরি ম্যাচ না পেলে partial/fuzzy ম্যাচ করে দেখছি (যেমন flag name আর batch এ লেখা country সামান্য আলাদা হলেও মিলবে)
            target = clean_name.upper()
            prices = bot_settings.get("country_prices", {})
            for saved_country, saved_entry in prices.items():
                saved_clean = re.sub(r'[^A-Za-z ]', '', str(saved_country)).strip().upper()
                if saved_clean and target and (saved_clean in target or target in saved_clean):
                    price = get_country_price(saved_country, service)
                    break

    if price <= 0:
        # 🌟 এখনো দাম না পেলে, সরাসরি ISO কোড দিয়েও (যেমন "CM") Country Prices এ খোঁজা হচ্ছে —
        # যদি অ্যাডমিন দেশের ছোট নাম/কোড দিয়ে দাম সেট করে থাকেন
        price = get_country_price(str(iso).upper(), service)

    if price <= 0:
        # 🌟 বাগ ফিক্স: পতাকার (flag) নাম ফাঁকা থাকলে বা Country Prices এর দেশের নামের সাথে না মিললে আগে দাম পাওয়া যেত না
        # আর সরাসরি সাধারণ otp_reward (যেমন 0.2) দিয়ে দিত। এখন যে ব্যাচ/Nexa/VoltX দেশের নাম্বারের কোড এই ISO এর সাথে মেলে,
        # সেই দেশের নামে সেট করা দামও খোঁজা হয়।
        for _cn in _countries_for_iso(iso):
            price = get_country_price(_cn, service)
            if price > 0:
                break

    if price > 0:
        return price
    _wk = (str(iso).upper(), str(service))
    _now = time.time()
    if _now - _PRICE_WARN_SEEN.get(_wk, 0) > 3600:     # একই দেশ+সার্ভিসের জন্য ঘণ্টায় একবারই লগে লেখা — লগ ভরে যায় না
        _PRICE_WARN_SEEN[_wk] = _now
        print(f"ℹ️ Country price not set for ISO={iso}, service={service} — default otp_reward ব্যবহার হচ্ছে", flush=True)
    return float(bot_settings.get("otp_reward", 0.0))

def _countries_for_iso(iso):
    """Country Prices এ ব্যবহৃত দেশের নামগুলোর মধ্যে যেগুলোর নাম্বার/রেঞ্জের কান্ট্রি কোড এই ISO এর সাথে মেলে, সেগুলোর তালিকা।"""
    target = str(iso).upper()
    found = []
    def _check(country, num_like):
        digits = re.sub(r'\D', '', str(num_like))
        if not digits or not country:
            return
        _, i2 = get_flag_and_code(digits)
        if str(i2).upper() == target and country not in found:
            found.append(country)
    for b in number_batches.values():
        c = str(b.get("country", "")).strip()
        for n_obj in (b.get("numbers") or [])[:3]:
            _check(c, n_obj.get("num", "") if isinstance(n_obj, dict) else n_obj)
    for key in ("voltx_services", "nexa_services"):
        for srv_dict in bot_settings.get(key, {}).values():
            for c, ranges in srv_dict.items():
                for r in (ranges or [])[:3]:
                    _check(str(c).strip(), r if isinstance(r, str) else "")
    return found

def _svc_norm(s):
    """সার্ভিসের নাম মেলানোর জন্য: Facebook / FACEBOOK / facebook  (স্পেস/স্টাইল ভিন্ন) সব একই ধরা হয়।"""
    return " ".join(unicodedata.normalize("NFKC", str(s)).split()).casefold()

def _svc_group(service):
    """এই সার্ভিসের সমান (একই নাম, ভিন্ন লেখা) সব নাম — আপলোড, Nexa আর VoltX মিলিয়ে।"""
    norm = _svc_norm(service)
    names = {str(service)}
    for b in number_batches.values():
        if _svc_norm(b.get("service", "")) == norm: names.add(b.get("service"))
    for key in ("nexa_services", "voltx_services"):
        for n in bot_settings.get(key, {}).keys():
            if _svc_norm(n) == norm: names.add(n)
    return names

def _svc_ranges(key, service, country):
    """Nexa/VoltX-এর রেঞ্জ — সার্ভিসের সব সমান নাম থেকে একসাথে (নকল বাদ)।"""
    out = []
    for n in _svc_group(service):
        for r in (bot_settings.get(key, {}).get(n, {}).get(country) or []):
            if r not in out: out.append(r)
    return out

def build_services_kb():
    """GET NUMBER চাপলে যেই সার্ভিস লিস্ট (Facebook/WhatsApp ইত্যাদি) দেখায়, সেটা বানায়।
    এখান থেকে বানানো হয় দুই জায়গায় ব্যবহারের জন্য: প্রথমবার মেসেজ পাঠানোর সময়, আর "Back" চাপলে আগের স্ক্রিনে ফিরে যাওয়ার সময়।"""
    local_srvs = set([b["service"] for b in number_batches.values() if b["numbers"]])
    nexa_srvs = set(bot_settings.get("nexa_services", {}).keys())
    voltx_srvs = set(bot_settings.get("voltx_services", {}).keys())
    all_services = local_srvs.union(nexa_srvs).union(voltx_srvs)
    # 🌟 একই সার্ভিস (যেমন Facebook) আপলোড/Nexa/VoltX-এ আলাদা লেখায় থাকলেও একটাই বাটন হবে
    _groups = {}
    for _s in all_services:
        _groups.setdefault(_svc_norm(_s), []).append(_s)
    all_services = set()
    for _names in _groups.values():
        _names.sort()
        all_services.add(next((n for n in _names if get_service_emoji_id(n)), _names[0]))

    c_msg = bot_settings["custom_messages"].get("get_number", {})
    txt = render_body_text(f"{_E('6142958910195116114','💎')} 𝐒𝐞𝐥𝐞𝐜𝐭 𝐲𝐨𝐮𝐫 𝐟𝐚𝐯𝐨𝐮𝐫𝐢𝐭𝐞 𝐒𝐄𝐑𝐕𝐈𝐂𝐄 {_E('5267295703666824255','❤️')}")

    apps_db = bot_settings.get("premium_apps", {})
    kb = []
    _row = []
    # 🌟 প্রতি লাইনে ২টা সার্ভিস বাটন, সমান চওড়া (কালার নিচে লুপের পরে বসানো হয়)।
    for _i, s in enumerate(sorted(all_services)):
        emoji_id = get_service_emoji_id(s) or "6068682402908083940"  # সার্ভিসের লগো না থাকলে 🔥
        _nm = unicodedata.normalize("NFKC", str(s))
        try:
            _dn = get_service_info_html(_nm)[0]       # যেমন Facebook / Vk.Com — অ্যাডমিনের দেওয়া নামের বড়-ছোট হাত অনুযায়ী
            if _dn and _dn != "Message":
                _nm = _dn
        except Exception:
            pass
        _row.append({"text": _nm, "icon_custom_emoji_id": emoji_id, "callback_data": f"g_s_{s}"})
        if len(_row) == 2:
            kb.append(_row); _row = []
    if _row:
        kb.append(_row)
    # 🌟 সার্ভিস বাটনগুলো সাদা (ডিফল্ট কালার, কোনো style নেই); শুধু Close লাল

    for b in c_msg.get("buttons", []):
        kb.append([b.copy()])  # অ্যাডমিনের বানানো এক্সট্রা বাটনেও ডিফল্ট কালার বসানো হয় না
    kb.append([{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}])
    return txt, kb

def country_prices_keyboard():
    countries = set()
    country_services = {}  # country -> set(service)
    for b in number_batches.values():
        c = str(b.get("country", "")).strip()
        s = str(b.get("service", "")).strip()
        if c:
            countries.add(c)
            if s: country_services.setdefault(c, set()).add(s)
    # 🌟 VoltX আর Nexa তে যেসব দেশ কনফিগার করা আছে, সেগুলোও এখানে যোগ করা হলো (আগে শুধু Local Stock এর দেশ দেখাতো)
    for srv, srv_dict in bot_settings.get("voltx_services", {}).items():
        for c in srv_dict.keys():
            c = str(c).strip()
            if c:
                countries.add(c)
                country_services.setdefault(c, set()).add(srv)
    for srv, srv_dict in bot_settings.get("nexa_services", {}).items():
        for c in srv_dict.keys():
            c = str(c).strip()
            if c:
                countries.add(c)
                country_services.setdefault(c, set()).add(srv)
    countries = sorted(countries)
    flags_db = bot_settings.get("premium_flags", {})
    kb = []
    for country in countries:
        emoji_id = "5780471598922337683"
        country_iso = ""
        _fd = _flag_data_for_country(country)
        if _fd:
            emoji_id = _fd.get("id", emoji_id)
            country_iso = str(_fd.get("iso", "")).upper()
        n_srvs = len(country_services.get(country, []))
        # 🌟 দেশের পাশে তার শর্ট নাম/ISO কোড দেখানো হচ্ছে (যেমন Cameroon (CM)) — শনাক্ত করতে সুবিধা হবে
        short_tag = f" [{country_iso}]" if country_iso else ""
        label = f"{country}{short_tag} ({n_srvs} service{'s' if n_srvs != 1 else ''})" if n_srvs else f"{country}{short_tag}"
        kb.append([{"text": label, "icon_custom_emoji_id": emoji_id, "callback_data": f"cp_country_{country}", "style": "primary"}])
    if not countries:
        kb.append([{"text": "No uploaded countries", "icon_custom_emoji_id": "5780471598922337683", "callback_data": "ignore", "style": "danger"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "abhi_control", "style": "danger"}])
    return {"inline_keyboard": kb}

def _all_bot_countries():
    """বটে থাকা সব দেশের নাম (Local Stock + Nexa + VoltX)।"""
    cs = set()
    for b in number_batches.values():
        c = str(b.get("country", "")).strip()
        if c: cs.add(c)
    for key in ("voltx_services", "nexa_services"):
        for srv_dict in bot_settings.get(key, {}).values():
            for c in srv_dict.keys():
                c = str(c).strip()
                if c: cs.add(c)
    return sorted(cs)

def otp_limit_keyboard():
    lim = bot_settings.get("otp_limits") or {}
    kb = []
    for country in _all_bot_countries():
        emoji_id = "5780471598922337683"
        _fd = _flag_data_for_country(country)
        if _fd:
            emoji_id = _fd.get("id", emoji_id) or emoji_id
        v = int(lim.get(country, 0) or 0)
        label = f"{country} — {v}" if v > 0 else f"{country} — No limit"
        kb.append([{"text": label, "icon_custom_emoji_id": emoji_id, "callback_data": f"ol_c_{country}", "style": "danger" if v > 0 else "primary"}])
    if not kb:
        kb.append([{"text": "No uploaded countries", "icon_custom_emoji_id": "5780471598922337683", "callback_data": "ignore", "style": "danger"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "abhi_control", "style": "danger"}])
    return {"inline_keyboard": kb}

_OTP_LIMIT_TXT = ("🔢 <b>OTP LIMIT</b>\n\nদেশ সিলেক্ট করুন। ওই দেশে <b>একই নাম্বারে</b> যতগুলো OTP পর্যন্ত টাকা যোগ হবে সেই সংখ্যা দিন "
                  "(যেমন 3)। এর বেশি OTP এলে ইনবক্সে OTP ঠিকই যাবে, কিন্তু টাকা যোগ হবে না। 0 দিলে সীমা উঠে যাবে।")

def country_services_price_keyboard(country):
    """একটা নির্দিষ্ট দেশের জন্য কোন কোন সার্ভিস আছে (Local/Nexa/VoltX মিলিয়ে), প্রতিটার বর্তমান দামসহ লিস্ট দেখায়।
    একই দেশে একাধিক সার্ভিস থাকলে প্রতিটার জন্য আলাদা দাম সেট করা যাবে এখান থেকে।"""
    services = set()
    for b in number_batches.values():
        if str(b.get("country", "")).strip() == country:
            s = str(b.get("service", "")).strip()
            if s: services.add(s)
    for srv, srv_dict in bot_settings.get("voltx_services", {}).items():
        if country in srv_dict: services.add(srv)
    for srv, srv_dict in bot_settings.get("nexa_services", {}).items():
        if country in srv_dict: services.add(srv)
    services = sorted(services)

    apps_db = bot_settings.get("premium_apps", {})
    kb = []
    for s in services:
        emoji_id = "5352694861990501856"
        for app_key, app_data in apps_db.items():
            if s.upper() == app_key or s.upper() in app_key or app_key in s.upper():
                if "id" in app_data:
                    emoji_id = app_data["id"]
                    break
        price = get_country_price(country, s)
        kb.append([{"text": f"{s} — {price}", "icon_custom_emoji_id": emoji_id, "callback_data": f"cp_svc_{country}|{s}", "style": "primary"}])
    if not services:
        kb.append([{"text": "No services found for this country", "icon_custom_emoji_id": "5780471598922337683", "callback_data": "ignore", "style": "danger"}])
    default_price = get_country_price(country)
    kb.append([{"text": f"All services (default) — {default_price}", "icon_custom_emoji_id": "5780471598922337683", "callback_data": f"cp_svc_{country}|_default", "style": "success"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "abhi_otp_r", "style": "danger"}])
    return {"inline_keyboard": kb}

def country_price_edit_keyboard(country):
    return {"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"cp_country_{country}", "style": "danger"}]]}

WM_ICONS = {"bikash": ("6237975191784266396", "🌟"), "bkash": ("6237975191784266396", "🌟"),
            "nogot": ("6235336389647407554", "🌟"), "nogod": ("6235336389647407554", "🌟"), "nagad": ("6235336389647407554", "🌟"),
            "roket": ("6235655011796261649", "🌟"), "rocket": ("6235655011796261649", "🌟"),
            "binance": ("5281029063459234079", "🤑")}

def wm_label(m):
    """Method নামের আগে premium ইমোজি আইডি (থাকলে) ফেরত দেয়"""
    return WM_ICONS.get(str(m).strip().lower(), (None, None))[0]

def w_methods_keyboard():
    kb = []
    for idx, m in enumerate(bot_settings["w_methods"]):
        kb.append([{"text": f"Delete: {m}", "icon_custom_emoji_id": wm_label(m) or "5420130255174145507", "callback_data": f"del_wm_{idx}", "style": "danger"}])
    kb.append([{"text": "Add Method", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_wm", "style": "success"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "abhi_control", "style": "primary"}])
    return {"inline_keyboard": kb}

def typed_panels_list_keyboard(p_type):
    kb = []
    for idx, p in enumerate(bot_settings["panels"]):
        if p.get("type", "API Panel") != p_type: continue
        action_text = f"Turn OFF {p['name']}" if p['status'] == 'ON' else f"Turn ON {p['name']}"
        action_icon = "5318840353510408444" if p['status'] == 'ON' else "5192812028632274956"
        icon_id = "5420155432272438703" 
        kb.append([
            {"text": action_text, "icon_custom_emoji_id": action_icon, "callback_data": f"tog_pnl_{idx}", "style": "danger" if p['status'] == 'ON' else "success"},
            {"text": f"{p['name']}", "icon_custom_emoji_id": icon_id, "callback_data": f"conf_pnl_{idx}", "style": "primary"}
        ])
    if p_type == "API Panel": add_cb = "add_api_panel"
    elif p_type == "VoltX Panel": add_cb = "add_voltx_panel"
    else: add_cb = "add_cpt_panel"
    if p_type == "API Panel": del_cb = "list_del_api"
    elif p_type == "VoltX Panel": del_cb = "list_del_voltx"
    else: del_cb = "list_del_cpt"
    kb.append([{"text": "Add New Provider", "icon_custom_emoji_id": "5420323438508155202", "callback_data": add_cb, "style": "success"}])
    kb.append([{"text": "Delete Provider", "icon_custom_emoji_id": "5336944168944047463", "callback_data": del_cb, "style": "danger"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_panels", "style": "primary"}])
    return {"inline_keyboard": kb}

def panel_config_keyboard(idx):
    p = bot_settings["panels"][idx]
    
    kb = []
    action_text = "Turn OFF" if p['status'] == 'ON' else "Turn ON"
    action_icon = "5318840353510408444" if p['status'] == 'ON' else "5192812028632274956"
    kb.append([{"text": action_text, "icon_custom_emoji_id": action_icon, "callback_data": f"tog_pnl_{idx}", "style": "danger" if p['status'] == 'ON' else "success"}])
    
    if p["type"] == "VoltX Panel":
        kb.append([{"text": "🌐 Set Base URL", "icon_custom_emoji_id": "5336972142066047577", "callback_data": f"set_p_vbase_{idx}", "style": "primary"}])
        kb.append([{"text": "🔑 Set API Key", "icon_custom_emoji_id": "5353022963132174959", "callback_data": f"set_p_vkey_{idx}", "style": "primary"}])
        kb.append([{"text": "📥 Set GetNum URL", "icon_custom_emoji_id": "5337132498965010628", "callback_data": f"set_p_vgetnum_{idx}", "style": "primary"}])
        kb.append([{"text": "📨 Set GetMsg URL", "icon_custom_emoji_id": "5395444784611480792", "callback_data": f"set_p_vgetmsg_{idx}", "style": "primary"}])
        kb.append([{"text": "📊 Set Traffic URL", "icon_custom_emoji_id": "5352877703043258544", "callback_data": f"set_p_vtraf_{idx}", "style": "primary"}])
        kb.append([{"text": "🔧 Manage VoltX Services", "icon_custom_emoji_id": "5192739271886282680", "callback_data": f"manage_vx_srv_{idx}", "style": "success"}])
    elif p["type"] != "Auto Captcha Panel":
        rec_count_text = "All (Unlimited)" if p.get('records', 0) == 0 else str(p.get('records'))
        kb.append([{"text": "Set API URL", "icon_custom_emoji_id": "5420517437885943844", "callback_data": f"set_p_api_{idx}", "style": "primary"}])
        kb.append([{"text": "Set Token", "icon_custom_emoji_id": "5353022963132174959", "callback_data": f"set_p_tok_{idx}", "style": "primary"}])
        kb.append([{"text": "🌐 Full API (URL+Token)", "icon_custom_emoji_id": "5420517437885943844", "callback_data": f"set_p_fapi_{idx}", "style": "primary"}])
        kb.append([{"text": f"Set Records Count: {rec_count_text}", "icon_custom_emoji_id": "5192739271886282680", "callback_data": f"set_p_rec_{idx}", "style": "primary"}])
        
    kb.append([{"text": "Test Connection", "icon_custom_emoji_id": "5352694861990501856", "callback_data": f"test_p_conn_{idx}", "style": "success"}])
    
    if p.get("type") == "Auto Captcha Panel": back_data = "manage_cpt_panels"
    elif p.get("type") == "VoltX Panel": back_data = "manage_voltx_panels"
    else: back_data = "manage_api_panels"
    kb.append([{"text": "Back to Providers", "icon_custom_emoji_id": "5267490665117275176", "callback_data": back_data, "style": "danger"}])
    return {"inline_keyboard": kb}

LIVE_TRAFFIC_MSGS = {}   # (chat_id, msg_id) -> অটো-রিফ্রেশ বন্ধ হওয়ার সময়

def _traffic_level(count):
    if count > 5:
        return "HIGH", _E('5339112148175959615', '🟢')
    if count >= 3:
        return "MEDIUM", _E('5273931763146565225', '🟡')
    return "LOW", _E('5269627776419244864', '🔴')

def build_traffic_ui():
    global recent_traffic
    current_time = time.time()
    recent_traffic = [t for t in recent_traffic if current_time - t.get("time", 0) <= 3600]

    stats = {}
    _panel_names = {str(_p.get("name", "")).strip().lower() for _p in bot_settings.get("panels", []) if _p.get("name")}
    _panel_names.update({"panel", "nexa", "voltx"})
    for t in recent_traffic:
        if current_time - t.get("time", 0) > 1800:   # শুধু লাস্ট ৩০ মিনিট
            continue
        srv = t.get("service", "Unknown")
        # প্যানেলের নাম কখনো লাইভ ট্রাফিকে দেখানো হবে না — সার্ভিস না চিনলে Unknown
        if str(srv).strip().lower() in _panel_names:
            try:
                _ic = get_service_info_html(srv)[1]
            except Exception:
                _ic = _DEFAULT_SVC_ICON
            if _ic in ("📱", "💬", _DEFAULT_SVC_ICON):
                srv = "Unknown"
        iso = t.get("iso", "XX")
        stats.setdefault(srv, {})
        stats[srv][iso] = stats[srv].get(iso, 0) + 1

    txt = f"{_E('6206515969385308049','📶')} 30 𝐌𝐢𝐧𝐮𝐭𝐞 𝐋𝐈𝐕𝐄 𝐓𝐫𝐚𝐟𝐟𝐢𝐜 {_E('6203886371363364022','📥')}\n\n"
    if not stats:
        txt += "No traffic in the last 30 minutes...\n\n"
    else:
        srv_totals = sorted(((srv, sum(c.values()), c) for srv, c in stats.items()), key=lambda x: x[1], reverse=True)
        for srv, total, countries in srv_totals[:8]:
            app_full_name, prem_app_html = get_service_info_html(srv)
            txt += f"{prem_app_html}\n"   # শুধু সার্ভিসের লোগো, নাম নয়
            for iso, count in sorted(countries.items(), key=lambda x: x[1], reverse=True)[:6]:
                c_name = iso
                for code, fdata in bot_settings.get("premium_flags", {}).items():
                    if fdata.get("iso") == iso:
                        c_name = fdata.get("name", iso)
                        break
                lvl, lvl_emoji = _traffic_level(count)
                txt += f"{get_flag_info_html(iso)} {html.escape(str(c_name).upper())} :  {lvl} {lvl_emoji}\n"
            txt += "\n"
    txt += f"🕒 Updated {datetime.now(timezone(timedelta(hours=6))).strftime('%I:%M %p')} • auto-refreshes every 10 sec"
    txt = render_body_text(txt)
    kb = [[{"text": "Refresh", "icon_custom_emoji_id": "5420155432272438703", "callback_data": "refresh_traffic", "style": "primary"}],
          [{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]]
    return txt, {"inline_keyboard": kb}

def _track_live_traffic(chat_id, message_id, minutes=5):
    LIVE_TRAFFIC_MSGS[(chat_id, message_id)] = time.time() + minutes * 60

def live_traffic_worker():
    """খোলা থাকা Traffic মেসেজগুলো প্রতি ১০ সেকেন্ডে নিজে থেকে আপডেট করে (লেখা বদলালে তবেই এডিট হয়)।"""
    last_txt = {}
    while True:
        time.sleep(10)
        try:
            if not LIVE_TRAFFIC_MSGS:
                continue
            txt, markup = build_traffic_ui()
            now = time.time()
            for key, exp in list(LIVE_TRAFFIC_MSGS.items()):
                if now > exp:
                    LIVE_TRAFFIC_MSGS.pop(key, None); last_txt.pop(key, None)
                    continue
                if last_txt.get(key) == txt:
                    continue
                res = edit_message(key[0], key[1], txt, reply_markup=markup)
                last_txt[key] = txt
                if isinstance(res, dict) and res.get("ok") is False and "not modified" not in str(res.get("description", "")):
                    LIVE_TRAFFIC_MSGS.pop(key, None); last_txt.pop(key, None)
        except Exception:
            pass

# ==========================================
# 🏆 User Leaderboard (Top 5)
# ==========================================
LB_PERIOD_DAYS = 7

def _lb_reset_now():
    bot_settings["lb_otp_baseline"] = {str(u): int(d.get("total_otps", 0) or 0) for u, d in local_users_db.items() if int(d.get("total_otps", 0) or 0) > 0}
    bot_settings["lb_earn_baseline"] = {str(u): float(d.get("lb_earned", 0) or 0) for u, d in local_users_db.items() if float(d.get("lb_earned", 0) or 0) > 0}
    bot_settings["lb_start"] = time.time()
    # Mini App-এর Today/Weekly বোর্ডও রিসেট: এখনকার সংখ্যা baseline হিসেবে রাখা হয়, এরপর থেকে নতুন করে গোনা শুরু
    try:
        _dk, _wk = _bd_day_key(), _bd_week_key()
        bot_settings["lb_base_dk"] = _dk
        bot_settings["lb_base_wk"] = _wk
        bot_settings["lb_day_base"] = {str(u): int(d.get("day_otps", 0) or 0) for u, d in local_users_db.items() if d.get("day_key") == _dk and int(d.get("day_otps", 0) or 0) > 0}
        bot_settings["lb_day_ebase"] = {str(u): float(d.get("day_earn", 0) or 0) for u, d in local_users_db.items() if d.get("earn_day_key") == _dk and float(d.get("day_earn", 0) or 0) > 0}
        bot_settings["lb_week_base"] = {str(u): int(d.get("week_otps", 0) or 0) for u, d in local_users_db.items() if d.get("week_key") == _wk and int(d.get("week_otps", 0) or 0) > 0}
        bot_settings["lb_week_ebase"] = {str(u): float(d.get("week_earn", 0) or 0) for u, d in local_users_db.items() if d.get("earn_week_key") == _wk and float(d.get("week_earn", 0) or 0) > 0}
        _LB_CACHE.clear()
    except Exception as _e:
        print(f"⚠️ lb reset (mini app) error: {_e}", flush=True)
    save_db()

def _lb_check_period():
    st = bot_settings.get("lb_start")
    if not st:
        bot_settings["lb_start"] = time.time(); save_db(); return
    # অটো-রিসেট নেই — শুধু অ্যাডমিন ক্লিয়ার করলেই রিসেট হয়

def _lb_add_earn(uid, amount):
    try:
        rec = _get_local_user(uid)
        rec["lb_earned"] = float(rec.get("lb_earned", 0) or 0) + float(amount)
        _dk, _wk = _bd_day_key(), _bd_week_key()
        if rec.get("earn_day_key") != _dk:
            rec["earn_day_key"] = _dk
            rec["day_earn"] = 0.0
        rec["day_earn"] = float(rec.get("day_earn", 0) or 0) + float(amount)
        if rec.get("earn_week_key") != _wk:
            rec["earn_week_key"] = _wk
            rec["week_earn"] = 0.0
        rec["week_earn"] = float(rec.get("week_earn", 0) or 0) + float(amount)
    except Exception:
        pass

def _lb_rows():
    _lb_check_period()
    base = bot_settings.get("lb_otp_baseline", {}) or {}
    ebase = bot_settings.get("lb_earn_baseline", {}) or {}
    rows = []
    for uid, d in local_users_db.items():
        cnt = max(0, int(d.get("total_otps", 0) or 0) - int(base.get(str(uid), 0) or 0))
        if cnt > 0:
            earn = max(0.0, float(d.get("lb_earned", 0) or 0) - float(ebase.get(str(uid), 0) or 0))
            rows.append((uid, cnt, earn))
    rows.sort(key=lambda x: x[1], reverse=True)
    return rows

def _lb_mask_name(uid):
    rec = local_users_db.get(str(uid), {})
    nm = (rec.get("name") or "").strip() or (("@" + rec["username"]) if rec.get("username") else "")
    if not nm:
        _lb_name(uid)
        rec = local_users_db.get(str(uid), {})
        nm = (rec.get("name") or "").strip() or (("@" + rec["username"]) if rec.get("username") else "")
    nm = nm.lstrip("@") or "User"
    if len(nm) <= 1:
        return html.escape(nm) + "••••"
    return html.escape(nm[0]) + "••••" + html.escape(nm[-1])

def _lb_full_name(uid):
    """লিডারবোর্ডে ইউজারের পুরো নাম (মাস্ক ছাড়া)।"""
    rec = local_users_db.get(str(uid), {})
    nm = (rec.get("name") or "").strip() or (("@" + rec["username"]) if rec.get("username") else "")
    if not nm:
        _lb_name(uid)
        rec = local_users_db.get(str(uid), {})
        nm = (rec.get("name") or "").strip() or (("@" + rec["username"]) if rec.get("username") else "")
    return html.escape(nm.lstrip("@") or "User")

def build_user_leaderboard():
    rows = _lb_rows()[:10]
    medals = [("6269400956387987689", "🥇"), ("5447203607294265305", "🥈"), ("5453902265922376865", "🥉"),
              ("5334644364280866007", "🏅"), ("5332547853304734597", "🎖")] + [("5332547853304734597", "🎖")] * 5
    txt = (f"{_E('6194737030165959506','🏆')} {_E('5336985409220001678','✅')} TOP 10 LEADERBOARD {_E('5336985409220001678','✅')}\n"
           f"{_E('4956420859771225351','🤖')} ━━━━ 𝗧𝗢𝗣 𝗨𝗦𝗘𝗥𝗦  ━━━━ {_E('4956420859771225351','🤖')}\n\n\n")
    if not rows:
        txt += "No OTP data yet.\n\n"
    for idx, (uid, cnt, earn) in enumerate(rows):
        mid, mch = medals[idx]
        txt += (f"{_E(mid, mch)}{_lb_mask_name(uid)}\n"
                f"━━━━━━━━━━━━━━━━━\n"
                f"{_E('5253526785840146919','🧜')} {cnt} OTPs | {earn:.2f} TK {_E('6190336264940559752','🚨')}\n\n")
    txt += f"{_E('4956420859771225351','🤖')} 𝐋𝐞𝐚𝐝𝐞𝐫𝐛𝐨𝐚𝐫𝐝 𝐑𝐞𝐬𝐞𝐭 — 𝐀𝐝𝐦𝐢𝐧 𝐎𝐧𝐥𝐲"
    kb = {"inline_keyboard": [
        [{"text": "Refresh", "icon_custom_emoji_id": "5420155432272438703", "callback_data": "ulb_refresh", "style": "primary"},
         {"text": "My Rank", "icon_custom_emoji_id": "6194737030165959506", "callback_data": "ulb_rank", "style": "success"}],
        [{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]]}
    return render_body_text(txt), kb

def user_rank_text(uid):
    rows = _lb_rows()
    for pos, (u, cnt, earn) in enumerate(rows, start=1):
        if str(u) == str(uid):
            return f"🏆 Your Rank: #{pos}\n🧜 OTPs: {cnt}\n💰 Earned: {earn:.2f} TK"
    return "🏆 You have no OTP yet in this leaderboard."

# ==========================================
# Message Handler
# ==========================================
def _remember_user_name(frm):
    """ইউজারের Telegram username/নাম সেভ করে রাখে (শুধু বদলালে সেভ হয়, তাই বট স্লো হয় না)।"""
    try:
        if not frm or frm.get("is_bot"): return
        uid = str(frm.get("id"))
        uname = (frm.get("username") or "").strip()
        fname = (str(frm.get("first_name") or "") + " " + str(frm.get("last_name") or "")).strip()
        rec = local_users_db.get(uid)
        if rec is None:
            rec = _get_local_user(frm.get("id"))
        upd = {}
        if uname != rec.get("username", ""): upd["username"] = uname
        if fname and fname != rec.get("name", ""): upd["name"] = fname
        if upd: _update_local_user(frm.get("id"), upd)
    except Exception:
        pass

def _lb_name(uid):
    """লিডারবোর্ডে UID এর পাশে দেখানোর নাম: @username থাকলে সেটা, নাহলে নাম, কিছুই না থাকলে ফাঁকা।"""
    try:
        rec = local_users_db.get(str(uid), {})
        if not rec.get("username") and not rec.get("name"):
            r = api_call("getChat", {"chat_id": int(uid)})
            if r.get("ok"):
                c = r["result"]
                upd = {"username": c.get("username", "") or "", "name": (str(c.get("first_name") or "") + " " + str(c.get("last_name") or "")).strip()}
                _update_local_user(uid, upd)
                rec = local_users_db.get(str(uid), {})
        if rec.get("username"):
            return " @" + html.escape(rec["username"])
        if rec.get("name"):
            return " " + html.escape(rec["name"])
    except Exception:
        pass
    return ""

def _find_uid_by_name(q):
    q = q.strip().lstrip("@").lower()
    if not q: return None
    for uid, rec in local_users_db.items():
        if str(rec.get("username", "")).lower() == q:
            return int(uid)
    for uid, rec in local_users_db.items():
        if str(rec.get("name", "")).strip().lower() == q:
            return int(uid)
    return None

pending_confirms = {}   # উইথড্র কনফার্মেশনের অপেক্ষায় থাকা রিকোয়েস্ট (টাকা কাটা হয় Confirm চাপলে)

def _wd_user_disp(uid):
    """অ্যাডমিন মেসেজে ইউজার: @username থাকলে সেটা, না থাকলে UID"""
    try:
        rec = local_users_db.get(str(uid), {})
        if rec.get("username"):
            return "@" + html.escape(rec["username"])
    except Exception:
        pass
    return f"<a href='tg://user?id={uid}'>{uid}</a>"

def build_withdraw_profile_text(u_data):
    bal = float(u_data.get("balance", 0.0) or 0.0)
    min_w = float(bot_settings.get("min_withdraw", 0) or 0)
    uid = str(u_data.get("user_id", ""))
    try:
        total_wd = sum(float(w.get("amount", 0) or 0) for w in local_withdrawals_db.values()
                       if str(w.get("user_id")) == uid and str(w.get("status", "")).lower() == "approved")
    except Exception:
        total_wd = 0.0
    line = "━━━━━━━━━━━━━━━━"
    return render_body_text(
        f"{_E('6102878885274195238','💰')} 𝐖𝐢𝐭𝐡𝐝𝐫𝐚𝐰𝐚𝐥 𝐏𝐫𝐨𝐟𝐢𝐥𝐞 {_E('6258133079622162796','💰')}\n{line}\n"
        f"{_E('5801044672658805468','✨')} User ID: {html.escape(uid)}\n"
        f"{_E('6150059526222516756','💰')} Balance: ৳{bal:.2f}\n"
        f"{_E('5445355530111437729','💸')} Total Withdrawn: ৳{total_wd:.2f}\n"
        f"{_E('5258513401784573443','👥')} Referrals: {u_data.get('total_refers', 0)}\n"
        f"{_E('6159083200971805825','📨')} OTP Received: {u_data.get('total_otps', 0)}\n{line}\n"
        f"{_E('6159082951863702322','🚨')} Minimum Withdraw: ৳{min_w:.2f}\n{line}"
    )

def build_refer_text(u_data):
    n = int(u_data.get("total_refers", 0) or 0)
    reward = float(bot_settings.get("refer_reward", 0) or 0)
    line = "━━━━━━━━━━━━━━━━━━━━"
    _dk = _bd_day_key()
    _dt = datetime.strptime(_dk, "%Y-%m-%d")
    _day_label = f"{_dt.day} {_MONTHS_EN[_dt.month - 1]}"
    try:
        _day_otps = int(u_data.get("day_otps", 0) or 0) if u_data.get("day_key") == _dk else 0
    except Exception:
        _day_otps = 0
    return render_body_text(
        f"{_E('5802910664150226061','🎁')} 𝐑𝐄𝐅𝐄𝐑 &amp; 𝐄𝐀𝐑𝐍\n{line}\n"
        f"{_E('6307589808424228455','👤')} 𝐓𝐎𝐓𝐀𝐋 𝐑𝐄𝐅𝐄𝐑𝐒: {n} +\n"
        f"{_E('6111661509278967989','💵')} 𝐓𝐨𝐭𝐚𝐥 𝐑𝐞𝐟𝐞𝐫 𝐄𝐚𝐫𝐧 {n * reward:g}৳\n"
        f"{_E('6156518044639171899','💰')} 𝐏𝐄𝐑 𝐑𝐄𝐅𝐄𝐑: {reward:g} ৳\n{line}\n"
        f"{_E('5956184869984800977','🗓')}{to_serif_bold('Date - ' + _day_label)}\n"
        f"{_E('5316883317302246413','💫')}{to_serif_bold('Your Otp Received-')} {_day_otps} {_E('6206220960966646470','💎')}"
    )

def _wd_card(head_html, req_id, amount, method, number, foot_html):
    return render_body_text(
        f"{head_html}\n\n"
        f"{_E('5192739271886282680','🧾')} Req ID: {req_id}\n"
        f"{_E('6206155797722830770','💵')} Amount: {amount} ৳\n"
        f"{_E('5348469219761626211','🏦')} Method: {html.escape(str(method))}\n"
        f"{_E('5337132498965010628','📱')} Number: {html.escape(str(number))}\n\n"
        f"{foot_html}"
    )

def build_withdraw_confirm_text(req_id, amount, method, number):
    return _wd_card(
        f"{_E('6190336264940559752','💰')} please withdrawal request  Confrim {_E('6206118633370818254','⌛')}",
        req_id, amount, method, number,
        f"{_E('6206267591426578467','☺️')} All OK  Tap confirm Button {_E('6203886371363364022','📥')}")

def build_withdraw_submitted_text(req_id, amount, method, number):
    return _wd_card(
        f"{_E('6190336264940559752','💰')} Your withdrawal request Submitted  {_E('6205965994528086727','💠')}",
        req_id, amount, method, number,
        f"{_E('6206267591426578467','☺️')} Wait For Admin Approved {_E('6269243378332864932','✅')}")

def build_withdraw_paid_text(amount, method, number):
    return render_body_text(
        f"{_E('6206479140040743133','✔️')} Your {float(amount):g}৳ withdrawal request successful !{_E('6206155797722830770','💵')}\n\n"
        f"{_E('6206495649895028694','💬')}Paid By Admin {_E('6206027872121918710','🎁')}{_E('6206190608432764318','📌')}\n\n"
        f"<blockquote>{_E('6206508629286196237','🔔')}Your Number {html.escape(str(method))} : {html.escape(str(number))} {_E('6204104220694550861','☄️')}</blockquote>\n\n"
        f"{_E('6204251568137574946','🔄')}Chak Your wallet 100% Success {_E('6206378324273403309','🎉')}{_E('6206112371308500200','✉️')}"
    )

def build_welcome_text(frm):
    fn = ""
    try:
        fn = (str((frm or {}).get("first_name") or "") + " " + str((frm or {}).get("last_name") or "")).strip()
    except Exception:
        pass
    fn = html.escape(fn) if fn else "User"
    return render_body_text(
        f"{_E('5199885118214255386','👋')} WELCOME {fn} {_E('5947217059875134130','👑')}\n\n"
        f"{_E('6269268508186518745','😊')} TREXO NUMBER BOT{_E('5084923566848213749','🐾')}\n"
        f"{_E('5084613633418199991','🦋')} ENJOY YOUR TERXO NUMBER BOT{_E('5116648080787112958','💰')}"
    )

def handle_message(msg):
    global total_uploaded_stats
    chat_id = msg["chat"]["id"]
    chat_type = msg["chat"].get("type", "private")
    
    if chat_type != "private":
        return
        
    text = msg.get("text", "")
    
    # URL entity থেকে text extract (panel login URL এর জন্য)
    if not text:
        entities = msg.get("entities", [])
        for ent in entities:
            if ent.get("type") in ["url", "text_link"]:
                url = ent.get("url", "")
                if url:
                    text = url
                    break
    
    register_user_local(chat_id) # 🌟 Save User locally for Free Broadcasts!
    _remember_user_name(msg.get("from"))

    if is_user_banned(chat_id):
        send_message(chat_id, render_body_text("🚫 <b>You are banned from using this bot!</b>\nIf you think this is a mistake, please contact support."))
        return
    
    # --- REFERRAL FIX: Save inviter BEFORE Force Join ---
    if text.startswith("/start"):
        parts = text.split()
        if len(parts) > 1 and parts[1].isdigit():
            inviter = int(parts[1])
            if inviter != chat_id:
                u_data = _get_local_user(chat_id)
                if not u_data.get("referred_by"):
                    _update_local_user(chat_id, {"referred_by": inviter, "ref_paid": False})
                        
    if not check_force_join(chat_id):
        send_force_join_msg(chat_id)
        return
        
    MAIN_MENU_CMDS = ["𝗧𝗢𝗣 𝗨𝗦𝗘𝗥𝗦", "𝗟𝗘𝗔𝗗𝗘𝗥𝗕𝗢𝗔𝗥𝗗", "𝗚𝗘𝗧 𝗡𝗨𝗠𝗕𝗘𝗥", "𝗧𝗥𝗔𝗙𝗙𝗜𝗖", "𝗥𝗲𝗳𝗲𝗿", "𝗥𝗘𝗙𝗘𝗥", "𝗪𝗜𝗧𝗛𝗗𝗥𝗔𝗪𝗔𝗟", "𝗦𝗨𝗣𝗣𝗢𝗥𝗧", "𝗔𝗱𝗺𝗶𝗻 𝗣𝗮𝗻𝗲𝗹", "𝟮𝗙𝗔 𝗢𝗡𝗟𝗜𝗡𝗘"]
    
    is_main_cmd = False
    if text in MAIN_MENU_CMDS or text.startswith("/start"):
        if chat_id in user_states: del user_states[chat_id]
        if chat_id in temp_data: del temp_data[chat_id]
        is_main_cmd = True
    
    if chat_id in user_states and not is_main_cmd:
        state = user_states[chat_id]
        
        # 🌟 Auto Captcha Panel Setup Flow 
        if state == "wait_for_cpanel_url" and text:
            temp_data[chat_id]["p_data"]["login_url"] = text.strip()
            user_states[chat_id] = "wait_for_cpanel_user"
            send_message(chat_id, render_body_text("2️⃣ <b>Username</b>\n➡️ Enter Panel Username:"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_user" and text:
            temp_data[chat_id]["p_data"]["username"] = text.strip()
            user_states[chat_id] = "wait_for_cpanel_pass"
            send_message(chat_id, render_body_text("3️⃣ <b>Password</b>\n➡️ Enter Panel Password:"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_pass" and text:
            temp_data[chat_id]["p_data"]["password"] = text.strip()
            user_states[chat_id] = "wait_for_cpanel_msg_link"
            send_message(chat_id, render_body_text("4️⃣ <b>Message Link</b>\n➡️ Enter the link where SMS/OTP data (JSON) comes from:"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_msg_link" and text:
            temp_data[chat_id]["p_data"]["msg_link"] = text.strip()
            user_states[chat_id] = "wait_for_cpanel_num_col_name"
            send_message(chat_id, render_body_text("5️⃣ <b>Number Column Name</b>\n➡️ What is the Number column name in Data? (e.g.: number, phone):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_num_col_name" and text:
            temp_data[chat_id]["p_data"]["num_col_name"] = text.strip()
            user_states[chat_id] = "wait_for_cpanel_num_col_idx"
            send_message(chat_id, render_body_text("6️⃣ <b>Number Column Serial</b>\n➡️ What is the Number Column Serial Number? (e.g.: 3, 5):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_num_col_idx" and text:
            if text.isdigit():
                temp_data[chat_id]["p_data"]["num_col_idx"] = int(text)
                user_states[chat_id] = "wait_for_cpanel_cli_col_idx"
                send_message(chat_id, render_body_text("7️⃣ <b>CLI Column Serial</b>\n➡️ What is the CLI (service name) Column Serial Number? Service icon is taken from here. (e.g.: 4):"), reply_markup=get_cancel_kb())
            else:
                 send_message(chat_id, render_body_text("❌ Please enter a valid number serial!"), reply_markup=get_cancel_kb())
            return

        elif state == "wait_for_cpanel_cli_col_idx" and text:
            if text.isdigit() and int(text) > 0:
                temp_data[chat_id]["p_data"]["cli_col_idx"] = int(text)
                user_states[chat_id] = "wait_for_cpanel_msg_col_name"
                send_message(chat_id, render_body_text("8️⃣ <b>Message Column Name</b>\n➡️ What is the Message/OTP column name? (e.g.: message, sms):"), reply_markup=get_cancel_kb())
            else:
                 send_message(chat_id, render_body_text("❌ Please enter a valid number serial!"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_msg_col_name" and text:
            temp_data[chat_id]["p_data"]["msg_col_name"] = text.strip()
            user_states[chat_id] = "wait_for_cpanel_msg_col_idx"
            send_message(chat_id, render_body_text("9️⃣ <b>Message Column Serial</b>\n➡️ What is the Message Column Serial Number? (e.g.: 5, 7):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_msg_col_idx" and text:
            if text.isdigit():
                temp_data[chat_id]["p_data"]["msg_col_idx"] = int(text)
                temp_data[chat_id]["p_data"]["login_status"] = "⏳ Pending Auto-Login..."
                
                # Save the panel configuration
                temp_data[chat_id]["p_data"]["needs_warmup"] = True
                bot_settings["panels"].append(temp_data[chat_id]["p_data"])
                save_db()
                
                send_message(chat_id, render_body_text(f"{PEM['ok']} <b>Auto Captcha Panel Added Successfully!</b>\nBot will now automatically solve captcha and login in background."), reply_markup=main_menu(chat_id))
                
                msg_id = temp_data[chat_id]["msg_id"]
                handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "manage_cpt_panels", "id": "internal"})
                
                del user_states[chat_id]
                del temp_data[chat_id]
            else:
                 send_message(chat_id, render_body_text("❌ Please enter a valid number serial!"), reply_markup=get_cancel_kb())
            return

        # --- User Management Flows ---
        elif state == "wait_for_um_bal_uid" and text:
            target_uid_str = text.strip()
            if target_uid_str.isdigit():
                target_uid = int(target_uid_str)
            else:
                target_uid = _find_uid_by_name(target_uid_str)
                if target_uid is None:
                    send_message(chat_id, render_body_text("❌ User not found! Send a valid User ID or @username."), reply_markup=get_cancel_kb())
                    return
            user_data = _get_local_user(target_uid)
            current_bal = user_data.get('balance', 0.0)
            temp_data[chat_id]["target_uid"] = target_uid
            user_states[chat_id] = "wait_for_um_bal_amt"
            send_message(chat_id, render_body_text(f"✅ User found!\n💰 Current Balance: {_fm(current_bal)} ৳\n\n📝 Send the amount to ADD (e.g. 50) or REMOVE (e.g. -50):"), reply_markup=get_cancel_kb())
            return

        elif state == "wait_for_um_bal_amt" and text:
            try:
                amt = float(text.strip())
                target_uid = temp_data[chat_id]["target_uid"]
                old_bal = _get_local_user(target_uid).get('balance', 0.0)
                update_balance(target_uid, amt)
                new_bal = _get_local_user(target_uid).get('balance', 0.0)
                send_message(chat_id, render_body_text(f"{PEM['ok']} Balance updated!\n{PEM['user']} User: <code>{target_uid}</code>\n💰 Old: {_fm(old_bal)} ৳ → New: {_fm(new_bal)} ৳"), reply_markup=main_menu(chat_id))
                
                if amt >= 0:
                    notif_text = f"{PEM['gift']} <b>Balance Added!</b>\n➖➖➖➖➖➖➖\n💰 <b>Amount:</b> +{amt} ৳\n💰 <b>New Balance:</b> {_fm(new_bal)} ৳\n➖➖➖➖➖➖➖\n👨‍⚖️ <b>By Admin</b>"
                else:
                    notif_text = f"{PEM['warn']} <b>Balance Removed!</b>\n➖➖➖➖➖➖➖\n💰 <b>Amount:</b> {amt} ৳\n💰 <b>New Balance:</b> {_fm(new_bal)} ৳\n➖➖➖➖➖➖➖\n👨‍⚖️ <b>By Admin</b>"
                send_message(target_uid, render_body_text(notif_text))
                del user_states[chat_id]
                del temp_data[chat_id]
            except ValueError:
                send_message(chat_id, render_body_text("❌ Invalid amount! Please send a number."), reply_markup=get_cancel_kb())
            return

        elif state == "wait_for_um_ban_uid" and text:
            target_uid_str = text.strip()
            if target_uid_str.isdigit():
                target_uid = int(target_uid_str)
            else:
                target_uid = _find_uid_by_name(target_uid_str)
                if target_uid is None:
                    send_message(chat_id, render_body_text("❌ User not found! Send a valid User ID or @username."), reply_markup=get_cancel_kb())
                    return
            user_data = _get_local_user(target_uid)
            current_status = user_data.get("banned", False)
            new_status = not current_status
            _update_local_user(target_uid, {"banned": new_status})
            
            user_banned_cache[target_uid] = {'banned': new_status, 'time': time.time()}
            
            status_text = "BANNED 🚫" if new_status else "UNBANNED ✅"
            send_message(chat_id, render_body_text(f"✅ User {target_uid} has been {status_text}!"), reply_markup=main_menu(chat_id))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_um_prof_uid" and text:
            target_uid_str = text.strip()
            if target_uid_str.isdigit():
                target_uid = int(target_uid_str)
            else:
                target_uid = _find_uid_by_name(target_uid_str)
                if target_uid is None:
                    send_message(chat_id, render_body_text("❌ User not found! Send a valid User ID or User Name."), reply_markup=get_cancel_kb())
                    return
            data = _get_local_user(target_uid)
            is_verified = True if data.get('total_otps', 0) > 0 else data.get('verified', False)
            prof_text = f"""➖➖➖➖➖➖➖➖
👤 <b>USER PROFILE</b>
➖➖➖➖➖➖➖➖
🆔 ID: <code>{target_uid}</code>
👤 User Name: {(('@' + data.get('username')) if data.get('username') else (data.get('name') or '—'))}
💰 Balance: {_fm(data.get('balance', 0.0))} ৳
🤝 Total Refers: {data.get('total_refers', 0)}
🔐 Total OTPs: {data.get('total_otps', 0)}
✅ Verified: {is_verified}
🚫 Banned: {data.get('banned', False)}
➖➖➖➖➖➖➖➖"""
            kb = {"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "user_management", "style": "primary"}]]}
            send_message(chat_id, render_body_text(prof_text), reply_markup=kb)
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        # --- Menu Design Flow ---
        elif state == "wait_for_menu_text" and text:
            try:
                menu_key = temp_data[chat_id]["menu_key"]
                formatted_html_text = extract_premium_html(msg)
                
                bot_settings["custom_messages"][menu_key]["text"] = formatted_html_text
                save_db()
                
                delete_message(chat_id, msg["message_id"])
                
                preview_text = render_body_text(formatted_html_text)
                success_text = f"{PEM['ok']} <b>Message Body Updated successfully!</b>\n\n🎨 <b>Editing: {menu_key.upper()}</b>\n\nPreview of current Text:\n{preview_text}"
                edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(success_text), reply_markup=menu_edit_options_keyboard(menu_key))
            except Exception as e:
                send_message(chat_id, f"❌ Error saving text: {e}")
            finally:
                if chat_id in user_states: del user_states[chat_id]
                if chat_id in temp_data: del temp_data[chat_id]
            return
            
        elif state == "wait_for_menu_btn" and text:
            try:
                menu_key = temp_data[chat_id]["menu_key"]
                if "-" in text:
                    parts = text.split("-", 1)
                    btn_text = parts[0].strip()
                    btn_url = parts[1].strip()
                    
                    emoji_id = None
                    emoji_char = ""
                    for ent in msg.get("entities", []):
                        if ent.get("type") == "custom_emoji":
                            emoji_id = ent.get("custom_emoji_id")
                            offset = ent.get("offset", 0)
                            length = ent.get("length", 0)
                            b_text = text.encode('utf-16-le')
                            emoji_char = b_text[offset*2:(offset+length)*2].decode('utf-16-le')
                            break
                            
                    if emoji_char:
                        btn_text = btn_text.replace(emoji_char, "").strip()
                        
                    btn_data = {"text": btn_text, "url": btn_url, "style": "primary"}
                    if emoji_id:
                        btn_data["icon_custom_emoji_id"] = emoji_id
                        
                    bot_settings["custom_messages"][menu_key]["buttons"].append(btn_data)
                    save_db()
                    delete_message(chat_id, msg["message_id"])
                    edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(f"{PEM['gear']} <b>Edit Inline Buttons: {menu_key.upper()}</b>"), reply_markup=menu_buttons_list_keyboard(menu_key))
                else:
                    send_message(chat_id, render_body_text(f"{PEM['no']} Invalid format. Use <code>Button Text - https://link.com</code>"))
            except Exception as e:
                 pass
            finally:
                if chat_id in user_states: del user_states[chat_id]
                if chat_id in temp_data: del temp_data[chat_id]
            return

        elif state == "wait_for_test_service" and text:
            temp_data[chat_id]["service"] = text.strip()
            user_states[chat_id] = "wait_for_test_number"
            send_message(chat_id, render_body_text("📝 Send the Number (e.g. +8801712345678):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_test_number" and text:
            temp_data[chat_id]["number"] = text.strip()
            user_states[chat_id] = "wait_for_test_otp"
            send_message(chat_id, render_body_text("📝 Send the OTP (e.g. 556677):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_test_otp" and text:
            temp_data[chat_id]["otp"] = text.strip()
            user_states[chat_id] = "wait_for_test_lang"
            send_message(chat_id, render_body_text("📝 Send the Language (e.g. EN, AR):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_test_lang" and text:
            lang = text.strip().upper()
            if not lang.startswith("#"):
                lang = "#" + lang
                
            srv = temp_data[chat_id]["service"]
            num = temp_data[chat_id]["number"]
            otp = temp_data[chat_id]["otp"]
            
            masked = mask_number(num, user_id=chat_id)
            prem_flag_html = get_flag_info_html(num)
            char, iso = get_flag_and_code(num)
            app_full_name, prem_app_html = get_service_info_html(srv)
            
            _test_sms = f"Your verification code is {otp}"
            display_num = f"+{num}" if not str(num).startswith("+") else str(num)
            msg_text = build_forward_text(display_num, iso, prem_app_html, masked, lang, _test_sms)
            
            for fw in bot_settings["fw_groups"]:
                kb = build_forward_table_kb(display_num, iso, _test_sms, otp, app_full_name, chat_id)
                for btn in fw.get("buttons", []):
                    b_obj = {"text": btn["text"], "url": btn["url"], "style": "primary"}
                    if "icon_custom_emoji_id" in btn: b_obj["icon_custom_emoji_id"] = btn["icon_custom_emoji_id"]
                    kb.append([b_obj])
                _send_fw(fw["chat_id"], msg_text, kb)
                
            send_message(chat_id, render_body_text(f"{PEM['ok']} Test message formatted and sent to all Forward Groups!"), reply_markup=main_menu(chat_id))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_emoji_extract":
            entities = msg.get("entities", [])
            custom_emoji_id = None
            emoji_text = ""
            for ent in entities:
                if ent.get("type") == "custom_emoji":
                    custom_emoji_id = ent.get("custom_emoji_id")
                    offset = ent.get("offset", 0)
                    length = ent.get("length", 0)
                    b_text = msg.get("text", "").encode('utf-16-le')
                    emoji_text = b_text[offset*2:(offset+length)*2].decode('utf-16-le')
                    break
            
            if custom_emoji_id:
                temp_data[chat_id] = {"id": custom_emoji_id, "char": emoji_text}
                user_states[chat_id] = "wait_for_emoji_details"
                send_message(chat_id, render_body_text(f"{PEM['ok']} Emoji ID found: <code>{custom_emoji_id}</code>\n\n📌 Now type and enter the name to save it.\n\n<b>Format:</b>\n`FLAG | 880 | BD | Bangladesh`\nor\n`APP | WhatsApp`"), reply_markup=get_cancel_kb())
            else:
                send_message(chat_id, render_body_text(f"{PEM['no']} No Premium Emoji found! Please send a Custom Emoji."), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_emoji_details" and text:
            parts = [p.strip() for p in text.split("|")]
            mode = parts[0].upper()
            eid = temp_data[chat_id]["id"]
            char = temp_data[chat_id]["char"]
            
            if mode == "FLAG" and len(parts) == 4:
                code, iso, name = parts[1], parts[2], parts[3]
                code = _flag_store_key(code, iso)
                bot_settings["premium_flags"][code] = {"char": char, "iso": iso.strip().upper(), "name": name.strip(), "id": eid}
                save_db()
                send_message(chat_id, render_body_text(f"{PEM['ok']} Flag Emoji saved!\nCode: {code} | Name: {name}"), reply_markup=emoji_settings_keyboard())
            elif mode == "APP" and len(parts) == 2:
                name = parts[1]
                bot_settings["premium_apps"][name.upper()] = {"char": char, "id": eid, "name": name.title()}
                save_db()
                send_message(chat_id, render_body_text(f"{PEM['ok']} App Emoji saved!\nName: {name}"), reply_markup=emoji_settings_keyboard())
            else:
                send_message(chat_id, render_body_text(f"{PEM['no']} Wrong format!\n\nCorrect format:\n`FLAG | 880 | BD | Bangladesh`\n`APP | WhatsApp`"))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state in ["wait_for_flag_txt", "wait_for_app_txt"] and "document" in msg:
            doc = msg["document"]
            if not doc["file_name"].endswith(".txt"):
                send_message(chat_id, render_body_text(f"{PEM['no']} Please upload a .txt file only."))
                return
            file_id = doc["file_id"]
            content = _tg_download_text(file_id)
            if content is None:
                send_message(chat_id, render_body_text(f"{PEM['no']} File download failed (network). Please send the file again."))
                return

            mode = "flags" if state == "wait_for_flag_txt" else "apps"
            count = 0
            
            if mode == "flags":
                for line in content.splitlines():
                    json_match = re.search(r'(\{.*\})', line)
                    if json_match:
                        try:
                            data = json.loads(json_match.group(1))
                            char = data.get("emoji")
                            eid = data.get("id")
                            
                            prefix_str = line[:json_match.start()].strip()
                            code_match = re.search(r'\((\d+)\)', prefix_str)
                            iso_match = re.search(r'\(([A-Za-z]+)\)', prefix_str)
                            
                            if code_match and iso_match and char and eid:
                                code = code_match.group(1)
                                iso = iso_match.group(1).upper()
                                name = prefix_str.replace(f"({code})", "").replace(f"({iso_match.group(1)})", "").replace(char, "").strip()
                                bot_settings["premium_flags"][_flag_store_key(code, iso)] = {"char": char, "iso": iso, "name": name, "id": eid}
                                count += 1
                        except: pass
            else:
                for line in content.splitlines():
                    json_match = re.search(r'(\{.*\})', line)
                    if json_match:
                        try:
                            data = json.loads(json_match.group(1))
                            char = data.get("emoji")
                            eid = data.get("id")
                            
                            name_part = line[:json_match.start()].strip()
                            name = name_part.replace(char, '').strip() if char else name_part
                            
                            if char and eid and name:
                                bot_settings["premium_apps"][name.upper()] = {"char": char, "id": eid, "name": name}
                                count += 1
                        except: pass
            
            save_db()
            send_message(chat_id, render_body_text(f"{PEM['ok']} Successfully loaded {count} Emojis!"), reply_markup=emoji_settings_keyboard())
            del user_states[chat_id]
            return

        elif state == "wait_for_broadcast":
            msg_id = msg["message_id"]
            send_message(chat_id, render_body_text(f"{PEM['ok']} Broadcast started..."))
            threading.Thread(target=broadcast_copymessage, args=(chat_id, msg_id)).start()
            del user_states[chat_id]
            return

        elif state == "wait_for_txt" and "document" in msg:
            doc = msg["document"]
            if not doc["file_name"].endswith(".txt"):
                send_message(chat_id, render_body_text(f"{PEM['no']} Please upload a .txt file only."))
                return
            file_id = doc["file_id"]
            file_content = _tg_download_text(file_id)
            if file_content is None:
                send_message(chat_id, render_body_text(f"{PEM['no']} File download failed (network). Please send the file again."))
                return

            temp_data[chat_id] = {"numbers": file_content.splitlines(), "filename": doc["file_name"], "price": 0.0}
            user_states[chat_id] = "wait_for_service"
            send_message(chat_id, render_body_text(f"{PEM['ok']} File received.\n\n📌 Enter the service name (e.g., WHATSAPP):"), reply_markup=get_cancel_kb())
            return

        elif state == "wait_for_service" and text:
            temp_data[chat_id]["service"] = text.upper()
            user_states[chat_id] = "wait_for_country"
            send_message(chat_id, render_body_text(f"{PEM['ok']} Service set.\n\n🌍 Enter the country name (e.g., YEMEN):"), reply_markup=get_cancel_kb())
            return

        elif state == "wait_for_country" and text:
            temp_data[chat_id]["country"] = text.upper()
            user_states[chat_id] = "wait_for_batch_rate"
            send_message(chat_id, render_body_text(f"{PEM['ok']} Country set.\n\n💰 এই ব্যাচের রেট (৳) লিখুন (যেমন 1.5)।\n<code>0</code> দিলে Country Prices-এর দাম ব্যবহার হবে:"), reply_markup=get_cancel_kb())
            return

        elif state == "wait_for_batch_rate" and text:
            try:
                _rate = float(text.strip().replace("৳", "").replace(",", "."))
                if _rate < 0: raise ValueError
            except Exception:
                send_message(chat_id, render_body_text(f"{PEM['no']} ভুল রেট! সংখ্যা লিখুন (যেমন 1.5 বা 0):"), reply_markup=get_cancel_kb())
                return
            temp_data[chat_id]["price"] = _rate
            country = temp_data[chat_id]["country"]
            service = temp_data[chat_id]["service"]
            raw_numbers = temp_data[chat_id]["numbers"]
            
            clean_nums = []
            for num in raw_numbers:
                num = num.strip()
                if num:
                    if not num.startswith('+'): num = '+' + num
                    clean_nums.append(num)
            
            batch_id = "b" + str(uuid.uuid4())[:8]  # 🌟 non-numeric prefix (Firebase Realtime DB turns purely-numeric dict keys into arrays on reload, which corrupts the batch!)
            number_batches[batch_id] = {"filename": temp_data[chat_id]["filename"], "service": service, "country": country, "price": temp_data[chat_id].get("price", 0.0), "numbers": [{"num": n, "shares": 0, "used_by": []} for n in clean_nums]}
            total_uploaded_stats += len(clean_nums)
            save_db()
            
            app_full_name, prem_app_html = get_service_info_html(service)
            prem_flag_html = get_flag_info_html(clean_nums[0]) if clean_nums else f"{PEM['world']} "
            
            # Service premium emoji ID বের করছি
            _apps_db = bot_settings.get("premium_apps", {})
            _svc_emoji_id = None
            _svc_char = "📱"
            for _k, _v in _apps_db.items():
                if _k == service.upper() or service.upper() in _k or _k in service.upper():
                    _svc_emoji_id = _v.get("id")
                    _svc_char = _v.get("char", "📱")
                    break
            
            _bl = "━━━━━━━━━━━━━━━━━━"
            broadcast_txt = (f"{_bl}\n{_E('6206508629286196237','🔔')} NEW STOCK NUMBER {_E('6204251568137574946','🔄')}\n{_bl}\n"
                             f"{prem_flag_html} {html.escape(str(country)).upper()} {prem_app_html} {html.escape(str(service)).upper()}\n\n"
                             f"{_E('5854908544712707500','📦')} TOTAL: {len(clean_nums)} NUMBERS\n"
                             f"{_E('5337006433084912502','✅')} STATUS: AVAILABLE {_E('5210931095494733350','🟢')}\n{_bl}")
            broadcast_txt = render_body_text(broadcast_txt)
            
            # Get Number বাটন service emoji সহ — চাপ দিলে সরাসরি বট স্টার্ট + Get Number ফ্লো চালু হবে
            _get_btn = {"text": f"GET NUMBER", "url": f"https://t.me/{BOT_USERNAME.lstrip('@')}?start=getnumber", "style": "primary"}
            if _svc_emoji_id:
                _get_btn["icon_custom_emoji_id"] = _svc_emoji_id
            broadcast_kb = {"inline_keyboard": [[_get_btn]]}
            
            # 🌟 নাম্বার আপলোডের পর প্রথমে শুধু অ্যাডমিন প্রিভিউ দেখে, তারপর "Add number broadcast" Yes/No প্রম্পট আসে —
            # Yes চাপলে সব ইউজারের কাছে যায়, No চাপলে কোনো ব্রডকাস্ট হয় না।
            send_message(chat_id, render_body_text(f"{PEM['ok']} Numbers added to local stock!"))
            send_message(chat_id, broadcast_txt, reply_markup=broadcast_kb)
            _nb_token = uuid.uuid4().hex[:8]
            if len(pending_num_broadcasts) > 30:
                pending_num_broadcasts.clear()
            pending_num_broadcasts[_nb_token] = {"txt": broadcast_txt, "kb": broadcast_kb}
            send_message(chat_id, render_body_text("📢 <b>Add Number Broadcast</b>"), reply_markup={"inline_keyboard": [[
                {"text": "Yes", "icon_custom_emoji_id": "5352694861990501856", "callback_data": f"nb_yes_{_nb_token}", "style": "success"},
                {"text": "No", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"nb_no_{_nb_token}", "style": "danger"}
            ]]})

            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_add_nexa_key" and text:
            bot_settings["nexa_keys"].append(text.strip())
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(f"✅ Nexa API Key Added! Total Keys: {len(bot_settings.get('nexa_keys', []))}"), reply_markup=nexa_control_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_add_sc" and text:
            code = text.strip().replace("+", "")
            if "search_countries" not in bot_settings: bot_settings["search_countries"] = []
            bot_settings["search_countries"].append(code)
            save_db()
            delete_message(chat_id, msg["message_id"])
            kb = []
            for idx, c in enumerate(bot_settings.get("search_countries", [])):
                kb.append([{"text": f"❌ Delete {c}", "callback_data": f"del_sc_{idx}", "style": "danger"}])
            kb.append([{"text": "➕ Add Country Code", "callback_data": "add_search_country", "style": "success"}])
            kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "nexa_control", "style": "primary"}])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("🌍 <b>Allowed Search Countries:</b>\nOnly these country codes will be allowed in Search Number."), reply_markup={"inline_keyboard": kb})
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_nx_srv_name" and text:
            srv = text.strip().upper()
            if "nexa_services" not in bot_settings: bot_settings["nexa_services"] = {}
            if srv not in bot_settings["nexa_services"]: bot_settings["nexa_services"][srv] = {}
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": "manage_nexa_srv", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_nx_cnt_name" and text:
            cnt = text.strip()
            srv = temp_data[chat_id]["srv"]
            if cnt not in bot_settings["nexa_services"][srv]: bot_settings["nexa_services"][srv][cnt] = []
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": f"nx_srv_{srv}", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_nx_addr" and text:
            srv, cnt = temp_data[chat_id]["srv"], temp_data[chat_id]["cnt"]
            new_range = text.strip().replace("+", "")
            
            if new_range not in bot_settings["nexa_services"][srv][cnt]:
                bot_settings["nexa_services"][srv][cnt].append(new_range)
                
                if "search_countries" not in bot_settings:
                    bot_settings["search_countries"] = []
                if new_range not in bot_settings["search_countries"]:
                    bot_settings["search_countries"].append(new_range)
                    
                save_db()
                
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": f"nx_cnt_{srv}_{cnt}", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_for_add_wm" and text:
            bot_settings["w_methods"].append(text.strip())
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("💳 <b>WITHDRAWAL METHODS</b>\n\nManage your withdrawal methods below:"), reply_markup=w_methods_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_add_fj" and text:
            raw_input = text.strip()
            # Handle private invite links (https://t.me/+xxx or https://t.me/joinchat/xxx)
            if "t.me/+" in raw_input or "t.me/joinchat/" in raw_input:
                # For private invite links, we need the numeric chat_id
                # Admin must also provide numeric ID for private chats
                delete_message(chat_id, msg["message_id"])
                edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("⚠️ <b>Private invite link detected!</b>\n\nPrivate channel/group ke liye numeric ID bhejein (e.g. <code>-1001234567890</code>)\n\nID kaise pata karein:\n1. Channel/Group mein koi message forward karein\n2. @userinfobot ko forward karein\n3. Woh aapko ID de dega"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "manage_fj", "style": "danger"}]]})
                return
            parsed_id = parse_chat_id(raw_input)
            detected = auto_detect_chat(parsed_id)
            if detected:
                bot_settings["fj_channels"].append(detected)
                save_db()
                delete_message(chat_id, msg["message_id"])
                type_label = "Channel" if detected["type"] == "channel" else "Group"
                priv_label = "Private" if detected["is_private"] else "Public"
                edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(f"✅ <b>Successfully Added!</b>\n\n{type_label} | {priv_label}\n📌 Title: <b>{detected['title']}</b>\n🆔 ID: <code>{detected['chat_id']}</code>\n🔗 Link: {detected.get('invite_link', 'N/A')}"), reply_markup=fj_settings_keyboard())
            else:
                delete_message(chat_id, msg["message_id"])
                edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("❌ <b>Error!</b> Bot is not admin in this channel/group ya invalid ID hai.\n\nMake sure:\n1. Bot ko channel/group mein add karein\n2. Bot ko admin banaayein\n3. Phir dobara try karein"), reply_markup={"inline_keyboard": [[{"text": "🔄 Try Again", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_fj", "style": "success"}, {"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_fj", "style": "danger"}]]})
            del user_states[chat_id]
            del temp_data[chat_id]
            return
            
        elif state == "wait_for_add_adm" and text:
            if text.isdigit():
                bot_settings["admins"].append(int(text))
                save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("👥 <b>ADMIN MANAGEMENT</b>\nManage your bot admins below:"), reply_markup=admin_settings_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_add_fw_id" and text:
            bot_settings["fw_groups"].append({"chat_id": text.strip(), "buttons": []})
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("🛡 <b>OTP GROUP MANAGEMENT</b>\nManage settings below:"), reply_markup=otp_groups_list_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return
            
        elif state == "wait_for_add_fw_btn" and text:
            fw_idx = temp_data[chat_id]["fw_idx"]
            if "-" in text:
                parts = text.split("-", 1)
                btn_text = parts[0].strip()
                btn_url = parts[1].strip()
                
                emoji_id = None
                emoji_char = ""
                for ent in msg.get("entities", []):
                    if ent.get("type") == "custom_emoji":
                        emoji_id = ent.get("custom_emoji_id")
                        offset = ent.get("offset", 0)
                        length = ent.get("length", 0)
                        b_text = text.encode('utf-16-le')
                        emoji_char = b_text[offset*2:(offset+length)*2].decode('utf-16-le')
                        break
                
                if emoji_char:
                    btn_text = btn_text.replace(emoji_char, "").strip()
                    
                btn_data = {"text": btn_text, "url": btn_url}
                if emoji_id:
                    btn_data["icon_custom_emoji_id"] = emoji_id
                    
                bot_settings["fw_groups"][fw_idx]["buttons"].append(btn_data)
                save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(f"🛡 <b>Manage Group:</b> {bot_settings['fw_groups'][fw_idx]['chat_id']}"), reply_markup=specific_fw_group_keyboard(fw_idx))
            del user_states[chat_id]
            del temp_data[chat_id]
            return
            
        elif state == "wait_for_otp_link" and text:
            bot_settings["otp_link"] = text.strip()
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("🛡 <b>OTP GROUP MANAGEMENT</b>\nManage settings below:"), reply_markup=otp_groups_list_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_panel_name" and text:
            p_name = text.strip()
            t_key = temp_data[chat_id].get("add_type", "api")
            msg_id = temp_data[chat_id]["msg_id"]
            delete_message(chat_id, msg["message_id"])
            
            if t_key == "logc":
                user_states[chat_id] = "wait_for_cpanel_url"
                temp_data[chat_id] = {"msg_id": msg_id, "p_data": {
                    "name": p_name, "type": "Auto Captcha Panel", "status": "ON", "records": 0, "login_status": "⏳ Pending First Login"
                }}
                edit_message(chat_id, msg_id, render_body_text("1️⃣ <b>Login URL</b>\n➡️ Enter Panel Login Link:"), reply_markup=get_cancel_kb())
                return
            elif t_key == "voltx":
                bot_settings["panels"].append({
                    "name": p_name, "type": "VoltX Panel", "status": "OFF",
                    "base_url": "", "api_key": "", "getnum_url": "", "getmsg_url": "", "traffic_url": "",
                    "lastSeenGetnumIds": []
                })
                save_db()
                handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "manage_voltx_panels", "id": "internal"})
                if chat_id in user_states: del user_states[chat_id]
                if chat_id in temp_data: del temp_data[chat_id]
                return
            else:
                bot_settings["panels"].append({
                    "name": p_name, "type": "API Panel", "status": "OFF", "api_url": "", "token": "", "records": 0, "needs_warmup": True
                })
                save_db()
                handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "manage_api_panels", "id": "internal"})
                if chat_id in user_states: del user_states[chat_id]
                if chat_id in temp_data: del temp_data[chat_id]
                return

        elif state == "wait_for_p_api" and text:
            idx = temp_data[chat_id]["p_idx"]
            bot_settings["panels"][idx]["api_url"] = text.strip()
            save_db()
            delete_message(chat_id, msg["message_id"])
            p = bot_settings["panels"][idx]
            ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Token:</b> <code>{p.get('token', 'None')}</code>"
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_p_tok" and text:
            idx = temp_data[chat_id]["p_idx"]
            bot_settings["panels"][idx]["token"] = text.strip()
            save_db()
            delete_message(chat_id, msg["message_id"])
            p = bot_settings["panels"][idx]
            ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Token:</b> <code>{p.get('token', 'None')}</code>"
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_p_fapi" and text:
            idx = temp_data[chat_id]["p_idx"]
            bot_settings["panels"][idx]["full_api_url"] = text.strip()
            save_db()
            delete_message(chat_id, msg["message_id"])
            p = bot_settings["panels"][idx]
            ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Full API URL:</b> <code>{p.get('full_api_url', 'None')}</code>"
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_p_rec" and text:
            if text.isdigit():
                idx = temp_data[chat_id]["p_idx"]
                bot_settings["panels"][idx]["records"] = int(text)
                save_db()
                delete_message(chat_id, msg["message_id"])
                p = bot_settings["panels"][idx]
                
                ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Token:</b> <code>{p.get('token', 'None')}</code>"
                edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            else:
                send_message(chat_id, render_body_text("❌ Please enter a valid number! Try again."), reply_markup=get_cancel_kb())
            del user_states[chat_id]
            del temp_data[chat_id]
            return


        # ==========================================
        # 🌟 VoltX Panel Edit State Handlers
        # ==========================================
        elif state == "wait_for_voltx_base_url" and text:
            idx = temp_data[chat_id]["p_idx"]
            bot_settings["panels"][idx]["base_url"] = text.strip().rstrip("/")
            save_db()
            delete_message(chat_id, msg["message_id"])
            p = bot_settings["panels"][idx]
            api_key_m = (p.get("api_key","")[:4]+"****"+p.get("api_key","")[-4:]) if len(p.get("api_key",""))>8 else p.get("api_key","None")
            ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status']=='ON' else '🔴 Stopped'}\n<b>Base URL:</b> <code>{p.get('base_url','None')}</code>\n<b>API Key:</b> <code>{api_key_m}</code>"
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            del user_states[chat_id]; del temp_data[chat_id]
            return

        elif state == "wait_for_voltx_api_key" and text:
            idx = temp_data[chat_id]["p_idx"]
            bot_settings["panels"][idx]["api_key"] = text.strip()
            save_db()
            delete_message(chat_id, msg["message_id"])
            p = bot_settings["panels"][idx]
            api_key_m = (p.get("api_key","")[:4]+"****"+p.get("api_key","")[-4:]) if len(p.get("api_key",""))>8 else p.get("api_key","None")
            ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status']=='ON' else '🔴 Stopped'}\n<b>Base URL:</b> <code>{p.get('base_url','None')}</code>\n<b>API Key:</b> <code>{api_key_m}</code>"
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            del user_states[chat_id]; del temp_data[chat_id]
            return

        elif state == "wait_for_voltx_getnum_url" and text:
            idx = temp_data[chat_id]["p_idx"]
            bot_settings["panels"][idx]["getnum_url"] = text.strip()
            save_db()
            delete_message(chat_id, msg["message_id"])
            p = bot_settings["panels"][idx]
            ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>GetNum URL:</b> <code>{p.get('getnum_url','Auto')}</code>"
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            del user_states[chat_id]; del temp_data[chat_id]
            return

        elif state == "wait_for_voltx_getmsg_url" and text:
            idx = temp_data[chat_id]["p_idx"]
            bot_settings["panels"][idx]["getmsg_url"] = text.strip()
            save_db()
            delete_message(chat_id, msg["message_id"])
            p = bot_settings["panels"][idx]
            ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>GetMsg URL:</b> <code>{p.get('getmsg_url','Auto')}</code>"
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            del user_states[chat_id]; del temp_data[chat_id]
            return

        elif state == "wait_for_voltx_traffic_url" and text:
            idx = temp_data[chat_id]["p_idx"]
            bot_settings["panels"][idx]["traffic_url"] = text.strip()
            save_db()
            delete_message(chat_id, msg["message_id"])
            p = bot_settings["panels"][idx]
            ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Traffic URL:</b> <code>{p.get('traffic_url','Auto')}</code>"
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            del user_states[chat_id]; del temp_data[chat_id]
            return

        # 🌟 VoltX Services State Handlers
        elif state == "wait_vx_srv_name" and text:
            srv = text.strip()
            msg_id = temp_data[chat_id]["msg_id"]
            if "voltx_services" not in bot_settings: bot_settings["voltx_services"] = {}
            if srv not in bot_settings["voltx_services"]: bot_settings["voltx_services"][srv] = {}
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "manage_vx_srv", "id": "internal"})
            del user_states[chat_id]; del temp_data[chat_id]
            return

        elif state == "wait_vx_cnt_name" and text:
            srv = temp_data[chat_id]["srv"]
            msg_id = temp_data[chat_id]["msg_id"]
            cnt = text.strip()
            if cnt not in bot_settings["voltx_services"][srv]:
                bot_settings["voltx_services"][srv][cnt] = []
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"vx_srv_{srv}", "id": "internal"})
            del user_states[chat_id]; del temp_data[chat_id]
            return

        elif state == "wait_vx_addr" and text:
            srv = temp_data[chat_id]["srv"]
            cnt = temp_data[chat_id]["cnt"]
            msg_id = temp_data[chat_id]["msg_id"]
            new_range = text.strip()
            if new_range not in bot_settings["voltx_services"][srv][cnt]:
                bot_settings["voltx_services"][srv][cnt].append(new_range)
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"vx_cnt_{srv}_{cnt}", "id": "internal"})
            del user_states[chat_id]; del temp_data[chat_id]
            return

        elif state == "set_otp_limit":
            msg_id = temp_data[chat_id]["msg_id"]
            country = temp_data[chat_id]["country"]
            try:
                n = int(text.strip())
                if n < 0:
                    raise ValueError()
                lim = bot_settings.setdefault("otp_limits", {})
                if n == 0:
                    lim.pop(country, None)
                else:
                    lim[country] = n
                save_db()
                delete_message(chat_id, msg["message_id"])
                edit_message(chat_id, msg_id, render_body_text(_OTP_LIMIT_TXT), reply_markup=otp_limit_keyboard())
            except Exception:
                delete_message(chat_id, msg["message_id"])
                send_message(chat_id, render_body_text("❌ সঠিক সংখ্যা দিন (যেমন 3)।"))
            del user_states[chat_id]
            del temp_data[chat_id]
            return
        elif state == "set_country_price":
            msg_id = temp_data[chat_id]["msg_id"]
            country = temp_data[chat_id]["country"]
            service = temp_data[chat_id].get("service", "_default")
            try:
                price = float(text.strip())
                if price < 0:
                    raise ValueError()
                bot_settings.setdefault("country_prices", {})
                entry = bot_settings["country_prices"].get(country, {})
                if not isinstance(entry, dict):
                    entry = {"_default": entry} if entry else {}
                entry[service] = price
                bot_settings["country_prices"][country] = entry
                save_db()
                delete_message(chat_id, msg["message_id"])
                edit_message(chat_id, msg_id, render_body_text(f"💰 <b>Your country prices</b>\n\n🌍 <b>{html.escape(country)}</b>"), reply_markup=country_services_price_keyboard(country))
            except:
                delete_message(chat_id, msg["message_id"])
                send_message(chat_id, render_body_text("❌ Invalid price! Please enter a valid number."), reply_markup=country_price_edit_keyboard(country))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "set_abhi":
            msg_id = temp_data[chat_id]["msg_id"]
            key = temp_data[chat_id]["key"]
            try:
                if key in ["min_withdraw", "otp_reward", "refer_reward"]: bot_settings[key] = float(text)
                elif key in ["cooldown", "num_req", "num_share"]: bot_settings[key] = int(text)
                else: bot_settings[key] = text
                save_db()
                delete_message(chat_id, msg["message_id"])
                edit_message(chat_id, msg_id, render_body_text("🕹 <b>SHUVO CONTROL PANEL</b>"), reply_markup=abhi_control_keyboard())
            except:
                delete_message(chat_id, msg["message_id"])
                edit_message(chat_id, msg_id, render_body_text("🕹 <b>SHUVO CONTROL PANEL</b>\n\n❌ Invalid value!"), reply_markup=abhi_control_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_withdraw_amount" and text:
            msg_id_to_edit = temp_data[chat_id].get("msg_id")
            try: delete_message(chat_id, msg["message_id"])  # ইউজারের লেখা অ্যামাউন্ট মেসেজ অটো ডিলেট
            except Exception: pass
            try:
                amount = float(text.strip())
                if not (amount == amount) or amount in (float("inf"), float("-inf")) or amount <= 0:
                    raise ValueError("bad amount")
                bal = temp_data[chat_id]["balance"]
                min_w = bot_settings['min_withdraw']
                
                if amount < min_w:
                    if msg_id_to_edit: edit_message(chat_id, msg_id_to_edit, render_body_text(f"❌ Minimum withdrawal is {min_w} ৳!\n💰 Balance: {_fm(bal)} ৳\n\n📝 Enter again:"), reply_markup=get_cancel_kb())
                    return
                if amount > bal:
                    if msg_id_to_edit: edit_message(chat_id, msg_id_to_edit, render_body_text(f"❌ You don't have enough balance!\n💰 Balance: {_fm(bal)} ৳\n\n📝 Enter again:"), reply_markup=get_cancel_kb())
                    return
                    
                temp_data[chat_id]["amount"] = amount
                user_states[chat_id] = "wait_for_withdraw_number"
                if msg_id_to_edit:
                    edit_message(chat_id, msg_id_to_edit, render_body_text(f"📝 Enter your {temp_data[chat_id]['method']} number:"), reply_markup=get_cancel_kb())
            except ValueError:
                if msg_id_to_edit: edit_message(chat_id, msg_id_to_edit, render_body_text("❌ Invalid amount! Please enter a valid number."), reply_markup=get_cancel_kb())
            return

        elif state == "wait_for_2fa_key":
            msg_id_to_edit = temp_data[chat_id].get("msg_id")
            if not msg_id_to_edit:
                send_message(chat_id, render_body_text("❌ Error: Message not found. Try again."))
                del user_states[chat_id]
                return

            try:
                secret = text.strip().replace(" ", "")
                totp = pyotp.TOTP(secret)
                code = totp.now()
                remaining_time = 30 - (int(time.time()) % 30)
                
                success_txt = (
                    f"━━━━━━━━━━━━━━━\n"
                    f"《 🔐 <b>2FA CODE</b> 》\n"
                    f"━━━━━━━━━━━━━━━\n"
                    f"🔐 <b>CODE:</b> <code>{code}</code>\n"
                    f"━━━━━━━━━━━━━━━\n"
                    f"🕓 <b>EXPIRES IN:</b> {remaining_time}s\n"
                    f"━━━━━━━━━━━━━━━"
                )
                kb = [[{"text": f"Click to copy {code}", "icon_custom_emoji_id": "5353022963132174959", "copy_text": {"text": code}, "style": "success"}],
                      [{"text": "Refresh", "icon_custom_emoji_id": "5420155432272438703", "callback_data": f"ref_2fa_{secret}", "style": "primary"},
                       {"text": "New Code", "icon_custom_emoji_id": "5352552689983067014", "callback_data": "gen_2fa", "style": "danger"}],
                      [{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]]
                edit_message(chat_id, msg_id_to_edit, render_body_text(success_txt), reply_markup={"inline_keyboard": kb})
            except:
                error_txt = "━━━━━━━━━━━━━━━\n《 ❌ <b>INVALID KEY</b> 》\n━━━━━━━━━━━━━━━\n⚠️ Invalid 2FA secret key! Please check and try again.\n━━━━━━━━━━━━━━━"
                cancel_kb = {"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "cancel_2fa", "style": "danger"}]]}
                if msg_id_to_edit: edit_message(chat_id, msg_id_to_edit, render_body_text(error_txt), reply_markup=cancel_kb)
            return

        elif state == "wait_for_withdraw_number":
            msg_id_to_edit = temp_data[chat_id].get("msg_id")
            method = temp_data[chat_id]["method"]
            amount = temp_data[chat_id]["amount"]
            number = text
            try: delete_message(chat_id, msg["message_id"])  # ইউজারের লেখা নাম্বার মেসেজ অটো ডিলেট
            except Exception: pass
            req_id = f"W_{str(uuid.uuid4())[:6].upper()}"
            first_name = msg.get("from", {}).get("first_name", "User")
            last_name = msg.get("from", {}).get("last_name", "")
            full_name = f"{first_name} {last_name}".strip()

            _cur_bal = float(_get_local_user(chat_id).get("balance", 0) or 0)
            if not (amount > 0) or amount > _cur_bal:
                send_message(chat_id, render_body_text("❌ You don't have enough balance!"), reply_markup=main_menu(chat_id))
                user_states.pop(chat_id, None); temp_data.pop(chat_id, None)
                return

            # টাকা এখনই কাটা হয় না — ইউজার Confirm চাপলে তবেই কাটা হবে ও অ্যাডমিনের কাছে যাবে
            pending_confirms[req_id] = {"user_id": chat_id, "amount": amount, "method": method, "number": number, "full_name": full_name}
            ctext = build_withdraw_confirm_text(req_id, amount, method, number)
            ckb = {"inline_keyboard": [
                [{"text": "Confirm", "callback_data": f"wdc_{req_id}", "style": "primary"}],
                [{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"wdx_{req_id}", "style": "danger"}],
            ]}
            if msg_id_to_edit:
                edit_message(chat_id, msg_id_to_edit, ctext, reply_markup=ckb)
            else:
                send_message(chat_id, ctext, reply_markup=ckb)
            user_states.pop(chat_id, None); temp_data.pop(chat_id, None)
            return

    # --- Regular Commands ---
    if text.startswith("/start"):
        get_user(chat_id)
        
        # 🌟 Deep-link: broadcast এর "GET NUMBER" বাটনে চাপ দিলে সরাসরি Get Number ফ্লো চালু হবে
        _start_parts = text.split()
        if len(_start_parts) > 1 and _start_parts[1] == "getnumber":
            local_srvs = set([b["service"] for b in number_batches.values() if b["numbers"]])
            nexa_srvs = set(bot_settings.get("nexa_services", {}).keys())
            voltx_srvs = set(bot_settings.get("voltx_services", {}).keys())
            all_services = local_srvs.union(nexa_srvs).union(voltx_srvs)
            if not all_services:
                send_message(chat_id, render_body_text(f"{PEM['no']} No numbers or services available!"), reply_markup=main_menu(chat_id))
            else:
                _gn_txt, _gn_kb = build_services_kb()
                send_message(chat_id, build_welcome_text(msg.get("from")), reply_markup=main_menu(chat_id))
                send_message(chat_id, _gn_txt, reply_markup={"inline_keyboard": _gn_kb})
            return
        
        # 🌟 Deep-link: লিডারবোর্ড Mini App-এর Profile থেকে Withdraw মেথডে চাপলে সরাসরি সেই মেথডের ফ্লো চালু হবে
        if len(_start_parts) > 1 and _start_parts[1].startswith("wd_"):
            try:
                _wm = str(bot_settings["w_methods"][int(_start_parts[1][3:])]).strip()
            except Exception:
                _wm = None
            if _wm:
                if not bot_settings.get("withdraw_on", True):
                    send_message(chat_id, render_body_text("❌ Withdrawals are currently disabled."), reply_markup=main_menu(chat_id))
                    return
                _bal = get_user(chat_id).get('balance', 0.0)
                _minw = bot_settings['min_withdraw']
                if _bal < _minw:
                    send_message(chat_id, render_body_text(f"❌ Insufficient balance! Minimum {_minw} ৳ required."), reply_markup=main_menu(chat_id))
                    return
                _r = send_message(chat_id, render_body_text(f"{PEM['ok']} Method: {_wm}\n💰 Available Balance: {_fm(_bal)} ৳\n\n📝 Enter the amount you want to withdraw (Min: {_minw} ৳):"), reply_markup=get_cancel_kb())
                try: _mid = _r["result"]["message_id"]
                except Exception: _mid = None
                temp_data[chat_id] = {"method": _wm, "balance": _bal, "msg_id": _mid}
                user_states[chat_id] = "wait_for_withdraw_amount"
                return

        # --- PROCESS PENDING REFERRAL ---
        u_data = _get_local_user(chat_id)
        if u_data.get("referred_by") and not u_data.get("ref_paid"):
            inviter = u_data["referred_by"]
            _update_local_user(chat_id, {"ref_paid": True})
            reward = bot_settings.get("refer_reward", 0.2)
            update_balance(inviter, reward)
            _increment_local_user(inviter, "total_refers", 1)
            ref_msg = (
                f"{PEM['gift']} <b>New Referral !</b>\n"
                f"------------------\n"
                f"🔥 <b>You Received {reward} INR</b>\n"
                f"------------------\n"
                f"{PEM['user']} <b>From User ID:</b> <code>{chat_id}</code>"
            )
            send_message(inviter, render_body_text(ref_msg))

        c_msg = bot_settings["custom_messages"].get("start", {})
        txt = build_welcome_text(msg.get("from"))
        kb = []
        for b in c_msg.get("buttons", []):
            b_copy = b.copy()
            if "style" not in b_copy: b_copy["style"] = "primary"
            kb.append([b_copy])
        
        if kb:
            send_message(chat_id, txt, reply_markup={"inline_keyboard": kb})
            send_message(chat_id, render_body_text(f"{PEM['gear']} Navigation Menu:"), reply_markup=main_menu(chat_id))
        else:
            send_message(chat_id, txt, reply_markup=main_menu(chat_id))
            
    elif text == "𝗧𝗥𝗔𝗙𝗙𝗜𝗖":
        txt, markup = build_traffic_ui()
        _wu = _webapp_url()
        if _wu:
            markup["inline_keyboard"].insert(0, [{"text": "Open Live Page", "icon_custom_emoji_id": "6206515969385308049", "web_app": {"url": _wu}, "style": "primary"}])
        _res = send_message(chat_id, txt, reply_markup=markup)
        try: _track_live_traffic(chat_id, _res["result"]["message_id"])
        except Exception: pass

    elif text in ("𝗧𝗢𝗣 𝗨𝗦𝗘𝗥𝗦", "𝗟𝗘𝗔𝗗𝗘𝗥𝗕𝗢𝗔𝗥𝗗"):
        txt, markup = build_user_leaderboard()
        _lbu = _lb_url_for(chat_id)
        if _lbu:
            markup["inline_keyboard"].insert(0, [{"text": "Open Leaderboard", "icon_custom_emoji_id": "5260300812554364652", "web_app": {"url": _lbu}, "style": "primary"}])
        send_message(chat_id, txt, reply_markup=markup)
        
    elif text in ("𝗥𝗘𝗙𝗘𝗥", "𝗥𝗲𝗳𝗲𝗿"):
        u_data = get_user(chat_id)
        ref_link = f"https://t.me/{BOT_USERNAME}?start={chat_id}"
        c_msg = bot_settings["custom_messages"].get("refer", {})
        
        txt = build_refer_text(u_data)
        
        kb = [[{"text": "COPY LINK", "icon_custom_emoji_id": "5192739271886282680", "copy_text": {"text": ref_link}, "style": "success"}]]
        for b in c_msg.get("buttons", []): 
            b_copy = b.copy()
            if "style" not in b_copy: b_copy["style"] = "primary"
            kb.append([b_copy])
        kb.append([{"text": "CLOSE", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}])
        
        send_message(chat_id, txt, reply_markup={"inline_keyboard": kb})

    elif text == "𝗪𝗜𝗧𝗛𝗗𝗥𝗔𝗪𝗔𝗟":
        u_data = get_user(chat_id)
        bal = u_data.get('balance', 0.0)
        
        c_msg = bot_settings["custom_messages"].get("withdrawal", {})
        txt = build_withdraw_profile_text(u_data)
        
        kb = []
        _row = []
        for m in bot_settings["w_methods"]:
            _row.append({"text": m.strip(), "icon_custom_emoji_id": wm_label(m) or "5190899075968441286", "callback_data": f"sel_wm_{m.strip()}", "style": "primary"})
            if len(_row) == 2:
                kb.append(_row); _row = []
        if _row: kb.append(_row)
        
        for b in c_msg.get("buttons", []): 
            b_copy = b.copy()
            if "style" not in b_copy: b_copy["style"] = "primary"
            kb.append([b_copy])
        kb.append([{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "close_msg", "style": "danger"}])
        send_message(chat_id, txt, reply_markup={"inline_keyboard": kb})

    elif text == "𝗔𝗱𝗺𝗶𝗻 𝗣𝗮𝗻𝗲𝗹" and is_admin(chat_id):
        send_message(chat_id, get_admin_text(), reply_markup=admin_panel_keyboard())

    elif text == "𝗚𝗘𝗧 𝗡𝗨𝗠𝗕𝗘𝗥":
        local_srvs = set([b["service"] for b in number_batches.values() if b["numbers"]])
        nexa_srvs = set(bot_settings.get("nexa_services", {}).keys())
        voltx_srvs = set(bot_settings.get("voltx_services", {}).keys())
        all_services = local_srvs.union(nexa_srvs).union(voltx_srvs)
        
        if not all_services:
            send_message(chat_id, render_body_text(f"{PEM['no']} No numbers or services available!"))
        else:
            txt, kb = build_services_kb()
            send_message(chat_id, txt, reply_markup={"inline_keyboard": kb})

    elif text == "𝟮𝗙𝗔 𝗢𝗡𝗟𝗜𝗡𝗘" or text == "🔐 2FA ONLINE" or text == "2FA ONLINE":
        txt = "━━━━━━━━━━━━━━━\n《 🔐 <b>2FA ONLINE</b> 》\n━━━━━━━━━━━━━━━\n<i>Generate your 2FA security code instantly using your secret key.</i>\n━━━━━━━━━━━━━━━"
        kb = [[{"text": "Generate 2fa code", "icon_custom_emoji_id": "5353022963132174959", "callback_data": "gen_2fa", "style": "success"}],
              [{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]]
        send_message(chat_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})

    elif text == "𝗦𝗨𝗣𝗣𝗢𝗥𝗧":
        c_msg = bot_settings["custom_messages"].get("support", {})
        txt = render_body_text(f"{PEM['msg']} 𝑪𝒐𝒏𝒕𝒂𝒄𝒕 𝑼𝒔 𝑭𝒐𝒓 𝑨𝒏𝒚 𝑯𝒆𝒍𝒑")
        kb = []
        for b in c_msg.get("buttons", []):
            b_copy = b.copy()
            if "style" not in b_copy: b_copy["style"] = "primary"
            kb.append([b_copy])
            
        sup_link = bot_settings.get("support_link", "")
        if sup_link:
            kb.insert(0, [{"text": "Contact Support", "icon_custom_emoji_id": "5337302974806922068", "url": sup_link, "style": "success"}])
            
        kb.append([{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}])
        send_message(chat_id, txt, reply_markup={"inline_keyboard": kb} if kb else None)

def _record_number_rates(items):
    """যে ব্যাচ থেকে নাম্বার নেওয়া হলো তার রেট (থাকলে) নাম্বারের সাথে মনে রাখে — OTP এলে ওই রেটেই টাকা দেওয়া হয়।
    Firebase key-তে শুধু সংখ্যা হলে অ্যারে হয়ে যায়, তাই key-এর আগে 'n' বসানো।"""
    rates = bot_settings.setdefault("number_rates", {})
    for b_id, n_obj in items:
        b = number_batches.get(b_id)
        if not b: continue
        key = "n" + re.sub(r"\D", "", str(n_obj.get("num", "")))
        try: r = float(b.get("price", 0) or 0)
        except Exception: r = 0.0
        if r > 0: rates[key] = r
        else: rates.pop(key, None)
    if len(rates) > 20000:
        for k in list(rates.keys())[:2000]:
            rates.pop(k, None)

def _otp_limit_for_iso(iso):
    """Shuvo Control > OTP Limit: এই দেশে একই নাম্বারে সর্বোচ্চ কয়টা OTP-তে টাকা যোগ হবে (0 = সীমা নেই)।"""
    try:
        lim = bot_settings.get("otp_limits") or {}
        if not lim:
            return 0
        for c in _countries_for_iso(iso):
            v = int(lim.get(c, 0) or 0)
            if v > 0:
                return v
    except Exception:
        pass
    return 0

def _reward_limited(num, iso, service, prog):
    """_reward_for_number, কিন্তু ওই নাম্বারে এটা prog নম্বর OTP আর দেশের OTP Limit পার হয়ে গেলে 0 (টাকা নেই, OTP ইনবক্সে যাবে)।"""
    r = _reward_for_number(num, iso, service)
    if r > 0:
        lim = _otp_limit_for_iso(iso)
        if lim > 0 and int(prog or 1) > lim:
            return 0.0
    return r

def _reward_for_number(num, iso, service=None):
    """OTP-র টাকা: নাম্বার যে ব্যাচের রেটে নেওয়া হয়েছিল সেই রেট; না থাকলে আগের নিয়ম (Country Prices/otp_reward)।"""
    base = get_otp_reward(iso, service)
    try:
        key = "n" + re.sub(r"\D", "", str(num))
        r = float(bot_settings.get("number_rates", {}).get(key, 0) or 0)
    except Exception:
        r = 0.0
    if r > 0 and base > 0:        # base == 0 মানে TikTok-Myanmar টগল OFF — তখন টাকা নেই
        return r
    return base

def _remove_taken_numbers(items):
    """যে নাম্বার দেওয়া হয়ে গেছে (শেয়ার লিমিট পূরণ) সেটা বটের স্টক/ফাইল থেকে মুছে ফেলে।
    OTP ওনার খোঁজা হয় user_active_sessions ও nexa_assigned_numbers থেকে, তাই স্টক থেকে মুছলেও ইউজার OTP পাবে।"""
    lim = max(1, int(bot_settings.get("num_share", 1) or 1))
    try:
        _record_number_rates(items)
    except Exception as _e:
        print(f"⚠️ number rate record failed: {_e}", flush=True)
    for b_id, n_obj in items:
        b = number_batches.get(b_id)
        if not b: continue
        if n_obj.get("shares", 0) >= lim:
            b["numbers"] = [x for x in b["numbers"] if x is not n_obj]

OLD_NUMBER_OTP_WINDOW = 20 * 60   # নাম্বার বদলানোর পর এত সেকেন্ড পর্যন্ত পুরনো নাম্বারের OTP আগের ইউজারের কাছে যাবে

def _clean_num(n):
    return str(n).replace("+", "").replace(" ", "").replace("-", "").strip()

def _remember_released_numbers(chat_id, nums):
    """ইউজার নাম্বার বদলালে পুরনো নাম্বারগুলো (ইউজার সহ) সময়সহ সেভ রাখে — Firebase-এ সেভ হয়, রিস্টার্টেও থাকে।"""
    rel = bot_settings.setdefault("released_numbers", {})
    now = time.time()
    for n in nums:
        c = _clean_num(n)
        if c:
            rel[c] = [chat_id, now]
    for k in [k for k, v in rel.items() if now - float(v[1]) > OLD_NUMBER_OTP_WINDOW]:
        rel.pop(k, None)
    if len(rel) > 5000:
        for k in sorted(rel, key=lambda x: rel[x][1])[:len(rel) - 5000]:
            rel.pop(k, None)

def _find_released_owner(clean_api_num):
    """পুরনো (বদলে ফেলা) নাম্বারের মালিক — শুধু সময়সীমার ভেতরে।"""
    rel = bot_settings.get("released_numbers") or {}
    now = time.time()
    for k, v in list(rel.items()):
        try:
            if now - float(v[1]) > OLD_NUMBER_OTP_WINDOW:
                continue
            if k == clean_api_num or (len(k) >= 8 and k.endswith(clean_api_num[-8:])) or (len(clean_api_num) >= 8 and clean_api_num.endswith(k[-8:])):
                return v[0]
        except Exception:
            continue
    return None

NUMBER_AUTO_EXPIRE = False   # True করলে আবার ৩০ মিনিট পর অটো-এক্সপায়ার চালু হবে
NUMBER_LIFETIME = 30 * 60   # নাম্বার নেওয়ার ৩০ মিনিট পর মেয়াদ শেষ

def number_expiry_worker():
    """নাম্বার নেওয়ার ৩০ মিনিট পর ওই নাম্বার ডিলেট করে, মেসেজে 'Number Expired' বাটন বসায়।
    বাটনে চাপ দিলে ইউজার ওই একই রেঞ্জ (সার্ভিস + দেশ) থেকে আবার নাম্বার পায়।"""
    while True:
        time.sleep(15)
        try:
            now = time.time()
            for chat_id, sess in list(user_active_sessions.items()):
                t0 = sess.get("t")
                if not NUMBER_AUTO_EXPIRE:
                    continue   # নাম্বার নিজে থেকে রিমুভ হবে না, Expired মেসেজও আসবে না
                if not t0 or now - t0 < NUMBER_LIFETIME:
                    continue
                again_cb = None
                for row in sess.get("kb", []) or []:
                    for b in row:
                        if isinstance(b, dict) and str(b.get("callback_data", "")).startswith("c_n_"):
                            again_cb = b["callback_data"]
                if user_active_sessions.get(chat_id) is not sess:
                    continue
                nums = sess.get("nums", [])
                _remember_released_numbers(chat_id, nums)
                for num in nums:
                    for _k in (num, str(num).replace("+", "")):
                        if _k in nexa_assigned_numbers:
                            del nexa_assigned_numbers[_k]
                save_db()
                user_active_sessions.pop(chat_id, None)
                if sess.get("closed"):
                    continue
                kb = [[{"text": "Number Expired", "icon_custom_emoji_id": "5336997731481193790", "callback_data": again_cb or "ignore", "style": "danger"}]]
                try:
                    delete_message(chat_id, sess["msg_id"])   # নাম্বার নেওয়ার মেসেজ মুছে যায়
                    send_message(chat_id, render_body_text(f"{_E('6206110936789423908','❌')} 𝐘𝐨𝐮𝐫 𝐍𝐮𝐦𝐛𝐞𝐫 𝐇𝐚𝐬 𝐄𝐱𝐩𝐢𝐫𝐞𝐝. {_E('4904882772637648609','⏰')}"), reply_markup={"inline_keyboard": kb})
                except Exception:
                    pass
        except Exception:
            pass

def expire_previous_number(chat_id):
    if chat_id in user_active_sessions:
        prev_data = user_active_sessions[chat_id]
        prev_msg_id = prev_data["msg_id"]
        nums = prev_data["nums"]
        _remember_released_numbers(chat_id, nums)
        
        # Remove from Nexa system so no more messages go to inbox
        for num in nums:
            for _k in (num, str(num).replace("+", "")):
                if _k in nexa_assigned_numbers:
                    del nexa_assigned_numbers[_k]
        save_db()
        
        # Edit previous message and add Expired button
        kb = [[{"text": "Number Expired", "icon_custom_emoji_id": "5336997731481193790", "callback_data": "ignore", "style": "danger"}]]
        try:
            edit_message(chat_id, prev_msg_id, render_body_text(prev_data.get("wait_text") or WAITING_SMS_TEXT), reply_markup={"inline_keyboard": kb})
        except:
            pass
        del user_active_sessions[chat_id]

# ==========================================
# Callback Query Handler
# ==========================================
def handle_callback(call):
    global total_assigned_stats
    chat_id = call["message"]["chat"]["id"]
    chat_type = call["message"]["chat"].get("type", "private")
    data = call.get("data", "")

    # 🌟 Button Loading Fix: Give Response to Telegram immediately when button pressed, so button does not get stuck!
    if not data.startswith("test_p_conn_") and not data.startswith("c_n_") and not data.startswith("g_c_") and not data.startswith("cc_") and data != "ulb_rank" and not (data.startswith("sel_wm_") and not bot_settings.get("withdraw_on", True)):
        try: threading.Thread(target=answer_callback, args=(call["id"],)).start()
        except: pass

    if chat_type != "private" and not (data.startswith("wapp_") or data.startswith("wrej_")):
        return

    _remember_user_name(call.get("from"))
    msg_id = call["message"]["message_id"]

    if chat_type == "private":
        if is_user_banned(chat_id):
            answer_callback(call["id"], "🚫 You are banned from using this bot!", show_alert=True)
            return

        if not check_force_join(chat_id) and data != "check_fj":
            send_force_join_msg(chat_id)
            return

    if data == "check_fj":
        if check_force_join(chat_id):
            delete_message(chat_id, msg_id)
            send_message(chat_id, render_body_text(f"{PEM['ok']} Thanks for joining! You can now use the bot."), reply_markup=main_menu(chat_id))
            
            # --- PROCESS PENDING REFERRAL ---
            u_data = _get_local_user(chat_id)
            if u_data.get("referred_by") and not u_data.get("ref_paid"):
                inviter = u_data["referred_by"]
                _update_local_user(chat_id, {"ref_paid": True})
                reward = bot_settings.get("refer_reward", 0.2)
                update_balance(inviter, reward)
                _increment_local_user(inviter, "total_refers", 1)
                ref_msg = (
                    f"{PEM['gift']} <b>New Referral !</b>\n"
                    f"------------------\n"
                    f"🔥 <b>You Received {reward} INR</b>\n"
                    f"------------------\n"
                    f"{PEM['user']} <b>From User ID:</b> <code>{chat_id}</code>"
                )
                send_message(inviter, render_body_text(ref_msg))
        else:
            answer_callback(call["id"], "❌ You haven't joined all channels yet!", show_alert=True)
        return

    if data == "close_msg":
        delete_message(chat_id, msg_id)
        _cs = user_active_sessions.get(chat_id)
        if _cs and _cs.get("msg_id") == msg_id:
            _cs["closed"] = True   # ইউজার নিজেই মেসেজ বন্ধ করেছে — মেয়াদ শেষের মেসেজ আর পাঠানো হবে না
        
    elif data == "cancel_state":
        if chat_id in user_states: del user_states[chat_id]
        if chat_id in temp_data: del temp_data[chat_id]
        delete_message(chat_id, msg_id)

    elif data == "cancel_2fa":
        if chat_id in user_states: del user_states[chat_id]
        if chat_id in temp_data: del temp_data[chat_id]
        txt = "━━━━━━━━━━━━━━━\n《 🔐 <b>2FA ONLINE</b> 》\n━━━━━━━━━━━━━━━\n<i>Generate your 2FA security code instantly using your secret key.</i>\n━━━━━━━━━━━━━━━"
        kb = [[{"text": "Generate 2fa code", "icon_custom_emoji_id": "5353022963132174959", "callback_data": "gen_2fa", "style": "success"}],
              [{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]]
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data == "gen_2fa":
        user_states[chat_id] = "wait_for_2fa_key"
        temp_data[chat_id] = {"msg_id": msg_id}
        txt = "━━━━━━━━━━━━━━━\n《 🔑 <b>ENTER 2FA KEY</b> 》\n━━━━━━━━━━━━━━━\n📝 <b>SEND YOUR 2FA SECRET KEY</b>\n━━━━━━━━━━━━━━━"
        kb = {"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "cancel_2fa", "style": "danger"}]]}
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup=kb)
        answer_callback(call["id"])

    elif data.startswith("ref_2fa_"):
        secret = data.replace("ref_2fa_", "")
        try:
            totp = pyotp.TOTP(secret)
            code = totp.now()
            remaining_time = 30 - (int(time.time()) % 30)
            
            success_txt = (
                f"━━━━━━━━━━━━━━━\n"
                f"《 🔐 <b>2FA CODE</b> 》\n"
                f"━━━━━━━━━━━━━━━\n"
                f"🔐 <b>CODE:</b> <code>{code}</code>\n"
                f"━━━━━━━━━━━━━━━\n"
                f"🕓 <b>EXPIRES IN:</b> {remaining_time}s\n"
                f"━━━━━━━━━━━━━━━"
            )
            kb = [[{"text": f"Click to copy {code}", "icon_custom_emoji_id": "5353022963132174959", "copy_text": {"text": code}, "style": "success"}],
                  [{"text": "Refresh", "icon_custom_emoji_id": "5420155432272438703", "callback_data": f"ref_2fa_{secret}", "style": "primary"},
                   {"text": "New Code", "icon_custom_emoji_id": "5352552689983067014", "callback_data": "gen_2fa", "style": "danger"}],
                  [{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]]
            
            edit_message(chat_id, msg_id, render_body_text(success_txt), reply_markup={"inline_keyboard": kb})
        except:
            answer_callback(call["id"], "❌ Error refreshing code!", show_alert=True)

    elif data == "cancel_abhi_edit":
        if chat_id in user_states: del user_states[chat_id]
        if chat_id in temp_data: del temp_data[chat_id]
        edit_message(chat_id, msg_id, render_body_text("🕹 <b>SHUVO CONTROL PANEL</b>"), reply_markup=abhi_control_keyboard())
        
    elif data == "dummy_alert":
        answer_callback(call["id"], "This feature will be added later!", show_alert=True)
        
    elif data == "refresh_traffic":
        txt, markup = build_traffic_ui()
        edit_message(chat_id, msg_id, txt, reply_markup=markup)
        _track_live_traffic(chat_id, msg_id)

    elif data == "ulb_refresh":
        txt, markup = build_user_leaderboard()
        edit_message(chat_id, msg_id, txt, reply_markup=markup)

    elif data == "ulb_rank":
        answer_callback(call["id"], user_rank_text(chat_id), show_alert=True)

    elif data.startswith("exp_rng_"):
        srv_query = data.replace("exp_rng_", "")
        
        country_stats = {}
        current_time = time.time()
        for t in recent_traffic:
            if current_time - t.get("time", 0) <= 3600:
                if t.get("service", "").startswith(srv_query):
                    iso = t.get("iso", "XX")
                    flag = t.get("flag", "🌍")
                    if iso not in country_stats:
                        country_stats[iso] = {"count": 0, "flag": flag}
                    country_stats[iso]["count"] += 1
        
        if not country_stats:
            answer_callback(call["id"], "❌ No recent traffic found for this service!", show_alert=True)
            return
            
        kb = []
        for iso, c_data in sorted(country_stats.items(), key=lambda x: x[1]["count"], reverse=True):
            count = c_data["count"]
            c_name = iso
            emoji_id = "5780471598922337683"
            for code, fdata in bot_settings.get("premium_flags", {}).items():
                if fdata.get("iso") == iso:
                    c_name = fdata.get("name", iso)
                    if "id" in fdata: emoji_id = fdata["id"]
                    break
            
            btn_text = f"{c_name} ({iso}) - {count} OTP"
            kb.append([{"text": btn_text, "icon_custom_emoji_id": emoji_id, "callback_data": f"exp_c_{srv_query}_{iso}", "style": "primary"}])
            
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "refresh_traffic", "style": "danger"}])
        
        app_full_name, prem_app_html = get_service_info_html(srv_query)
        edit_message(chat_id, msg_id, render_body_text(f"📊 <b>Explore Service: {prem_app_html} {app_full_name}</b>\n\nSelect a country to view available ranges:"), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data.startswith("exp_c_"):
        parts = data.split("_")
        srv_query = parts[2]
        iso_query = parts[3]
        
        nums = []
        current_time = time.time()
        for t in recent_traffic:
            if current_time - t.get("time", 0) <= 3600:
                if t.get("service", "").startswith(srv_query) and t.get("iso") == iso_query:
                    num = t.get("number", "").replace("+", "").strip()
                    if num: nums.append(num)
        
        if not nums:
            answer_callback(call["id"], "❌ No recent numbers found for this country!", show_alert=True)
            return
            
        # Only take range from Nexa Services (not Search Countries, as those only have country codes)
        known_ranges = set()
        for s_name, c_dict in bot_settings.get("nexa_services", {}).items():
            for c_name, r_list in c_dict.items():
                for r in r_list:
                    known_ranges.add(r)
                    
        sorted_known = sorted(list(known_ranges), key=len, reverse=True)
        
        r_counts = Counter()
        for num in nums:
            matched = False
            for r in sorted_known:
                if num.startswith(r):
                    r_counts[r] += 1
                    matched = True
                    break
            if not matched:
                if len(num) >= 7:
                    r_counts[num[:7]] += 1
                else:
                    r_counts[num] += 1
                    
        r_list = r_counts.most_common(12)
        
        kb = []
        for r, count in r_list:
            # One button per line
            kb.append([{"text": f"{r} ({count})", "icon_custom_emoji_id": "5352862640592949843", "copy_text": {"text": r}, "style": "primary"}])
            
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"exp_rng_{srv_query}", "style": "danger"}])
        
        app_full_name, prem_app_html = get_service_info_html(srv_query)
        prem_flag_html = get_flag_info_html(iso_query)
        
        edit_message(chat_id, msg_id, render_body_text(f"📊 <b>Ranges for {prem_app_html} {app_full_name} - {prem_flag_html} {iso_query}</b>\n\nClick on any range to copy it."), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    # --- User Management Flows Integration ---
    elif data == "user_management":
        edit_message(chat_id, msg_id, get_user_management_text(), reply_markup=user_management_keyboard())

    elif data == "um_manage_balance":
        user_states[chat_id] = "wait_for_um_bal_uid"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the User ID or @username to Manage Balance:"), reply_markup=get_cancel_kb())
        
    elif data == "um_ban_unban":
        user_states[chat_id] = "wait_for_um_ban_uid"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the User ID or @username to Ban or Unban:"), reply_markup=get_cancel_kb())

    elif data == "um_user_profile":
        user_states[chat_id] = "wait_for_um_prof_uid"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the User ID or User Name to View Profile:"), reply_markup=get_cancel_kb())

    # --- Menu Design Integration ---
    elif data == "menu_design_list":
        edit_message(chat_id, msg_id, render_body_text(f"🎨 <b>Menu Design Editor</b>\n\nSelect a menu block to edit its Body Text and Inline Buttons. You can use Premium Emojis too!"), reply_markup=menu_design_list_keyboard())

    elif data == "md_reset_defaults":
        bot_settings["custom_messages"] = DEFAULT_CUSTOM_MESSAGES.copy()
        save_db()
        answer_callback(call["id"], "✅ Resetted to Premium Defaults!", show_alert=True)

    elif data.startswith("md_edit_"):
        answer_callback(call["id"])
        if chat_id in user_states: del user_states[chat_id]
        if chat_id in temp_data: del temp_data[chat_id]
        key = data.replace("md_edit_", "")
        cm_text = render_body_text(bot_settings["custom_messages"].get(key, {}).get("text", "..."))
        try:
            edit_message(chat_id, msg_id, render_body_text(f"🎨 <b>Editing: {key.upper()}</b>\n\nPreview of current Text:\n{cm_text}"), reply_markup=menu_edit_options_keyboard(key))
        except: pass

    elif data.startswith("md_text_"):
        key = data.replace("md_text_", "")
        user_states[chat_id] = "wait_for_menu_text"
        temp_data[chat_id] = {"msg_id": msg_id, "menu_key": key}
        edit_message(chat_id, msg_id, render_body_text(f"📝 <b>Edit Body: {key.upper()}</b>\n\nSend the new text. You can use Premium Emojis directly here.\n(Use standard HTML like <b>bold</b>, <i>italic</i> for formatting)"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"md_edit_{key}", "style": "danger"}]]})

    elif data.startswith("md_btns_"):
        answer_callback(call["id"]) 
        if chat_id in user_states: del user_states[chat_id] 
        if chat_id in temp_data: del temp_data[chat_id]
        key = data.replace("md_btns_", "")
        try:
            edit_message(chat_id, msg_id, render_body_text(f"⚙️ <b>Edit Inline Buttons: {key.upper()}</b>"), reply_markup=menu_buttons_list_keyboard(key))
        except: pass

    elif data.startswith("md_addbtn_"):
        key = data.replace("md_addbtn_", "")
        user_states[chat_id] = "wait_for_menu_btn"
        temp_data[chat_id] = {"msg_id": msg_id, "menu_key": key}
        edit_message(chat_id, msg_id, render_body_text(f"➕ <b>Add Button: {key.upper()}</b>\n\nSend custom button in this format:\n<code>Button Text - https://link.com</code>\n\n<i>(Only normal Emojis supported here!)</i>"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"md_btns_{key}", "style": "danger"}]]})

    elif data.startswith("md_delbtn_"):
        parts = data.split("_")
        key = parts[2]
        b_idx = int(parts[3])
        if b_idx < len(bot_settings["custom_messages"][key]["buttons"]):
            del bot_settings["custom_messages"][key]["buttons"][b_idx]
            save_db()
            answer_callback(call["id"], "✅ Button Deleted!", show_alert=True)
            edit_message(chat_id, msg_id, render_body_text(f"⚙️ <b>Edit Inline Buttons: {key.upper()}</b>"), reply_markup=menu_buttons_list_keyboard(key))

    elif data.startswith("sel_wm_"):
        if not bot_settings.get("withdraw_on", True):
            answer_callback(call["id"], "❌ Withdrawals are currently disabled.", show_alert=True)
            return
        method = data.replace("sel_wm_", "")
        bal = get_user(chat_id).get('balance', 0.0)
        min_w = bot_settings['min_withdraw']
        
        if bal < min_w:
            answer_callback(call["id"], f"❌ Insufficient balance! Minimum {min_w} ৳ required.", show_alert=True)
            return
            
        temp_data[chat_id] = {"method": method, "balance": bal, "msg_id": msg_id}
        user_states[chat_id] = "wait_for_withdraw_amount"
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['ok']} Method: {method}\n💰 Available Balance: {_fm(bal)} ৳\n\n📝 Enter the amount you want to withdraw (Min: {min_w} ৳):"), reply_markup=get_cancel_kb())
        answer_callback(call["id"])

    elif data == "test_message_flow":
        user_states[chat_id] = "wait_for_test_service"
        temp_data[chat_id] = {}
        edit_message(chat_id, msg_id, render_body_text("🧪 <b>Test Mode</b>\n\n📝 Send the Service Name (e.g., IG):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "system_settings", "style": "danger"}]]})

    elif data == "manage_emojis":
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['star']} <b>Premium Emoji Management</b>\n\nUpload your TXT files or manually add them below:"), reply_markup=emoji_settings_keyboard())

    elif data == "up_flags_txt":
        user_states[chat_id] = "wait_for_flag_txt"
        edit_message(chat_id, msg_id, render_body_text("📂 Please upload the <b>Flag Emojis</b> <code>.txt</code> file."), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "manage_emojis", "style": "danger"}]]})

    elif data == "up_apps_txt":
        user_states[chat_id] = "wait_for_app_txt"
        edit_message(chat_id, msg_id, render_body_text("📂 Please upload the <b>Service Apps</b> <code>.txt</code> file."), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "manage_emojis", "style": "danger"}]]})

    elif data == "add_single_emoji":
        user_states[chat_id] = "wait_for_emoji_extract"
        edit_message(chat_id, msg_id, render_body_text("📝 Send any Premium Emoji (e.g.: 🇧🇩 or 🚫):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "manage_emojis", "style": "danger"}]]})

    elif data == "dl_flags_txt":
        content = generate_emoji_txt("flags")
        if content:
            send_document(chat_id, "Flag_Emojis.txt", content)
            answer_callback(call["id"], "✅ Downloaded!")
        else:
            answer_callback(call["id"], "❌ No Flag Emojis found!", show_alert=True)

    elif data == "dl_apps_txt":
        content = generate_emoji_txt("apps")
        if content:
            send_document(chat_id, "Service_Apps.txt", content)
            answer_callback(call["id"], "✅ Downloaded!")
        else:
            answer_callback(call["id"], "❌ No App Emojis found!", show_alert=True)

    elif data == "del_all_flags":
        bot_settings["premium_flags"] = {}
        save_db()
        answer_callback(call["id"], "✅ All Premium Flags Deleted Successfully!", show_alert=True)

    elif data == "broadcast_msg":
        user_states[chat_id] = "wait_for_broadcast"
        edit_message(chat_id, msg_id, render_body_text("📢 <b>Broadcast Mode</b>\n\nSend the message you want to broadcast (Text, Photo, Video, File etc)."), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "back_to_admin", "style": "danger"}]]})

    elif data.startswith("nb_yes_") or data.startswith("nb_no_"):
        if not is_admin(chat_id):
            return
        _is_yes = data.startswith("nb_yes_")
        _token = data.split("_", 2)[2]
        _pending = pending_num_broadcasts.pop(_token, None)  # pop করা হয় যাতে দুইবার চাপলে দুইবার ব্রডকাস্ট না যায়
        if not _pending:
            edit_message(chat_id, msg_id, render_body_text("⚠️ <b>This broadcast prompt has expired.</b>"))
        elif _is_yes:
            edit_message(chat_id, msg_id, render_body_text(f"{PEM['ok']} <b>Broadcast started...</b>"))
            threading.Thread(target=broadcast_new_numbers, args=(chat_id, _pending["txt"], _pending["kb"]), daemon=True).start()
        else:
            edit_message(chat_id, msg_id, render_body_text("❌ <b>Broadcast cancelled.</b>"))

    elif data == "upload_num":
        user_states[chat_id] = "wait_for_txt"
        edit_message(chat_id, msg_id, render_body_text("📂 Please upload the numbers in a <b>.txt</b> file."), reply_markup={"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]]})

    elif data == "delete_files":
        kb = []
        for b_id, b_data in number_batches.items():
            kb.append([{"text": f"{b_data['filename']} ({len(b_data['numbers'])})", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"del_b_{b_id}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "primary"}])
        txt = "🗑 Select a file to delete:" if len(kb) > 1 else f"{PEM['no']} No files found."
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})

    elif data.startswith("del_b_"):
        b_id = data.split("del_b_")[1]
        if b_id in number_batches:
            del number_batches[b_id]
            save_db()
            answer_callback(call["id"], "✅ File deleted!", show_alert=True)
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "delete_files", "id": call["id"]})

    elif data == "show_used":
        all_nums = set()
        for b in number_batches.values():
            for n in b["numbers"]:
                all_nums.add(n["num"].replace("+", "").strip())
        for n in used_numbers_list:
            all_nums.add(n.replace("+", "").strip())
        otp_used = [n for n in all_nums if n in otp_received_numbers]
        kb = {"inline_keyboard": [[{"text": "Download TXT", "icon_custom_emoji_id": "5257969839313526622", "callback_data": "dl_used", "style": "primary"}], [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]]}
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['ok']} <b>Used Numbers (OTP Received):</b> {len(otp_used)}"), reply_markup=kb)

    elif data == "show_unused":
        all_nums = set()
        for b in number_batches.values():
            for n in b["numbers"]:
                all_nums.add(n["num"].replace("+", "").strip())
        for n in used_numbers_list:
            all_nums.add(n.replace("+", "").strip())
        otp_unused = [n for n in all_nums if n not in otp_received_numbers]
        kb = {"inline_keyboard": [[{"text": "Download TXT", "icon_custom_emoji_id": "5257969839313526622", "callback_data": "dl_unused", "style": "primary"}], [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]]}
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['rocket']} <b>Unused Numbers (No OTP):</b> {len(otp_unused)}"), reply_markup=kb)

    elif data == "dl_used":
        all_nums = set()
        for b in number_batches.values():
            for n in b["numbers"]:
                all_nums.add(n["num"].replace("+", "").strip())
        for n in used_numbers_list:
            all_nums.add(n.replace("+", "").strip())
        otp_used = [n for n in all_nums if n in otp_received_numbers]
        if not otp_used:
            answer_callback(call["id"], "No OTP received numbers found!", show_alert=True)
            return
        content = "\n".join(otp_used).encode('utf-8')
        send_document(chat_id, "used_otp_numbers.txt", content)
        answer_callback(call["id"])

    elif data == "dl_unused":
        all_nums = set()
        for b in number_batches.values():
            for n in b["numbers"]:
                all_nums.add(n["num"].replace("+", "").strip())
        for n in used_numbers_list:
            all_nums.add(n.replace("+", "").strip())
        otp_unused = [n for n in all_nums if n not in otp_received_numbers]
        if not otp_unused:
            answer_callback(call["id"], "All numbers have received OTP!", show_alert=True)
            return
        content = "\n".join(otp_unused).encode('utf-8')
        send_document(chat_id, "unused_no_otp_numbers.txt", content)
        answer_callback(call["id"])

    elif data == "lb_main":
        txt = f"━━━━━━━━━━━━━━━\n《 {PEM['admin']} <b>LEADER BOARD MENU</b> 》\n━━━━━━━━━━━━━━━\n<i>Select a category to view the top performers or history.</i>\n━━━━━━━━━━━━━━━"
        kb = [
            [{"text": "Top Referrers", "icon_custom_emoji_id": "5420145051336485498", "callback_data": "lb_top_refs", "style": "primary"}],
            [{"text": "Top OTP Receivers", "icon_custom_emoji_id": "5353001161878182134", "callback_data": "lb_top_otps", "style": "primary"}],
            [{"text": "Withdrawal History", "icon_custom_emoji_id": "5348469219761626211", "callback_data": "lb_w_history", "style": "success"}],
            [{"text": "Back to Admin", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]
        ]
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})

    elif data in ("cc_remove", "cc_add"):
        sess = user_active_sessions.get(chat_id)
        if not sess or sess.get("msg_id") != msg_id or not sess.get("kb"):
            answer_callback(call["id"], "Session expired. Please get a new number.", show_alert=True)
            return
        remove = (data == "cc_remove")
        set_user_cc_removed(chat_id, remove)
        new_kb = apply_cc_toggle(sess["kb"], sess.get("nums", []), remove)
        sess["kb"] = new_kb
        edit_message(chat_id, msg_id, render_body_text(sess.get("wait_text") or WAITING_SMS_TEXT), reply_markup={"inline_keyboard": new_kb})
        answer_callback(call["id"])

    elif data == "lb_clear_otps":
        if not is_admin(chat_id):
            answer_callback(call["id"], "Admin only!", show_alert=True)
            return
        txt = f"━━━━━━━━━━━━━━━\n⚠️ <b>CLEAR OTP LEADER BOARD?</b>\n━━━━━━━━━━━━━━━\n<i>Top OTP Receivers list will restart from zero.\nUsers' balance, profile and Total OTPs will NOT change.</i>\n━━━━━━━━━━━━━━━"
        kb = [[{"text": "Yes, Clear", "icon_custom_emoji_id": "5420155432272438703", "callback_data": "lb_clear_otps_yes", "style": "danger"},
               {"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "lb_top_otps", "style": "success"}]]
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})

    elif data == "lb_clear_otps_yes":
        if not is_admin(chat_id):
            answer_callback(call["id"], "Admin only!", show_alert=True)
            return
        # শুধু লিডারবোর্ডের জন্য baseline সেভ হয় (এখনকার total_otps); ইউজারের আসল total_otps/ব্যালেন্স অপরিবর্তিত থাকে
        _lb_reset_now()
        answer_callback(call["id"], "OTP Leader Board cleared!", show_alert=True)
        edit_message(chat_id, msg_id, render_body_text("━━━━━━━━━━━━━━━\n📩 <b>TOP 10 OTP RECEIVERS</b>\n━━━━━━━━━━━━━━━\n└ <i>Leader board cleared. Counting restarted.</i>\n━━━━━━━━━━━━━━━"), reply_markup={"inline_keyboard": [[{"text": "Refresh", "icon_custom_emoji_id": "5420155432272438703", "callback_data": "lb_top_otps", "style": "success"}, {"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "lb_main", "style": "danger"}]]})

    elif data.startswith("lb_"):
        sub = data.replace("lb_", "")
        edit_message(chat_id, msg_id, render_body_text("⌛ <i>Fetching Data...</i>"))
        
        num_map = {"1": "1️⃣", "2": "2️⃣", "3": "3️⃣", "4": "4️⃣", "5": "5️⃣", "6": "6️⃣", "7": "7️⃣", "8": "8️⃣", "9": "9️⃣", "0": "0️⃣"}
        def get_p_num(n): return "".join([num_map.get(c, c) for c in str(n)])
        
        try:
            if sub == "top_refs":
                title, field, limit_n, icon = "TOP 10 REFERRERS", "total_refers", 10, PEM.get('user', '👥')
                res_txt = ""
                count = 1
                if not res_txt:
                    sorted_users = sorted(local_users_db.items(), key=lambda x: x[1].get(field, 0), reverse=True)[:limit_n]
                    for uid, d in sorted_users:
                        if d.get(field, 0) > 0:
                            p = "└" if count == limit_n else "├"
                            res_txt += f"{p} {get_p_num(count)} <a href='tg://user?id={uid}'>{uid}</a> ➔ <b>{d.get(field,0)}</b>{_lb_name(uid)}\n"
                            count += 1
                if not res_txt: res_txt = "└ <i>No data found.</i>\n"

            elif sub == "top_otps":
                title, field, limit_n, icon = "TOP 10 OTP RECEIVERS", "total_otps", 10, PEM.get('msg', '📩')
                res_txt = ""
                count = 1
                LB_MIN_OTP = 50
                _base = bot_settings.get("lb_otp_baseline", {}) or {}
                # লিডারবোর্ডের সংখ্যা = এখনকার total_otps − শেষ Clear এর সময়ের total_otps (ইউজারের আসল ডাটা বদলায় না)
                _lb_rows = []
                for _uid, _d in local_users_db.items():
                    _cnt = max(0, int(_d.get(field, 0) or 0) - int(_base.get(str(_uid), 0) or 0))
                    if _cnt >= LB_MIN_OTP:
                        _lb_rows.append((_uid, _cnt))
                _lb_rows.sort(key=lambda x: x[1], reverse=True)
                for uid, cnt in _lb_rows[:limit_n]:
                    p = "└" if count == min(limit_n, len(_lb_rows)) else "├"
                    res_txt += f"{p} {get_p_num(count)} <a href='tg://user?id={uid}'>{uid}</a> ➔ <b>{cnt}</b>{_lb_name(uid)}\n"
                    count += 1
                if not res_txt: res_txt = f"└ <i>No data found. (Minimum {LB_MIN_OTP} OTP needed)</i>\n"

            elif sub == "w_history":
                title, limit_n, icon = "LAST 10 WITHDRAWALS", 10, PEM.get('money', '💸')
                res_txt = ""
                count = 1
                if not res_txt:
                    sorted_ws = sorted(local_withdrawals_db.items(), key=lambda x: x[1].get("timestamp", 0), reverse=True)[:limit_n]
                    for wid, d in sorted_ws:
                        s = str(d.get('status','Pending')).lower()
                        stat_icon = PEM.get('ok','✅') if s in ["approved","success"] else PEM.get('no','❌') if s=="rejected" else "⏳"
                        uid = d.get('user_id','User')
                        p = "└" if count == limit_n else "├"
                        res_txt += f"{p} {get_p_num(count)} <a href='tg://user?id={uid}'>{uid}</a> ➔ <b>{d.get('amount',0)}৳</b> {stat_icon}{_lb_name(uid)}\n"
                        count += 1
                if not res_txt: res_txt = "└ <i>No history found.</i>\n"

            final_msg = f"━━━━━━━━━━━━━━━\n{icon} <b>{title}</b>\n━━━━━━━━━━━━━━━\n{res_txt}━━━━━━━━━━━━━━━"
            kb = [[{"text": "Refresh", "icon_custom_emoji_id": "5420155432272438703", "callback_data": data, "style": "success"}, {"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "lb_main", "style": "danger"}]]
            if sub == "top_otps" and is_admin(chat_id):
                kb.insert(0, [{"text": "Clear OTP Leader Board", "icon_custom_emoji_id": "5422557736330106570", "callback_data": "lb_clear_otps", "style": "danger"}])
            edit_message(chat_id, msg_id, render_body_text(final_msg), reply_markup={"inline_keyboard": kb})

        except Exception as e:
            edit_message(chat_id, msg_id, render_body_text(f"❌ Error: {e}"), reply_markup={"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "lb_main", "style": "danger"}]]})

    elif data == "back_to_admin":
        if chat_id in user_states: del user_states[chat_id]
        edit_message(chat_id, msg_id, get_admin_text(), reply_markup=admin_panel_keyboard())
        
    elif data == "system_settings":
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['gear']} <b>System Settings</b>\nManage advanced bot configurations below:"), reply_markup=system_settings_keyboard())


    # ==========================================
    # 🌟 VoltX Services Management Callbacks
    # ==========================================
    elif data == "manage_vx_srv":
        if "voltx_services" not in bot_settings: bot_settings["voltx_services"] = {}
        vx_srvs = bot_settings["voltx_services"]
        kb = []
        for srv_name in vx_srvs:
            cnt_count = len(vx_srvs[srv_name])
            kb.append([{"text": f"📦 {srv_name} ({cnt_count} countries)", "icon_custom_emoji_id": "5192739271886282680", "callback_data": f"vx_srv_{srv_name}", "style": "primary"}])
        kb.append([{"text": "➕ Add Service", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "vx_add_srv", "style": "success"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_panels", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text(f"📦 <b>VoltX Services Manager</b>\nManage your VoltX API-based services below:"), reply_markup={"inline_keyboard": kb})

    elif data == "vx_add_srv":
        user_states[chat_id] = "wait_vx_srv_name"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the <b>Service Name</b>:\n<i>Example: WhatsApp</i>"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "manage_vx_srv", "style": "danger"}]]})

    elif data.startswith("vx_srv_"):
        srv = data[7:]
        if srv not in bot_settings.get("voltx_services", {}):
            answer_callback(call["id"], "❌ Service not found!", show_alert=True)
            return
        vx_cnt = bot_settings["voltx_services"].get(srv, {})
        kb = []
        for cnt_name, ranges in vx_cnt.items():
            kb.append([{"text": f"🏳️ {cnt_name} ({len(ranges)} ranges)", "icon_custom_emoji_id": "5780471598922337683", "callback_data": f"vx_cnt_{srv}_{cnt_name}", "style": "primary"}])
        kb.append([{"text": "➕ Add Country", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"vx_add_cnt_{srv}", "style": "success"}])
        kb.append([{"text": "🗑 Delete Service", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"vx_del_srv_{srv}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_vx_srv", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text(f"🌍 <b>{srv} Countries</b>\nManage countries for this VoltX service:"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("vx_add_cnt_"):
        srv = data[11:]
        user_states[chat_id] = "wait_vx_cnt_name"
        temp_data[chat_id] = {"msg_id": msg_id, "srv": srv}
        edit_message(chat_id, msg_id, render_body_text(f"📝 Send the <b>Country Name</b> for <b>{srv}</b>:\n<i>Example: India</i>"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"vx_srv_{srv}", "style": "danger"}]]})

    elif data.startswith("vx_cnt_"):
        rest = data[7:]
        parts = rest.split("_", 1)
        if len(parts) < 2:
            return
        srv, cnt = parts[0], parts[1]
        ranges = bot_settings.get("voltx_services", {}).get(srv, {}).get(cnt, [])
        ranges_text = "\n".join([f"• <code>{r}</code>" for r in ranges]) if ranges else "<i>No ranges yet</i>"
        kb = []
        for r in ranges:
            kb.append([{"text": f"❌ {r}", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"vx_dr_{srv}_{cnt}_{r}", "style": "danger"}])
        kb.append([{"text": "➕ Add Range/Prefix", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"vx_add_rng_{srv}_{cnt}", "style": "success"}])
        kb.append([{"text": "🗑 Delete Country", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"vx_del_cnt_{srv}_{cnt}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"vx_srv_{srv}", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text(f"📱 <b>{srv} → {cnt}</b>\n\n{ranges_text}"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("vx_add_rng_"):
        rest = data[11:]
        parts = rest.split("_", 1)
        if len(parts) < 2:
            return
        srv, cnt = parts[0], parts[1]
        user_states[chat_id] = "wait_vx_addr"
        temp_data[chat_id] = {"msg_id": msg_id, "srv": srv, "cnt": cnt}
        edit_message(chat_id, msg_id, render_body_text(f"📝 Send the <b>Number Prefix/Range</b> for <b>{cnt}</b>:\n<i>Example: 88017, 91981XXX</i>"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"vx_cnt_{srv}_{cnt}", "style": "danger"}]]})

    elif data.startswith("vx_dr_"):
        rest = data[6:]
        parts = rest.split("_", 2)
        if len(parts) < 3:
            return
        srv, cnt, rng = parts[0], parts[1], parts[2]
        if srv in bot_settings.get("voltx_services", {}) and cnt in bot_settings["voltx_services"][srv]:
            if rng in bot_settings["voltx_services"][srv][cnt]:
                bot_settings["voltx_services"][srv][cnt].remove(rng)
                save_db()
        answer_callback(call["id"], f"✅ Range {rng} deleted!", show_alert=True)
        handle_callback({"message": call["message"], "data": f"vx_cnt_{srv}_{cnt}", "id": "internal"})

    elif data.startswith("vx_del_srv_"):
        srv = data[11:]
        if srv in bot_settings.get("voltx_services", {}):
            del bot_settings["voltx_services"][srv]
            save_db()
        answer_callback(call["id"], f"✅ Service {srv} deleted!", show_alert=True)
        handle_callback({"message": call["message"], "data": "manage_vx_srv", "id": "internal"})

    elif data.startswith("vx_del_cnt_"):
        rest = data[11:]
        parts = rest.split("_", 1)
        if len(parts) < 2:
            return
        srv, cnt = parts[0], parts[1]
        if srv in bot_settings.get("voltx_services", {}) and cnt in bot_settings["voltx_services"][srv]:
            del bot_settings["voltx_services"][srv][cnt]
            save_db()
        answer_callback(call["id"], f"✅ Country {cnt} deleted!", show_alert=True)
        handle_callback({"message": call["message"], "data": f"vx_srv_{srv}", "id": "internal"})

    elif data.startswith("manage_vx_srv_"):
        # Panel-specific VoltX services (from panel_config_keyboard button)
        idx = int(data.split("_")[3])
        handle_callback({"message": call["message"], "data": "manage_vx_srv", "id": call["id"]})

    elif data == "nexa_control":
        edit_message(chat_id, msg_id, render_body_text(f"🌐 <b>Nexa Control Panel</b>\n\nTotal API Keys: {len(bot_settings.get('nexa_keys', []))}\nManage your Nexa API Keys below:"), reply_markup=nexa_control_keyboard())

    elif data == "add_nexa_key":
        user_states[chat_id] = "wait_for_add_nexa_key"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the new Nexa API Key (e.g. nxa_...):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "nexa_control", "style": "danger"}]]})

    elif data == "view_nexa_keys":
        kb = []
        for idx, key in enumerate(bot_settings.get("nexa_keys", [])):
            safe_name = key[:10] + "..." if len(key)>10 else key
            kb.append([{"text": f"Delete {safe_name}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_nxa_{idx}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "nexa_control", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text("🗑 <b>Select Nexa Key to Delete:</b>"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("del_nxa_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings.get("nexa_keys", [])):
            del bot_settings["nexa_keys"][idx]
            save_db()
            answer_callback(call["id"], "✅ Nexa Key Deleted!", show_alert=True)
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "view_nexa_keys", "id": call["id"]})

    elif data == "nexa_search_country":
        kb = []
        for idx, c in enumerate(bot_settings.get("search_countries", [])):
            kb.append([{"text": f"Delete {c}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_sc_{idx}", "style": "danger"}])
        kb.append([{"text": "Add Country Code", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_search_country", "style": "success"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "nexa_control", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text("🌍 <b>Allowed Search Countries:</b>\nOnly these country codes will be allowed in Search Number."), reply_markup={"inline_keyboard": kb})

    elif data == "add_search_country":
        user_states[chat_id] = "wait_for_add_sc"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the Country Code (e.g. 880 or 92):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "nexa_search_country", "style": "danger"}]]})

    elif data.startswith("del_sc_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings.get("search_countries", [])):
            del bot_settings["search_countries"][idx]
            save_db()
            answer_callback(call["id"], "✅ Country Deleted!", show_alert=True)
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "nexa_search_country", "id": call["id"]})

    elif data == "manage_nexa_srv":
        kb = []
        srvs = bot_settings.get("nexa_services", {})
        apps_db = bot_settings.get("premium_apps", {})
        for srv in srvs:
            emoji_id = "5257969839313526622"
            for app_key, app_data in apps_db.items():
                if srv.upper() == app_key or srv.upper() in app_key or app_key in srv.upper():
                    if "id" in app_data:
                        emoji_id = app_data["id"]
                        break
            kb.append([{"text": f"{srv}", "icon_custom_emoji_id": emoji_id, "callback_data": f"nx_srv_{srv}", "style": "primary"}])
        kb.append([{"text": "Add New Service", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "nx_add_srv", "style": "success"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "nexa_control", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text("📦 <b>Nexa Services Manager</b>\nManage your API-based dynamic services below:"), reply_markup={"inline_keyboard": kb})

    elif data == "nx_add_srv":
        user_states[chat_id] = "wait_nx_srv_name"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Enter Service Name (e.g. TELEGRAM):"), reply_markup=get_cancel_kb())

    elif data.startswith("nx_srv_"):
        srv = data.replace("nx_srv_", "")
        kb = []
        countries = bot_settings["nexa_services"].get(srv, {})
        flags_db = bot_settings.get("premium_flags", {})
        for c in countries:
            emoji_id = "5780471598922337683"
            _fd = _flag_data_for_country(c)
            if _fd and _fd.get("id"):
                emoji_id = _fd["id"]
            kb.append([{"text": f"{c} ({len(countries[c])} Ranges)", "icon_custom_emoji_id": emoji_id, "callback_data": f"nx_cnt_{srv}_{c}", "style": "primary"}])
        kb.append([{"text": "Add Country", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"nx_add_cnt_{srv}", "style": "success"}])
        kb.append([{"text": "Delete Service", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"nx_del_srv_{srv}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_nexa_srv", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text(f"📂 <b>Service: {srv}</b>\nManage countries for this service:"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("nx_add_cnt_"):
        srv = data.replace("nx_add_cnt_", "")
        user_states[chat_id] = "wait_nx_cnt_name"
        temp_data[chat_id] = {"msg_id": msg_id, "srv": srv}
        edit_message(chat_id, msg_id, render_body_text(f"🌍 Enter Country Name for <b>{srv}</b> (e.g. BD, INDIA):"), reply_markup=get_cancel_kb())

    elif data.startswith("nx_cnt_"):
        parts = data.split("_")
        srv, cnt = parts[2], parts[3]
        ranges = bot_settings["nexa_services"][srv].get(cnt, [])
        
        kb = []
        row = []
        for r in ranges:
            row.append({"text": f"Delete {r}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"nx_dr_{srv}_{cnt}_{r}", "style": "danger"})
            if len(row) == 2:
                kb.append(row)
                row = []
        if row: kb.append(row)
        
        kb.append([{"text": "Add Range", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"nx_addr_{srv}_{cnt}", "style": "success"}])
        kb.append([{"text": "Delete Entire Country", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"nx_del_cnt_{srv}_{cnt}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"nx_srv_{srv}", "style": "primary"}])
        
        txt = f"📍 <b>Service: {srv} | Country: {cnt}</b>\n\n<b>Total Ranges:</b> {len(ranges)}\n<i>Click on a range below to delete it, or add a new one.</i>"
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})

    elif data.startswith("nx_addr_"):
        parts = data.split("_")
        srv, cnt = parts[2], parts[3]
        user_states[chat_id] = "wait_nx_addr"
        temp_data[chat_id] = {"msg_id": msg_id, "srv": srv, "cnt": cnt}
        edit_message(chat_id, msg_id, render_body_text(f"📝 Send the new Range for <b>{cnt}</b> (e.g. 88017):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"nx_cnt_{srv}_{cnt}", "style": "danger"}]]})

    elif data.startswith("nx_dr_"):
        parts = data.split("_")
        srv, cnt, rng = parts[2], parts[3], parts[4]
        if rng in bot_settings["nexa_services"].get(srv, {}).get(cnt, []):
            bot_settings["nexa_services"][srv][cnt].remove(rng)
            save_db()
            answer_callback(call["id"], f"✅ Range {rng} deleted!", show_alert=True)
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"nx_cnt_{srv}_{cnt}", "id": call["id"]})

    elif data.startswith("nx_del_srv_"):
        srv = data.replace("nx_del_srv_", "")
        if srv in bot_settings["nexa_services"]: del bot_settings["nexa_services"][srv]
        save_db()
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "manage_nexa_srv", "id": call["id"]})

    elif data.startswith("nx_del_cnt_"):
        parts = data.split("_")
        srv, cnt = parts[3], parts[4]
        if cnt in bot_settings["nexa_services"].get(srv, {}): del bot_settings["nexa_services"][srv][cnt]
        save_db()
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"nx_srv_{srv}", "id": call["id"]})

    elif data == "manage_fj":
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['link']} <b>FORCE JOIN SYSTEM</b>\nManage channels/groups below:"), reply_markup=fj_settings_keyboard())

    elif data == "toggle_fj":
        bot_settings["fj_on"] = not bot_settings["fj_on"]
        save_db()
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['link']} <b>FORCE JOIN SYSTEM</b>\nManage channels/groups below:"), reply_markup=fj_settings_keyboard())

    elif data == "add_fj":
        user_states[chat_id] = "wait_for_add_fj"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 <b>Channel ya Group Add Karein</b>\n\n✅ Bot pehle se channel/group mein admin hona chahiye!\n\nBhejein koi bhi ek:\n• Username: <code>@channelname</code>\n• Public Link: <code>https://t.me/channelname</code>\n• Numeric ID: <code>-1001234567890</code>\n\n🔄 Bot auto-detect karega Channel/Group aur Private/Public!"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "manage_fj", "style": "danger"}]]})

    elif data.startswith("del_fj_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["fj_channels"]):
            removed = bot_settings["fj_channels"][idx]
            info = _get_fj_info(removed)
            del bot_settings["fj_channels"][idx]
            save_db()
            answer_callback(call["id"], f"✅ {info.get('title', 'Item')} deleted!", show_alert=True)
            edit_message(chat_id, msg_id, render_body_text(f"{PEM['link']} <b>FORCE JOIN SYSTEM</b>\nManage channels/groups below:"), reply_markup=fj_settings_keyboard())

    elif data == "manage_admins":
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['user']} <b>ADMIN MANAGEMENT</b>\nManage your bot admins below:"), reply_markup=admin_settings_keyboard())

    elif data == "add_adm":
        user_states[chat_id] = "wait_for_add_adm"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the User ID of the new Admin:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "manage_admins", "style": "danger"}]]})

    elif data.startswith("del_adm_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["admins"]):
            del bot_settings["admins"][idx]
            save_db()
            answer_callback(call["id"], "✅ Admin deleted!", show_alert=True)
            edit_message(chat_id, msg_id, render_body_text(f"{PEM['user']} <b>ADMIN MANAGEMENT</b>\nManage your bot admins below:"), reply_markup=admin_settings_keyboard())

    elif data == "manage_otp_groups":
        edit_message(chat_id, msg_id, render_body_text("🛡 <b>OTP GROUP MANAGEMENT</b>\nManage settings below:"), reply_markup=otp_groups_list_keyboard())

    elif data == "add_fw":
        user_states[chat_id] = "wait_for_add_fw_id"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the Group ID/Username to forward messages to:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "manage_otp_groups", "style": "danger"}]]})

    elif data.startswith("manage_fw_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["fw_groups"]):
            grp_id = bot_settings["fw_groups"][idx]["chat_id"]
            edit_message(chat_id, msg_id, render_body_text(f"🛡 <b>Manage Group:</b> {grp_id}"), reply_markup=specific_fw_group_keyboard(idx))

    elif data.startswith("add_fwbtn_"):
        idx = int(data.split("_")[2])
        user_states[chat_id] = "wait_for_add_fw_btn"
        temp_data[chat_id] = {"msg_id": msg_id, "fw_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📝 Send Custom Inline Button format:\n<code>Button Text - https://link.com</code>"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"manage_fw_{idx}", "style": "danger"}]]})

    elif data.startswith("del_fwbtn_"):
        parts = data.split("_")
        idx, b_idx = int(parts[2]), int(parts[3])
        if 0 <= idx < len(bot_settings["fw_groups"]):
            if 0 <= b_idx < len(bot_settings["fw_groups"][idx]["buttons"]):
                del bot_settings["fw_groups"][idx]["buttons"][b_idx]
                save_db()
                answer_callback(call["id"], "✅ Button deleted!", show_alert=True)
                edit_message(chat_id, msg_id, render_body_text(f"🛡 <b>Manage Group:</b> {bot_settings['fw_groups'][idx]['chat_id']}"), reply_markup=specific_fw_group_keyboard(idx))

    elif data.startswith("del_fw_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["fw_groups"]):
            del bot_settings["fw_groups"][idx]
            save_db()
            answer_callback(call["id"], "✅ Group deleted!", show_alert=True)
            edit_message(chat_id, msg_id, render_body_text("🛡 <b>OTP GROUP MANAGEMENT</b>\nManage settings below:"), reply_markup=otp_groups_list_keyboard())

    elif data == "edit_otp_link":
        user_states[chat_id] = "wait_for_otp_link"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the new OTP Group Link:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "manage_otp_groups", "style": "danger"}]]})

    elif data == "manage_panels":
        api_count = len([p for p in bot_settings["panels"] if p.get("type") == "API Panel"])
        cpt_count = len([p for p in bot_settings["panels"] if p.get("type", "API Panel") == "Auto Captcha Panel"])
        voltx_count = len([p for p in bot_settings["panels"] if p.get("type") == "VoltX Panel"])
        text = f"{PEM['gear']} <b>Panel Management</b>\n\nSelect which type of panel system you want to manage:"
        kb = {"inline_keyboard": [
            [{"text": f"Manage API Panels ({api_count})", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "manage_api_panels", "style": "primary"}],
            [{"text": f"Manage VoltX Panels ({voltx_count})", "icon_custom_emoji_id": "5420155432272438703", "callback_data": "manage_voltx_panels", "style": "success"}],
            [{"text": f"Manage Auto Captcha Panels ({cpt_count})", "icon_custom_emoji_id": "5353022963132174959", "callback_data": "manage_cpt_panels", "style": "success"}],
            [{"text": "Back to System", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "danger"}]
        ]}
        edit_message(chat_id, msg_id, render_body_text(text), reply_markup=kb)

    elif data in ["manage_api_panels", "manage_cpt_panels", "manage_voltx_panels"]:
        if data == "manage_api_panels": p_type = "API Panel"
        elif data == "manage_voltx_panels": p_type = "VoltX Panel"
        else: p_type = "Auto Captcha Panel"
        p_list = [p for p in bot_settings["panels"] if p.get("type", "API Panel") == p_type]
        if p_type == "API Panel": icon = f"{PEM['world']} API"
        elif p_type == "VoltX Panel": icon = "🌐 VoltX"
        else: icon = f"{PEM['lock']} Auto Captcha"
        
        text = f"{icon} <b>{p_type}s Management</b>\n\n👀 <b>Active Monitors:</b> {len(p_list)}\n\n🟢 <b>Available Providers:</b>\n"
        for p in p_list:
            status = "Monitoring" if p['status'] == 'ON' else "Stopped"
            login_state = p.get('login_status', '')
            if p['type'] == 'Auto Captcha Panel':
                conf = f" {login_state}" if login_state else f"{PEM['ok']} Configured"
            elif p['type'] == 'VoltX Panel':
                conf = f"{PEM['ok']} Configured" if p.get('base_url') else f"{PEM['no']} Not Configured"
            else:
                conf = f"{PEM['ok']} Configured" if p.get('api_url') else f"{PEM['no']} Not Configured"
            text += f"• {p['name']}: {PEM['ok'] if p['status']=='ON' else PEM['no']} {status} | {conf}\n"
        edit_message(chat_id, msg_id, render_body_text(text), reply_markup=typed_panels_list_keyboard(p_type))

    elif data in ["add_api_panel", "add_cpt_panel", "add_voltx_panel"]:
        user_states[chat_id] = "wait_for_panel_name"
        if data == "add_api_panel": p_type = "api"
        elif data == "add_voltx_panel": p_type = "voltx"
        else: p_type = "logc"
        temp_data[chat_id] = {"msg_id": msg_id, "add_type": p_type}
        back_cb = "manage_api_panels" if p_type == "api" else ("manage_voltx_panels" if p_type == "voltx" else "manage_cpt_panels")
        edit_message(chat_id, msg_id, render_body_text("📝 Please send the name of the New Provider:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": back_cb, "style": "danger"}]]})

    elif data.startswith("add_ptype_"):
        pass

    elif data in ["list_del_api", "list_del_cpt", "list_del_voltx"]:
        if data == "list_del_api": p_type = "API Panel"
        elif data == "list_del_voltx": p_type = "VoltX Panel"
        else: p_type = "Auto Captcha Panel"
        kb = []
        for idx, p in enumerate(bot_settings["panels"]):
            if p.get("type", "API Panel") == p_type:
                kb.append([{"text": f"Delete {p['name']}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"do_del_pnl_{idx}", "style": "danger"}])
        if p_type == "API Panel": back_to = "manage_api_panels"
        elif p_type == "VoltX Panel": back_to = "manage_voltx_panels"
        else: back_to = "manage_cpt_panels"
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": back_to, "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['trash']} <b>Select a Provider to Delete:</b>"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("do_del_pnl_"):
        idx = int(data.split("_")[3])
        if 0 <= idx < len(bot_settings["panels"]):
            p_type = bot_settings["panels"][idx].get("type", "API Panel")
            del bot_settings["panels"][idx]
            save_db()
            answer_callback(call["id"], "✅ Provider Deleted!", show_alert=True)
            if p_type == "Auto Captcha Panel": back_mgr = "manage_cpt_panels"
            elif p_type == "VoltX Panel": back_mgr = "manage_voltx_panels"
            else: back_mgr = "manage_api_panels"
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": back_mgr, "id": "internal"})

    elif data.startswith("tog_pnl_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["panels"]):
            p = bot_settings["panels"][idx]
            
            new_status = "ON" if p["status"] == "OFF" else "OFF"
            p["status"] = new_status
            if new_status == "ON":
                p["needs_warmup"] = True
            save_db()
            
            if p["type"] == "Auto Captcha Panel":
                text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>Login Status:</b> {p.get('login_status', 'Unknown')}\n<b>Login URL:</b> <code>{p.get('login_url', 'None')}</code>\n<b>User:</b> <code>{p.get('username', 'None')}</code>"
            elif p["type"] == "VoltX Panel":
                text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>Base URL:</b> <code>{p.get('base_url', 'None')}</code>\n<b>API Key:</b> <code>{p.get('api_key', 'None')}</code>"
            else:
                text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Token:</b> <code>{p.get('token', 'None')}</code>"
            edit_message(chat_id, msg_id, render_body_text(text), reply_markup=panel_config_keyboard(idx))

    elif data.startswith("conf_pnl_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["panels"]):
            p = bot_settings["panels"][idx]
            if p["type"] == "Auto Captcha Panel":
                text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>Login Status:</b> {p.get('login_status', 'Unknown')}\n<b>Login URL:</b> <code>{p.get('login_url', 'None')}</code>\n<b>User:</b> <code>{p.get('username', 'None')}</code>\n<b>Num Col:</b> {p.get('num_col_name')} (Idx: {p.get('num_col_idx')})\n<b>CLI Col:</b> Idx: {p.get('cli_col_idx', 'Not set')}\n<b>Msg Col:</b> {p.get('msg_col_name')} (Idx: {p.get('msg_col_idx')})"
            elif p["type"] == "VoltX Panel":
                api_key_masked = (p.get('api_key', '')[:4] + "****" + p.get('api_key', '')[-4:]) if len(p.get('api_key', '')) > 8 else p.get('api_key', 'None')
                text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>Base URL:</b> <code>{p.get('base_url', 'None')}</code>\n<b>API Key:</b> <code>{api_key_masked}</code>\n<b>GetNum URL:</b> <code>{p.get('getnum_url', 'Auto')}</code>\n<b>GetMsg URL:</b> <code>{p.get('getmsg_url', 'Auto')}</code>\n<b>Traffic URL:</b> <code>{p.get('traffic_url', 'Auto')}</code>"
            else:
                text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Token:</b> <code>{p.get('token', 'None')}</code>\n<b>Full API URL:</b> <code>{p.get('full_api_url', 'None')}</code>"
            edit_message(chat_id, msg_id, render_body_text(text), reply_markup=panel_config_keyboard(idx))

    elif data.startswith("set_p_api_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_p_api"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the API URL for this provider:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("set_p_tok_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_p_tok"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the Token for this provider:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("set_p_fapi_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_p_fapi"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the FULL API URL (Example: http://api.com/get?key=YOUR_TOKEN&start=0):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("set_p_rec_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_p_rec"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the number of records to fetch (e.g. 10).\nType <code>0</code> for Unlimited:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})


    # ==========================================
    # 🌟 VoltX Panel Edit Callbacks
    # ==========================================
    elif data.startswith("set_p_vbase_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_voltx_base_url"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("🌐 <b>VoltX Base URL</b>\n\nSend the Base API URL:\n<i>Example: https://api.2oo9.cloud/XXX/tnevs/@public/api</i>"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("set_p_vkey_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_voltx_api_key"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("🔑 <b>VoltX API Key</b>\n\nSend your API Key / Token:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("set_p_vgetnum_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_voltx_getnum_url"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📥 <b>VoltX GetNum URL</b>\n\nSend GetNum URL (or leave blank to use auto):\n<i>Default: {base_url}/getnum</i>"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("set_p_vgetmsg_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_voltx_getmsg_url"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📨 <b>VoltX GetMsg URL</b>\n\nSend GetMsg URL (or leave blank to use auto):\n<i>Default: {base_url}/success-otp</i>"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("set_p_vtraf_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_voltx_traffic_url"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📊 <b>VoltX Traffic URL</b>\n\nSend Traffic URL (or leave blank to use auto):\n<i>Default: {base_url}/console</i>"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("test_p_conn_"):
        idx = int(data.split("_")[3])
        p = bot_settings["panels"][idx]
        wait_msg = send_message(chat_id, render_body_text("⏳ Testing connection. Please wait..."))
        wait_msg_id = wait_msg.get("result", {}).get("message_id") if wait_msg else None
        answer_callback(call["id"])
        
        try:
            parsed = []
            raw_text = ""
            
            if p["type"] == "VoltX Panel":
                base_url = p.get("base_url", "").strip()
                api_key = p.get("api_key", "").strip()
                if not base_url or not api_key:
                    if wait_msg_id: delete_message(chat_id, wait_msg_id)
                    send_message(chat_id, render_body_text("❌ Please set Base URL and API Key first!"))
                    return
                getmsg_url = p.get("getmsg_url", "").strip() or f"{base_url.rstrip('/')}/success-otp"
                headers_vx = {"Content-Type": "application/json", "mauthapi": api_key}
                try:
                    res_vx = requests.get(getmsg_url, headers=headers_vx, timeout=15)
                    if wait_msg_id: delete_message(chat_id, wait_msg_id)
                    if res_vx.status_code == 200:
                        d = res_vx.json()
                        otps = d.get("data", {}).get("otps", [])
                        if isinstance(otps, list) and otps:
                            sample = otps[0]
                            txt = f"✅ <b>VoltX Connection OK!</b>\n\n🔢 OTPs in queue: <b>{len(otps)}</b>\n\n<b>Sample Entry:</b>\n📱 Number: <code>{sample.get('number','?')}</code>\n📝 Message: <code>{html.escape(str(sample.get('message',''))[:200])}</code>\n🔐 OTP: <code>{extract_otp_or_link(str(sample.get('message',''))) or 'No Otp'}</code>"
                            send_message(chat_id, render_body_text(txt))
                        else:
                            send_message(chat_id, render_body_text(f"✅ <b>VoltX Connected!</b> No OTPs in queue yet.\n\n<code>{html.escape(str(res_vx.text)[:300])}</code>"))
                    else:
                        send_message(chat_id, render_body_text(f"❌ <b>VoltX Connection Failed!</b>\nHTTP {res_vx.status_code}\n<code>{html.escape(str(res_vx.text)[:300])}</code>"))
                except Exception as e:
                    if wait_msg_id: delete_message(chat_id, wait_msg_id)
                    send_message(chat_id, render_body_text(f"❌ <b>VoltX Error:</b> {html.escape(str(e))}"))
                return

            elif p["type"] == "Auto Captcha Panel":
                sess = panel_sessions.get(idx)
                login_url = p.get("login_url", "").strip()
                if not login_url.startswith("http"): login_url = "http://" + login_url
                msg_link = p.get("msg_link", "").strip()
                if not msg_link.startswith("http") and msg_link != "": msg_link = "http://" + msg_link
                check_url = msg_link if msg_link else f"{login_url.split('/login')[0]}/client/SMSCDRStats"

                # Try up to 2 times: once with existing session, once after fresh login
                for attempt in range(2):
                    if not sess:
                        success = attempt_auto_login(p, idx)
                        save_db()
                        if not success:
                            if wait_msg_id: delete_message(chat_id, wait_msg_id)
                            send_message(chat_id, render_body_text(f"❌ <b>Auto Login Failed!</b>\nReason: {html.escape(str(p.get('login_status', 'Unknown')))}"))
                            return
                        sess = panel_sessions.get(idx)
                    try:
                        # 🌟 test connection supports sAjaxSource & HTML table parser
                        parsed, raw_text = fetch_cpt_panel_cdrs(p, sess, check_url)
                        break  # success — exit retry loop
                    except Exception as sess_err:
                        if "Session expired" in str(sess_err) and attempt == 0:
                            # Session expired — clear and re-login on next attempt
                            if idx in panel_sessions: del panel_sessions[idx]
                            sess = None
                            continue
                        raise  # re-raise on second attempt or other errors

            else:
                full_url = p.get("full_api_url", "").strip()
                url = p.get("api_url", "").strip()
                token = p.get("token", "").strip()
                if not full_url and not url:
                    if wait_msg_id: delete_message(chat_id, wait_msg_id)
                    send_message(chat_id, render_body_text("❌ Please Set API URL or Full API URL first!"))
                    return
                
                urls_to_try = []
                if full_url:
                    urls_to_try.append(full_url)
                else:
                    if "{token}" in url or "{key}" in url:
                        urls_to_try.append(url.replace("{token}", token).replace("{key}", token))
                    elif "token=" in url or "key=" in url:
                        urls_to_try.append(url)
                    else:
                        sep = '&' if '?' in url else '?'
                        urls_to_try.append(f"{url}{sep}token={token}")
                        urls_to_try.append(f"{url}{sep}key={token}&start=0")
                        urls_to_try.append(f"{url}{sep}key={token}")
                    
                parsed = []
                raw_text = ""
                headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'}
                # 🌟 Zenex Network requires the API key via a "mapikey" header, not a URL param
                zenex_target = full_url or url
                if "zenexnetwork.com" in zenex_target:
                    zenex_key = token
                    if not zenex_key:
                        try:
                            zenex_key = parse_qs(urlparse(zenex_target).query).get('key', [''])[0]
                        except Exception:
                            zenex_key = ""
                    if zenex_key:
                        headers['mapikey'] = zenex_key
                for try_url in urls_to_try:
                    try:
                        res = requests.get(try_url, headers=headers, timeout=10)
                        raw_text = res.text
                        parsed = parse_panel_response(raw_text, p)
                        if parsed:
                            if not full_url and try_url != url and token:
                                p["api_url"] = try_url.replace(token, "{token}")
                                save_db()
                            break
                    except: pass
                 
            if wait_msg_id: delete_message(chat_id, wait_msg_id)
                 
            if parsed:
                txt = f"✅ <b>Connection Successful!</b>\n\n🎯 <b>Parsed Data Sample (Max 3):</b>\n\n"
                
                for i, sample in enumerate(parsed[:3]):
                    num = sample['number']
                    msg = sample['message']
                    otp = sample['otp']
                    
                    detected_app = detect_service(msg)
                    app_name = detected_app if detected_app else p.get("name", "Unknown")
                    app_full_name, prem_app_html = resolve_service_info(app_name, msg, sample.get("service", ""))
                    
                    txt += f"<b>{i+1}.</b> {prem_app_html} <b>{app_full_name}</b>\n"
                    if sample.get("service"):
                        txt += f"🏷 CLI: <code>{html.escape(str(sample.get('service')))}</code>\n"
                    txt += f"📱 Number: <code>{num}</code>\n"
                    txt += f"📝 Full Msg: <code>{html.escape(msg)}</code>\n"
                    txt += f"🔐 OTP: <code>{otp if otp else 'No Otp'}</code>\n"
                    txt += "➖" * 12 + "\n"
                    
                send_message(chat_id, render_body_text(txt))
            else:
                if p["type"] == "Auto Captcha Panel":
                    try:
                        soup = BeautifulSoup(raw_text, 'html.parser')
                        tables = soup.find_all('table')
                        if tables:
                            full_table_data = "🔍 FULL TABLE DATA (A-Z)\n" + "="*50 + "\n\n"
                            for t_idx, table in enumerate(tables):
                                full_table_data += f"--- Table {t_idx+1} ---\n"
                                rows = table.find_all('tr')
                                for r_idx, row in enumerate(rows):
                                    cols = row.find_all(['th', 'td'])
                                    col_texts = [f"[{c_idx+1}] {c.get_text(separator=' ', strip=True)}" for c_idx, c in enumerate(cols)]
                                    full_table_data += f"Row {r_idx+1}: {' | '.join(col_texts)}\n"
                                full_table_data += "\n" + "="*50 + "\n"
                            
                            send_document(chat_id, f"Full_Panel_Data_{idx}.txt", full_table_data.encode('utf-8'))
                            fail_txt = f"⚠️ <b>Connected, but couldn't parse OTP data!</b>\n\n<i>I have sent the complete (A-Z) data of that link in a Text File. Open the file and check the correct Column Number (e.g.: [1], [3]) then update in panel.</i>"
                            send_message(chat_id, render_body_text(fail_txt))
                        else:
                            send_message(chat_id, render_body_text(f"⚠️ <b>Connected, but no HTML Table found!</b>\nMake sure the message link is correct."))
                    except Exception as e:
                        send_message(chat_id, render_body_text(f"❌ <b>Error parsing HTML:</b> {html.escape(str(e))}"))
                else:
                    safe_html = html.escape(str(raw_text)[:300])
                    send_message(chat_id, render_body_text(f"⚠️ <b>Connected, but couldn't find/parse OTP data.</b>\n\n<i>Make sure your API config is correct.</i>\n\nRaw HTML/Data (excerpt):\n<code>{safe_html}...</code>"))
        except Exception as e:
            if wait_msg_id: delete_message(chat_id, wait_msg_id)
            send_message(chat_id, render_body_text(f"❌ <b>Connection Failed!</b>\nError: {html.escape(str(e))}"))

    elif data == "abhi_control":
        if chat_id in user_states: del user_states[chat_id]
        edit_message(chat_id, msg_id, render_body_text("🕹 <b>SHUVO CONTROL PANEL</b>"), reply_markup=abhi_control_keyboard())

    elif data == "abhi_toggle_w":
        bot_settings["withdraw_on"] = not bot_settings["withdraw_on"]
        save_db()
        edit_message(chat_id, msg_id, render_body_text("🕹 <b>SHUVO CONTROL PANEL</b>"), reply_markup=abhi_control_keyboard())

    elif data == "abhi_bot_balance":
        _tot = 0.0; _with_bal = 0; _users = 0
        for _u in list(local_users_db.values()):
            if not isinstance(_u, dict): continue
            _users += 1
            try: _b = float(_u.get("balance", 0) or 0)
            except Exception: _b = 0.0
            _tot += _b
            if _b > 0: _with_bal += 1
        edit_message(chat_id, msg_id, render_body_text(
            f"💰 <b>BOT BALANCE</b>\n\n"
            f"👥 Total Users: <b>{_users}</b>\n"
            f"💵 Users With Balance: <b>{_with_bal}</b>\n"
            f"🧮 Total Balance: <b>{_tot:.2f} TK</b>"),
            reply_markup={"inline_keyboard": [
                [{"text": "Refresh", "icon_custom_emoji_id": "5420155432272438703", "callback_data": "abhi_bot_balance", "style": "primary"}],
                [{"text": "BACK", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "abhi_control", "style": "danger"}]]})

    elif data == "abhi_bal_clear_ask":
        if not is_admin(chat_id):
            answer_callback(call["id"], "❌ Not allowed", show_alert=True)
        else:
            _tot = 0.0; _with_bal = 0
            for _u in list(local_users_db.values()):
                if not isinstance(_u, dict): continue
                try: _b = float(_u.get("balance", 0) or 0)
                except Exception: _b = 0.0
                _tot += _b
                if _b != 0: _with_bal += 1
            edit_message(chat_id, msg_id, render_body_text(
                f"⚠️ <b>BOT BALANCE CLEAR</b>\n\n"
                f"💵 Users With Balance: <b>{_with_bal}</b>\n"
                f"🧮 Total Balance: <b>{_tot:.2f} TK</b>\n\n"
                f"সবার ব্যালেন্স <b>0.00</b> হয়ে যাবে। নিশ্চিত?\n"
                f"(ক্লিয়ারের আগে সবার ব্যালেন্সের একটা CSV ব্যাকআপ আপনাকে পাঠানো হবে)"),
                reply_markup={"inline_keyboard": [
                    [{"text": "Yes, Clear All", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "abhi_bal_clear_yes", "style": "danger"}],
                    [{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "abhi_control", "style": "danger"}]]})
            answer_callback(call["id"])

    elif data == "abhi_bal_clear_yes":
        if not is_admin(chat_id):
            answer_callback(call["id"], "❌ Not allowed", show_alert=True)
        else:
            _rows = ["user_id,balance_tk"]
            _targets = []
            for _uid, _u in list(local_users_db.items()):
                if not isinstance(_u, dict): continue
                try: _b = float(_u.get("balance", 0) or 0)
                except Exception: _b = 0.0
                if _b != 0:
                    _rows.append(f"{_uid},{_b:.2f}")
                    _targets.append(_uid)
            try:
                send_document(chat_id, f"balances_backup_{_bd_now().strftime('%Y%m%d_%H%M%S')}.csv", "\n".join(_rows) + "\n")
            except Exception as _e:
                print(f"⚠️ balance backup send failed: {_e}", flush=True)
            for _uid in _targets:
                local_users_db[_uid]["balance"] = 0.0
                _save_firebase_users_db(_uid)
            edit_message(chat_id, msg_id, render_body_text(f"✅ <b>{len(_targets)}</b> জন ইউজারের ব্যালেন্স 0.00 করা হয়েছে।"),
                         reply_markup={"inline_keyboard": [[{"text": "BACK", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "abhi_control", "style": "danger"}]]})
            answer_callback(call["id"], f"✅ {len(_targets)} users cleared", show_alert=True)

    elif data in ("abhi_fw_table", "abhi_fw_box"):
        bot_settings["fw_format"] = "box" if data == "abhi_fw_box" else "table"
        save_db()
        edit_message(chat_id, msg_id, render_body_text("🕹 <b>SHUVO CONTROL PANEL</b>"), reply_markup=abhi_control_keyboard())
        answer_callback(call["id"], "✅ Group OTP format: " + ("BOX" if data == "abhi_fw_box" else "TABLE"))

    elif data == "abhi_toggle_tiktok":
        bot_settings["tiktok_otp_money"] = not bot_settings.get("tiktok_otp_money", True)
        save_db()
        edit_message(chat_id, msg_id, render_body_text("🕹 <b>SHUVO CONTROL PANEL</b>"), reply_markup=abhi_control_keyboard())

    elif data == "manage_w_methods":
        edit_message(chat_id, msg_id, render_body_text("💳 <b>WITHDRAWAL METHODS</b>\n\nManage your withdrawal methods below:"), reply_markup=w_methods_keyboard())

    elif data == "add_wm":
        user_states[chat_id] = "wait_for_add_wm"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the name of the new Withdrawal Method:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "manage_w_methods", "style": "danger"}]]})

    elif data.startswith("del_wm_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["w_methods"]):
            del bot_settings["w_methods"][idx]
            save_db()
            answer_callback(call["id"], "✅ Method deleted!", show_alert=True)
            edit_message(chat_id, msg_id, render_body_text("💳 <b>WITHDRAWAL METHODS</b>\n\nManage your withdrawal methods below:"), reply_markup=w_methods_keyboard())

    elif data == "abhi_otp_limit":
        if chat_id in user_states: del user_states[chat_id]
        if chat_id in temp_data: del temp_data[chat_id]
        edit_message(chat_id, msg_id, render_body_text(_OTP_LIMIT_TXT), reply_markup=otp_limit_keyboard())
        answer_callback(call["id"])

    elif data.startswith("ol_c_"):
        country = data[len("ol_c_"):]
        cur = int((bot_settings.get("otp_limits") or {}).get(country, 0) or 0)
        temp_data[chat_id] = {"msg_id": msg_id, "country": country}
        user_states[chat_id] = "set_otp_limit"
        _kb = {"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "abhi_otp_limit", "style": "danger"}]]}
        edit_message(chat_id, msg_id, render_body_text(f"🔢 <b>OTP LIMIT</b>\n\n🌍 <b>{html.escape(country)}</b>\nবর্তমান: <b>{cur if cur > 0 else 'No limit'}</b>\n\n📝 একই নাম্বারে কয়টা OTP পর্যন্ত টাকা যোগ হবে সেই সংখ্যা পাঠান (0 = সীমা নেই):"), reply_markup=_kb)
        answer_callback(call["id"])

    elif data == "abhi_otp_r":
        if chat_id in user_states: del user_states[chat_id]
        if chat_id in temp_data: del temp_data[chat_id]
        edit_message(chat_id, msg_id, render_body_text("💰 <b>Your country prices</b>"), reply_markup=country_prices_keyboard())
        answer_callback(call["id"])

    elif data.startswith("cp_svc_"):
        # ফরম্যাট: cp_svc_{country}|{service}  (service হতে পারে "_default" = সব সার্ভিসের জন্য একসাথে)
        payload = data[len("cp_svc_"): ]
        country, _, service = payload.partition("|")
        bot_settings.setdefault("country_prices", {})
        entry = bot_settings["country_prices"].get(country, {})
        if isinstance(entry, (int, float)):
            entry = {"_default": entry}
        current_price = entry.get(service, 0.0) if isinstance(entry, dict) else 0.0
        temp_data[chat_id] = {"msg_id": msg_id, "country": country, "service": service}
        user_states[chat_id] = "set_country_price"
        label = "All services (default)" if service == "_default" else service
        edit_message(chat_id, msg_id, render_body_text(f"💰 <b>Your country prices</b>\n\n🌍 <b>{html.escape(country)}</b> — 📦 <b>{html.escape(label)}</b>\n💵 Current Price: <b>{current_price}</b>\n\n📝 Send the new OTP price:"), reply_markup=country_price_edit_keyboard(country))
        answer_callback(call["id"])

    elif data.startswith("cp_country_"):
        country = data[len("cp_country_"): ]
        edit_message(chat_id, msg_id, render_body_text(f"💰 <b>Your country prices</b>\n\n🌍 <b>{html.escape(country)}</b>\n\nএই দেশের কোন সার্ভিসের দাম বদলাতে চান সিলেক্ট করুন:"), reply_markup=country_services_price_keyboard(country))
        answer_callback(call["id"])

    elif data.startswith("abhi_"):
        key = data.replace("abhi_", "")
        key_map = {"min_w": "min_withdraw", "ref_r": "refer_reward", "cool": "cooldown", "num_req": "num_req", "num_share": "num_share", "sup_link": "support_link", "w_group": "w_group"}
        if key in key_map:
            temp_data[chat_id] = {"msg_id": msg_id, "key": key_map[key]}
            user_states[chat_id] = "set_abhi"
            cancel_kb = {"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "6113891550788324241", "callback_data": "cancel_abhi_edit", "style": "danger"}]]}
            edit_message(chat_id, msg_id, render_body_text(f"📝 Please send the new value for <code>{key_map[key]}</code>:"), reply_markup=cancel_kb)
            answer_callback(call["id"])

    elif data == "clear_pending_w_confirm":
        pending = [(wid, w) for wid, w in local_withdrawals_db.items() if str(w.get("status", "")).lower() == "pending"]
        if not pending:
            answer_callback(call["id"], "✅ কোনো Pending Withdrawal নেই!", show_alert=True)
        else:
            pending.sort(key=lambda x: x[1].get("timestamp", 0))
            _blocks = []
            for wid, w in pending[:25]:
                _rd = pending_withdrawals.get(wid, {})
                _uid = w.get("user_id") or _rd.get("user_id") or ""
                _uname = (local_users_db.get(str(_uid), {}) or {}).get("username", "")
                _uname_txt = ("@" + html.escape(_uname)) if _uname else "No username"
                _method = html.escape(str(w.get("method") or _rd.get("method") or "Number"))
                _num = html.escape(str(w.get("number") or _rd.get("number") or "N/A"))
                _blocks.append(f"User name → {_uname_txt}  | UID- {html.escape(str(_uid))}\n"
                               f"Amount - {float(w.get('amount', 0) or 0):g}\n"
                               f"{_method} Number - {_num}\n"
                               f"Status Pending")
            _more = f"\n\n... আরও {len(pending) - 25} টা" if len(pending) > 25 else ""
            kb = [[{"text": "Success", "icon_custom_emoji_id": "5420396762189831222", "callback_data": "clear_pending_w_execute", "style": "success"}],
                  [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "abhi_control", "style": "danger"}]]
            edit_message(chat_id, msg_id, render_body_text(f"⚠️ Pending withdrawal  Total - {len(pending)}\n\n" + "\n\n".join(_blocks) + _more), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data == "clear_pending_w_execute":
        updated = 0
        for wid, w in list(local_withdrawals_db.items()):
            if str(w.get("status", "")).lower() == "pending":
                w["status"] = "approved"
                _save_firebase_withdrawals_db(wid)
                updated += 1
                # ইউজারকে Success মেসেজ (ব্যালেন্সে কোনো পরিবর্তন নেই) + অ্যাডমিন মেসেজের APPROVE/REJECT বাটন বন্ধ
                _rd = pending_withdrawals.pop(wid, None) or {}
                _uid = w.get("user_id") or _rd.get("user_id")
                _method = w.get("method") or _rd.get("method") or ""
                _num = w.get("number") or _rd.get("number") or "N/A"
                try:
                    if _uid:
                        send_message(_uid, build_withdraw_paid_text(w.get("amount", 0), _method, _num))
                except Exception:
                    pass
                try:
                    _ud = _rd.get("user_disp") or f"<a href='tg://user?id={_uid}'>{_uid}</a>"
                    _new = render_body_text(f"🎙 <b>WITHDRAWAL APPROVED</b>\n\n👤 <b>USER:</b> {_ud}\n💳 <b>WITHDRAWAL:</b> {w.get('amount', 0)} INR\n🏦 <b>METHOD:</b> {html.escape(str(_method))}\n\n🧾 <b>REQ ID:</b> {wid}\n👨‍⚖️ <b>PROCESSED BY ADMIN</b>")
                    for sm in _rd.get("sent_messages", []):
                        try: edit_message(sm["chat_id"], sm["message_id"], _new)
                        except Exception: pass
                except Exception:
                    pass
        edit_message(chat_id, msg_id, render_body_text(f"✅ <b>{updated}</b> টা Pending Withdrawal 'Paid/Approved' হিসেবে মার্ক করা হয়েছে।"), reply_markup=abhi_control_keyboard())
        answer_callback(call["id"], f"✅ {updated} টা আপডেট হয়েছে!", show_alert=True)

    elif data.startswith("g_s_"):
        service = data.split("g_s_")[1]
        _svs = _svc_group(service)
        local_cnts = set([b["country"] for b in number_batches.values() if b["service"] in _svs and b["numbers"]])
        nexa_cnts = set(c for n in _svs for c in bot_settings.get("nexa_services", {}).get(n, {}).keys())
        voltx_cnts = set(c for n in _svs for c in bot_settings.get("voltx_services", {}).get(n, {}).keys())
        all_countries = local_cnts.union(nexa_cnts).union(voltx_cnts)
        
        c_msg = bot_settings["custom_messages"].get("select_country", {})
        raw_txt = c_msg.get("text", "📌 Select a country for {service}:").replace("{service}", service)
        txt = render_body_text(raw_txt)
        
        flags_db = bot_settings.get("premium_flags", {})
        kb = []
        _row = []
        def _batch_rate(_b):
            try: return round(float(_b.get("price", 0) or 0), 4)
            except Exception: return 0.0
        for c in sorted(all_countries):
            emoji_id = "5780471598922337683" # Default flag
            _fd = _flag_data_for_country(c)
            if _fd and _fd.get("id"):
                emoji_id = _fd["id"]
            _c_name = str(c).strip()
            _c_name = _c_name.upper() if len(_c_name) <= 2 else (_c_name[:1].upper() + _c_name[1:].lower())
            try:
                _iso_c = str(_country_iso_code(c)[0]).upper()
            except Exception:
                _iso_c = _c_name.upper()
            # একই দেশ আলাদা রেটে আপলোড থাকলে প্রতি রেটে আলাদা বাটন
            _rate_stock = {}
            for _b in number_batches.values():
                if _b["service"] in _svs and _b["country"] == c and _b["numbers"]:
                    _r = _batch_rate(_b)
                    _rate_stock[_r] = _rate_stock.get(_r, 0) + len(_b["numbers"])
            _variants = sorted(_rate_stock.items()) if _rate_stock else [(None, 0)]
            _multi = len(_variants) > 1 or (_variants[0][0] or 0) > 0
            for _r, _stock in _variants:
                c_price = _r if (_r and _r > 0) else get_display_price(c, service)
                _label = f"{_iso_c} {c_price:g}৳ →({_stock})" if _stock > 0 else f"{_iso_c} {c_price:g}৳"
                _cb_country = f"{c}~{_r:g}" if (_multi and _r is not None) else f"{c}"
                _row.append({"text": _label, "icon_custom_emoji_id": emoji_id, "callback_data": f"g_c_{service}_{_cb_country}", "style": "success"})
                if len(_row) == 2:      # দুটো করে পাশাপাশি
                    kb.append(_row)
                    _row = []
        if _row:
            kb.append(_row)

        for b in c_msg.get("buttons", []):
            b_copy = b.copy()
            if "style" not in b_copy: b_copy["style"] = "primary"
            kb.append([b_copy])
            
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_services", "style": "danger"}])
        edit_message(chat_id, msg_id, txt, reply_markup={"inline_keyboard": kb})

    elif data == "back_to_services":
        txt, kb = build_services_kb()
        edit_message(chat_id, msg_id, txt, reply_markup={"inline_keyboard": kb})

    elif data.startswith("g_c_") or data.startswith("c_n_"):
        # 1. Global cooldown check (for all number methods)
        now = time.time()
        if now - user_cooldowns.get(chat_id, 0) < bot_settings["cooldown"]:
            answer_callback(call["id"], f"⌛ Please wait {int(bot_settings['cooldown'] - (now - user_cooldowns.get(chat_id, 0)))}s.", show_alert=True)
            return
        
        # Cooldown update
        user_cooldowns[chat_id] = now
        
        # Expire previous number
        expire_previous_number(chat_id)

        # If coming from search number
        if data.startswith("c_n_s_"):
            parts_s = data.split("_")
            query = parts_s[3]
            service_from_cb = parts_s[4] if len(parts_s) > 4 else None
            
            allowed_countries = bot_settings.get("search_countries", [])
            if allowed_countries and not any(query.startswith(c) for c in allowed_countries):
                answer_callback(call["id"], "❌ This country code is not allowed for search!", show_alert=True)
                return
                
            edit_message(chat_id, msg_id, render_body_text("⌛ <i>Processing... Finding Number...</i>"))
            wait_msg_id = msg_id
            
            found_indices = []
            for b_id, b_data in number_batches.items():
                for idx, n_obj in enumerate(b_data["numbers"]):
                    if n_obj["num"].replace("+", "").startswith(query) and chat_id not in n_obj.get("used_by", []):
                        found_indices.append((b_id, idx))

            # Recycle: if no available numbers, reset all matching numbers
            if not found_indices:
                has_matching = False
                for b_id, b_data in number_batches.items():
                    for n_obj in b_data["numbers"]:
                        if n_obj["num"].replace("+", "").startswith(query):
                            has_matching = True
                            n_obj["shares"] = 0
                            n_obj["used_by"] = []
                if has_matching:
                    for b_id, b_data in number_batches.items():
                        for idx, n_obj in enumerate(b_data["numbers"]):
                            if n_obj["num"].replace("+", "").startswith(query):
                                found_indices.append((b_id, idx))

            fetched_nums = []
            if not found_indices:
                nexa_found = False
                nexa_keys = bot_settings.get("nexa_keys", [])
                search_range = query + ("X" * (11 - len(query))) if len(query) < 11 else query
                
                for _ in range(bot_settings.get("num_req", 1)):
                    for api_key in nexa_keys:
                        try:
                            headers = {"X-API-Key": api_key}
                            res = ext_session.post(f"{NEXA_BASE_URL}/api/v1/numbers/get", json={"range": search_range, "format": "normal"}, headers=headers, timeout=10)
                            data = res.json()
                            if data.get("success") and data.get("number"):
                                num_str = str(data["number"]).replace("+", "")
                                number_id = data.get("number_id")
                                fetched_nums.append(num_str)
                                nexa_assigned_numbers[num_str] = chat_id 
                                nexa_found = True
                                total_assigned_stats += 1
                                if number_id:
                                    threading.Thread(target=poll_otp_with_status, args=(number_id, num_str, chat_id, api_key), daemon=True).start()
                                break
                        except: continue
                        
                if not nexa_found:
                    answer_callback(call["id"], "❌ Number out of stock!", show_alert=True)
                    delete_message(chat_id, wait_msg_id)
                    return
                save_db()
            else:
                random.shuffle(found_indices)
                _taken_items = []
                for b_id, idx in found_indices:
                    if len(fetched_nums) >= bot_settings.get("num_req", 1): break
                    n_obj = number_batches[b_id]["numbers"][idx]
                    num_str = n_obj["num"]
                    fetched_nums.append(num_str)
                    n_obj["shares"] += 1
                    n_obj["used_by"].append(chat_id)
                    nexa_assigned_numbers[str(num_str).replace("+", "")] = chat_id  # OTP ওনার ব্যাকআপ (রিস্টার্টেও ঠিক থাকে)
                    total_assigned_stats += 1
                    _taken_items.append((b_id, n_obj))
                    if n_obj["shares"] >= bot_settings.get("num_share", 1):
                        if num_str not in used_numbers_list:
                            used_numbers_list.append(num_str)
                _remove_taken_numbers(_taken_items)
                save_db()
                
            kb = []

            flags_db = bot_settings.get("premium_flags", {})
            for num in fetched_nums:
                _, iso = get_flag_and_code(num)
                display_num = f"+{num}" if not str(num).startswith("+") else str(num)
                emoji_id = "5780471598922337683"
                for flag_code, flag_data in flags_db.items():
                    if iso == flag_data.get("iso"):
                        if "id" in flag_data: emoji_id = flag_data["id"]; break
                kb.append([{"text": f"{display_num}", "icon_custom_emoji_id": (get_service_emoji_id(service_from_cb) or emoji_id), "copy_text": {"text": display_num}, "style": "primary"}])
            kb.append(build_cc_toggle_row(False))
            kb.append([{"text": "Change Number", "icon_custom_emoji_id": "5267295703666824255", "callback_data": f"c_n_s_{query}", "style": "danger"},
                       {"text": "OTP Group", "icon_custom_emoji_id": "5253742260054409879", "url": bot_settings["otp_link"], "style": "success"}])
            
            c_btns = bot_settings["custom_messages"].get("search_number", {}).get("buttons", [])
            for c_b in c_btns: 
                b_copy = c_b.copy()
                if "style" not in b_copy: b_copy["style"] = "primary"
                kb.append([b_copy])
            kb.append([{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}])
            
            if user_cc_removed(chat_id): kb = apply_cc_toggle(kb, fetched_nums, True)
            edit_message(chat_id, wait_msg_id, render_body_text(WAITING_SMS_TEXT), reply_markup={"inline_keyboard": kb})
            user_active_sessions[chat_id] = {"t": time.time(), "msg_id": wait_msg_id, "nums": fetched_nums, "kb": kb}
            return

        # If coming from upload or service
        parts = data.split("_")
        service = parts[2]
        country = parts[3]
        country_cb = country            # Change Number বাটনে রেটসহ পুরো নাম যাবে
        _want_rate = None
        if "~" in country:
            country, _rs = country.split("~", 1)
            try: _want_rate = round(float(_rs), 4)
            except Exception: _want_rate = None

        def _rate_ok(_bd):
            if _want_rate is None: return True
            try: _br = round(float(_bd.get("price", 0) or 0), 4)
            except Exception: _br = 0.0
            return abs(_br - _want_rate) < 1e-9

        available_indices = []
        _svs = _svc_group(service)
        # Check Local Stock First
        for b_id, b_data in number_batches.items():
            if b_data["service"] in _svs and b_data["country"] == country and _rate_ok(b_data):
                for idx, n_obj in enumerate(b_data["numbers"]):
                    if chat_id not in n_obj.get("used_by", []):
                        available_indices.append((b_id, idx))

        # Recycle: if no available numbers, reset all matching numbers
        if not available_indices:
            has_matching = False
            for b_id, b_data in number_batches.items():
                if b_data["service"] in _svs and b_data["country"] == country and _rate_ok(b_data):
                    for n_obj in b_data["numbers"]:
                        has_matching = True
                        n_obj["shares"] = 0
                        n_obj["used_by"] = []
            if has_matching:
                for b_id, b_data in number_batches.items():
                    if b_data["service"] in _svs and b_data["country"] == country and _rate_ok(b_data):
                        for idx, n_obj in enumerate(b_data["numbers"]):
                            available_indices.append((b_id, idx))

        # IF NO LOCAL STOCK, Check Nexa Services
        if not available_indices:
            nexa_srv_data = _svc_ranges("nexa_services", service, country)
            if nexa_srv_data and len(nexa_srv_data) > 0:
                random_range = random.choice(nexa_srv_data)
                # Redirect to Nexa Search Flow (Reset cooldown to prevent block)
                user_cooldowns[chat_id] = 0
                handle_callback({"message": call["message"], "data": f"c_n_s_{random_range}_{service}", "id": call["id"]})
                return

            # 🌟 Check VoltX Services as fallback
            voltx_srv_data = _svc_ranges("voltx_services", service, country)
            if voltx_srv_data and len(voltx_srv_data) > 0:
                random_prefix = random.choice(voltx_srv_data)
                # Find an ON VoltX Panel
                vx_panel = next((p for p in bot_settings["panels"] if p.get("type") == "VoltX Panel" and p.get("status") == "ON" and p.get("base_url") and p.get("api_key")), None)
                if not vx_panel:
                    answer_callback(call["id"], "❌ No active VoltX Panel found! Please configure & turn ON a VoltX Panel from Admin Panel.", show_alert=True)
                    if data.startswith("c_n_"): delete_message(chat_id, msg_id)
                    return
                if vx_panel:
                    # 🌟 স্পিড: "Processing..." এডিট ব্যাকগ্রাউন্ডে যায়, VoltX রিকুয়েস্ট সাথে সাথেই শুরু হয় (আগে এডিটের জবাবের জন্য অপেক্ষা করত)।
                    # নিচে রিকুয়েস্ট শেষ হলে এই থ্রেডটা join করা হয়, যাতে "Processing" এডিট কখনো আসল নাম্বারের মেসেজের উপর চেপে না বসে।
                    _proc_t = threading.Thread(target=edit_message, args=(chat_id, msg_id, render_body_text("⌛ <i>Processing... Getting Number...</i>")), daemon=True)
                    _proc_t.start()
                    got_number = False
                    try:
                        base_url = vx_panel.get("base_url", "").rstrip("/")
                        api_key = vx_panel.get("api_key", "")
                        getnum_url = vx_panel.get("getnum_url", "").strip() or f"{base_url}/getnum"
                        headers_vx = {"Content-Type": "application/json", "mauthapi": api_key}
                        rid = str(random_prefix).replace("X", "").replace("*", "").strip()

                        # 🌟 VoltX থেকে নাম্বার আনার রিকুয়েস্ট এখন ১ বারের বদলে ২ বার পাঠানো হবে —
                        # প্রথমবার ব্যর্থ হলে (নেটওয়ার্ক এরর/নাম্বার না থাকা/এরর রেসপন্স) সাথে সাথে দ্বিতীয়বার আবার চেষ্টা করবে,
                        # তারপরও না পেলে তখনই "out of stock" দেখাবে।
                        res_vx = None
                        vx_last_error = None
                        for _vx_attempt in range(2):
                            try:
                                res_vx = ext_session.post(getnum_url, json={"rid": rid}, headers=headers_vx, timeout=20)
                                if res_vx.status_code == 200:
                                    _tmp_data = res_vx.json()
                                    if _tmp_data.get("meta", {}).get("code") == 200 and _tmp_data.get("data"):
                                        break  # সফল হয়েছে, আর রিট্রাই লাগবে না
                                vx_last_error = f"HTTP {res_vx.status_code}"
                            except Exception as _vx_e:
                                vx_last_error = str(_vx_e)[:60]
                                res_vx = None

                        _proc_t.join(timeout=10)  # "Processing" এডিট শেষ হওয়া নিশ্চিত, তারপর নাম্বার/এরর এডিট
                        if res_vx is not None and res_vx.status_code == 200:
                            vx_data = res_vx.json()
                            if vx_data.get("meta", {}).get("code") == 200 and vx_data.get("data"):
                                num_data = vx_data["data"]
                                raw_num = num_data.get("full_number") or num_data.get("no_plus_number") or ""
                                if raw_num:
                                    got_number = True
                                    num_str = str(raw_num).replace("+", "").strip()
                                    voltx_assigned_numbers[num_str] = chat_id
                                    total_assigned_stats += 1
                                    save_db()

                                    display_num = f"+{num_str}" if not num_str.startswith("+") else num_str
                                    _, iso = get_flag_and_code(num_str)
                                    flags_db = bot_settings.get("premium_flags", {})
                                    emoji_id_flag = "5780471598922337683"
                                    for flag_code, flag_data in flags_db.items():
                                        if iso == flag_data.get("iso"):
                                            if "id" in flag_data: emoji_id_flag = flag_data["id"]; break
                                    kb = [[{"text": f"{display_num}", "icon_custom_emoji_id": (get_service_emoji_id(service) or emoji_id_flag), "copy_text": {"text": display_num}, "style": "primary"}]]
                                    kb.append(build_cc_toggle_row(False))
                                    kb.append([{"text": "Change Number", "icon_custom_emoji_id": "5267295703666824255", "callback_data": f"c_n_{service}_{country_cb}", "style": "danger"},
                                               {"text": "OTP Group", "icon_custom_emoji_id": "5253742260054409879", "url": bot_settings["otp_link"], "style": "success"}])
                                    c_btns = bot_settings["custom_messages"].get("get_number", {}).get("buttons", [])
                                    for c_b in c_btns:
                                        b_copy = c_b.copy()
                                        if "style" not in b_copy: b_copy["style"] = "primary"
                                        kb.append([b_copy])
                                    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"g_s_{service}", "style": "danger"}])
                                    if user_cc_removed(chat_id): kb = apply_cc_toggle(kb, [num_str], True)
                                    _wt = build_waiting_sms_text(country, service, _want_rate)
                                    edit_message(chat_id, msg_id, render_body_text(_wt), reply_markup={"inline_keyboard": kb})
                                    user_active_sessions[chat_id] = {"t": time.time(), "msg_id": msg_id, "nums": [num_str], "kb": kb, "wait_text": _wt}
                                    return
                            else:
                                # API responded but no number available
                                err_msg = vx_data.get("meta", {}).get("message", "No number available")
                                answer_callback(call["id"], f"❌ {err_msg}", show_alert=True)
                        elif res_vx is not None:
                            answer_callback(call["id"], f"❌ VoltX API Error (HTTP {res_vx.status_code})", show_alert=True)
                        else:
                            answer_callback(call["id"], f"❌ VoltX connection failed: {vx_last_error}", show_alert=True)
                    except Exception as e:
                        _proc_t.join(timeout=10)
                        answer_callback(call["id"], f"❌ VoltX connection failed: {str(e)[:60]}", show_alert=True)
                    if not got_number:
                        if data.startswith("c_n_"): delete_message(chat_id, msg_id)
                        else: edit_message(chat_id, msg_id, render_body_text("❌ <b>Number out of stock!</b>\nTry again later."), reply_markup={"inline_keyboard": [[{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]]})
            if data.startswith("c_n_"): delete_message(chat_id, msg_id)
            return

        random.shuffle(available_indices)
        
        fetched_nums = []
        _taken_items = []
        for b_id, idx in available_indices:
            if len(fetched_nums) >= bot_settings["num_req"]: break
            n_obj = number_batches[b_id]["numbers"][idx]
            
            fetched_nums.append(n_obj["num"])
            n_obj["shares"] += 1
            n_obj["used_by"].append(chat_id)
            nexa_assigned_numbers[str(n_obj["num"]).replace("+", "")] = chat_id  # OTP ওনার ব্যাকআপ (রিস্টার্টেও ঠিক থাকে)
            total_assigned_stats += 1
            _taken_items.append((b_id, n_obj))
            
            if n_obj["shares"] >= bot_settings.get("num_share", 1):
                if n_obj["num"] not in used_numbers_list:
                    used_numbers_list.append(n_obj["num"])
        _remove_taken_numbers(_taken_items)
        save_db()

        if not fetched_nums:
            answer_callback(call["id"], "❌ You have already taken all numbers or stock is empty!", show_alert=True)
            if data.startswith("c_n_"): delete_message(chat_id, msg_id)
            return

        kb = []

        flags_db = bot_settings.get("premium_flags", {})
        for num in fetched_nums:
            _, iso = get_flag_and_code(num)
            display_num = f"+{num}" if not num.startswith("+") else num

            emoji_id = "5780471598922337683" # Default Flag
            for flag_code, flag_data in flags_db.items():
                if iso == flag_data.get("iso"):
                    if "id" in flag_data: emoji_id = flag_data["id"]
                    break
            kb.append([{"text": f"{display_num}", "icon_custom_emoji_id": (get_service_emoji_id(service) or emoji_id), "copy_text": {"text": display_num}, "style": "primary"}])

        kb.append(build_cc_toggle_row(False))
            
        kb.append([{"text": "Change Number", "icon_custom_emoji_id": "5267295703666824255", "callback_data": f"c_n_{service}_{country_cb}", "style": "danger"},
                   {"text": "OTP Group", "icon_custom_emoji_id": "5253742260054409879", "url": bot_settings["otp_link"], "style": "success"}])
                   
        c_btns = bot_settings["custom_messages"].get("get_number", {}).get("buttons", [])
        for c_b in c_btns: 
            b_copy = c_b.copy()
            if "style" not in b_copy: b_copy["style"] = "primary"
            kb.append([b_copy])
            
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"g_s_{service}", "style": "danger"}])
        
        if user_cc_removed(chat_id): kb = apply_cc_toggle(kb, fetched_nums, True)
        _wt = build_waiting_sms_text(country, service, _want_rate)
        text_numbers = render_body_text(_wt)
        # Always edit message (no new message even on Change Number)
        try:
            edit_message(chat_id, msg_id, text_numbers, reply_markup={"inline_keyboard": kb})
            user_active_sessions[chat_id] = {"t": time.time(), "msg_id": msg_id, "nums": fetched_nums, "kb": kb, "wait_text": _wt}
        except:
            # If message edit not possible (e.g. very old message), then send new message
            msg_res = send_message(chat_id, text_numbers, reply_markup={"inline_keyboard": kb})
            if msg_res and "result" in msg_res:
                user_active_sessions[chat_id] = {"t": time.time(), "msg_id": msg_res["result"]["message_id"], "nums": fetched_nums, "kb": kb, "wait_text": _wt}

    elif data.startswith("wdx_"):
        req_id = data[4:]
        c = pending_confirms.get(req_id)
        if c and c["user_id"] != chat_id:
            return
        pending_confirms.pop(req_id, None)
        edit_message(chat_id, msg_id, render_body_text(f"{_E('6206110936789423908','❌')} Cancel You Withdraw {_E('6206508629286196237','🔔')}"))

    elif data.startswith("wdc_"):
        req_id = data[4:]
        c = pending_confirms.get(req_id)
        if not c or c["user_id"] != chat_id:
            answer_callback(call["id"], "❌ Request expired!", show_alert=True)
            return
        c = pending_confirms.pop(req_id, None)   # atomic: দুইবার চাপলেও একবারই কার্যকর
        if not c:
            return
        amount, method, number, full_name = c["amount"], c["method"], c["number"], c["full_name"]
        _cur_bal = float(_get_local_user(chat_id).get("balance", 0) or 0)
        if not (amount > 0) or amount > _cur_bal:
            edit_message(chat_id, msg_id, render_body_text("❌ You don't have enough balance!"))
            return
        update_balance(chat_id, -amount)
        user_disp = _wd_user_disp(chat_id)
        pending_withdrawals[req_id] = {"user_id": chat_id, "amount": amount, "method": method, "number": number, "full_name": full_name, "user_disp": user_disp}
        _save_local_withdrawal(req_id, {"user_id": str(chat_id), "amount": amount, "method": method, "number": str(number), "status": "pending"})

        admin_msg = f"🎙 <b>NEW WITHDRAWAL REQUEST</b>\n\n👤 <b>USER:</b> {user_disp}\n💳 <b>WITHDRAWAL:</b> {amount} INR\n🍏 <b>NUMBER:</b> <code>{html.escape(str(number))}</code>\n🏦 <b>METHOD:</b> {html.escape(str(method))}\n\n🧾 <b>REQ ID:</b> {req_id}\n👨‍⚖️ <b>PROCESSED BY ADMIN</b>"
        wd_kb = {"inline_keyboard": [[{"text": "APPROVE", "icon_custom_emoji_id": "5352694861990501856", "callback_data": f"wapp_{req_id}", "style": "success"}, {"text": "REJECT", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"wrej_{req_id}", "style": "danger"}]]}
        rendered_admin_msg = render_body_text(admin_msg)
        sent_messages = []
        for adm_id in bot_settings.get("admins", []):
            if adm_id != chat_id:
                try:
                    res = send_message(adm_id, rendered_admin_msg, reply_markup=wd_kb)
                    if res.get("ok") and res.get("result"):
                        sent_messages.append({"chat_id": adm_id, "message_id": res["result"]["message_id"]})
                except: pass
        pending_withdrawals[req_id]["sent_messages"] = sent_messages
        okb = {"inline_keyboard": [[{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]]}
        edit_message(chat_id, msg_id, build_withdraw_submitted_text(req_id, amount, method, number), reply_markup=okb)

    elif data.startswith("wapp_") or data.startswith("wrej_"):
        # Admin check (need to check User ID)
        user_id_clicked = call["from"]["id"]
        if not is_admin(user_id_clicked):
            answer_callback(call["id"], "🚫 Only Bot Admins can process withdrawals!", show_alert=True)
            return
            
        action = "APPROVE" if data.startswith("wapp_") else "REJECT"
        req_id = data.replace("wapp_", "").replace("wrej_", "")
        
        req_data = pending_withdrawals.pop(req_id, None)  # atomic: দুইজন অ্যাডমিন একসাথে চাপলেও একবারই প্রসেস হবে
        if req_data is not None:
            u_id, amt = req_data["user_id"], req_data["amount"]
            num = req_data["number"]
            full_name = req_data.get("full_name", u_id)
            
            if action == "APPROVE" and len(num) >= 7:
                masked_num = mask_number(num, user_id=u_id)
            else:
                masked_num = num
            
            status_text = "APPROVED" if action == "APPROVE" else "REJECTED"
            emoji_icon_id = "5352694861990501856" if action == "APPROVE" else "5420130255174145507"
            _user_disp_txt = req_data.get('user_disp') or f"<a href='tg://user?id={u_id}'>{full_name}</a>"
            new_text = f"🎙 <b>WITHDRAWAL {status_text}</b>\n\n👤 <b>USER:</b> {_user_disp_txt}\n💳 <b>WITHDRAWAL:</b> {amt} INR\n🍏 <b>NUMBER:</b> <code>{masked_num}</code>\n🏦 <b>METHOD:</b> {req_data['method']}\n\n🧾 <b>REQ ID:</b> {req_id}\n👨‍⚖️ <b>PROCESSED BY ADMIN</b>"
            rendered_new_text = render_body_text(new_text)
            
            # Edit ALL sent messages (w_group + admin DMs) — remove APPROVE/REJECT buttons
            for sm in req_data.get("sent_messages", []):
                try: edit_message(sm["chat_id"], sm["message_id"], rendered_new_text)
                except: pass
            # Also edit the current message where admin clicked
            try: edit_message(chat_id, msg_id, rendered_new_text)
            except: pass
            
            if action == "REJECT":
                update_balance(u_id, amt) 
                send_message(u_id, render_body_text(f"{_E('6206110936789423908','❌')} Your {float(amt):g}৳ withdrawal request rejected!\n\n{_E('5193100774988617665','🕹')}Balance refunded."))
            else:
                send_message(u_id, build_withdraw_paid_text(amt, req_data["method"], num))
            
            _update_local_withdrawal(req_id, {"status": "approved" if action == "APPROVE" else "rejected"})
                
        else:
            answer_callback(call["id"], "❌ Request already processed!", show_alert=True)

# ==========================================
# Polling Loop
# ==========================================
def poll_otp_with_status(number_id, num_str, owner_id, api_key):
    headers = {"X-API-Key": api_key}
    for _ in range(150): # 150 * 4 seconds = 10 Minutes Polling
        try:
            res = requests.get(f"{NEXA_BASE_URL}/api/v1/numbers/{number_id}/sms", headers=headers, timeout=10)
            data = res.json()
            # 🌟 OTP না থাকলেও, মেসেজ থাকলে সেটাও পাঠানো হবে (otp ফাঁকা থাকলে "No Otp" দেখাবে)
            if data.get("success") and (data.get("otp") or data.get("message")):
                otp = str(data["otp"]) if data.get("otp") else ""
                msg_text = data.get("message", f"Your code is {otp}" if otp else "")
                
                # 🌟 Fix to find OTP with dash or large OTP from full message; কোড না পেলে লিংক থাকলে সেটা ব্যবহার হবে
                extracted_otp = extract_otp_or_link(msg_text)
                if extracted_otp and len(extracted_otp) > len(otp):
                    otp = extracted_otp
                    
                # 🌟 Fix to detect service/app from full message
                app_name = data.get("service", "Nexa Service")
                detected_app = detect_service(msg_text)
                if detected_app:
                    app_name = detected_app
                
                unique_id = f"POLL_{number_id}_{otp or msg_text[:40]}"
                if unique_id not in processed_otps:
                    _track_processed_otp(unique_id)

                    char, iso = get_flag_and_code(num_str)
                    app_full_name, prem_app_html = get_service_info_html(app_name, msg_text)
                    
                    global recent_traffic
                    current_time = time.time()
                    recent_traffic = [t for t in recent_traffic if current_time - t.get("time", 0) <= 3600]
                    recent_traffic.append({"service": app_full_name, "iso": iso, "flag": char, "number": num_str, "time": current_time})
                    save_db()  # non-blocking, debounced
                    
                    display_num = f"+{num_str}" if not str(num_str).startswith("+") else str(num_str)
                    masked = mask_number(display_num, user_id=owner_id).replace("♾", '<tg-emoji emoji-id="5208575460551710333">🟢</tg-emoji>')
                    lang = detect_language(msg_text)
                    
                    display_msg = build_forward_text(display_num, iso, prem_app_html, masked, lang, msg_text)
                    
                    def _fw_job(_fws=list(bot_settings.get("fw_groups", [])), display_msg=display_msg, otp=otp, msg_text=msg_text, _dn=display_num, _iso=iso, _an=app_full_name, _ow=owner_id):
                        for fw in _fws:
                            kb = build_forward_table_kb(_dn, _iso, msg_text, otp, _an, _ow)
                            kb.append([{"text": "Main channel", "_raw": True, "icon_custom_emoji_id": "5210956306952758910", "url": "https://t.me/terxo_update", "style": "primary"},
                                   {"text": "Number  Bot", "_raw": True, "icon_custom_emoji_id": "5352899869369446268", "style": "primary", "url": f"https://t.me/{BOT_USERNAME.lstrip('@')}"}])
                            for btn in fw.get("buttons", []):
                                b_obj = {"text": btn["text"], "url": btn["url"]}
                                kb.append([b_obj])
                            res = _send_fw(fw["chat_id"], display_msg, kb)
                            if not res.get("ok"):
                                print(f"❌ Group send failed [{fw['chat_id']}]: {res.get('description', 'Unknown error')}")
                    _fwd_executor.submit(_fw_job)  # গ্রুপে পাঠানো ব্যাকগ্রাউন্ডে — ইউজারের ইনবক্সে OTP আটকে থাকে না
                    
                    _prog = _next_prog(owner_id, display_num) if owner_id else 1
                    _rw = _reward_limited(display_num, iso, app_full_name, _prog)
                    inbox_msg = build_inbox_otp_text(display_num, lang, app_full_name, prem_app_html, owner_id, _rw, iso=iso, prog=_prog)
                    _otp_btn_text = otp if otp else "No Otp"
                    _otp_copy_text = otp if otp else msg_text
                    inbox_kb = build_inbox_otp_kb(otp, _otp_copy_text, _rw)
                    
                    reward = _rw
                    if reward > 0:
                        _lb_add_earn(owner_id, reward); update_balance(owner_id, reward)
                    
                    send_message(owner_id, inbox_msg, reply_markup={"inline_keyboard": inbox_kb})
                    
                    _increment_local_user(owner_id, "total_otps", 1)
                    try:
                        clean_poll_num = str(num_str).replace("+", "").replace(" ", "").replace("-", "").strip()
                        _track_otp_received(clean_poll_num)
                    except: pass
                break
        except: pass
        time.sleep(4)

def global_sms_listener():
    global processed_otps, recent_traffic, nexa_assigned_numbers, nexa_warmup_done
    first_run = True
    warmed_keys = set()
    while True:
        try:
            nexa_keys = bot_settings.get("nexa_keys", [])
            for api_key in nexa_keys:
                try:
                    headers = {"X-API-Key": api_key}
                    try:
                        res = requests.get(f"{NEXA_BASE_URL}/api/v1/sms/latest", headers=headers, timeout=10)
                        data = res.json()
                    except:
                        res = requests.get(f"{NEXA_BASE_URL}/api/v1/console/logs?limit=20", headers=headers, timeout=10)
                        data = res.json()
                    if data.get("success") and "data" in data:
                        _key_warm = api_key in warmed_keys
                        warmed_keys.add(api_key)
                        for item in data["data"]:
                            num = str(item.get("number", "")).replace("+", "")
                            msg_text = str(item.get("sms", ""))
                            
                            # 🌟 Fix to detect service/app from full message
                            app_name = item.get("app_name", "Unknown")
                            detected_app = detect_service(msg_text)
                            if detected_app:
                                app_name = detected_app
                                
                            otp = extract_otp_or_link(msg_text) or ""
                            unique_id = f"NEXA_{num}_{item.get('id', otp or msg_text[:40])}"
                            
                            if unique_id not in processed_otps and num:
                                _track_processed_otp(unique_id)
                                
                                # Warmup: first run me skip karo
                                if first_run or not _key_warm:
                                    continue
                                
                                char, iso = get_flag_and_code(num)
                                app_full_name, prem_app_html = get_service_info_html(app_name, msg_text)
                                current_time = time.time()
                                
                                recent_traffic = [t for t in recent_traffic if current_time - t.get("time", 0) <= 3600]
                                recent_traffic.append({"service": app_full_name, "iso": iso, "flag": char, "number": num, "time": current_time})
                                save_db()  # non-blocking, debounced
                                
                                display_num = f"+{num}" if not str(num).startswith("+") else str(num)
                                lang = detect_language(msg_text)
                                
                                owner_id = None
                                clean_api_num = str(num).replace("+", "").replace(" ", "").replace("-", "").strip()
                                
                                # 1. Find owner from Active Sessions
                                for uid, session_data in (user_active_sessions.items() if clean_api_num else []):
                                    for act_num in session_data.get("nums", []):
                                        act_clean = str(act_num).replace("+", "").replace(" ", "").replace("-", "").strip()
                                        if act_clean == clean_api_num or (len(act_clean) >= 8 and act_clean.endswith(clean_api_num[-8:])) or (len(clean_api_num) >= 8 and clean_api_num.endswith(act_clean[-8:])):
                                            owner_id = uid
                                            break
                                    if owner_id: break
                                    
                                # 2. Find owner in Nexa/API (Persistent Backup)
                                if not owner_id:
                                    for nexa_n, n_owner in (nexa_assigned_numbers.items() if clean_api_num else []):
                                        clean_nexa = str(nexa_n).replace("+", "").replace(" ", "").replace("-", "").strip()
                                        if clean_nexa == clean_api_num or (len(clean_nexa) >= 8 and clean_nexa.endswith(clean_api_num[-8:])) or (len(clean_api_num) >= 8 and clean_api_num.endswith(clean_nexa[-8:])):
                                            owner_id = n_owner
                                            break
                                
                                if not owner_id and clean_api_num:
                                    owner_id = _find_released_owner(clean_api_num)
                                
                                masked = mask_number(display_num, user_id=owner_id).replace("♾", '<tg-emoji emoji-id="5208575460551710333">🟢</tg-emoji>')
                                
                                display_msg = build_forward_text(display_num, iso, prem_app_html, masked, lang, msg_text)
                                
                                def _fw_job(_fws=list(bot_settings["fw_groups"]), display_msg=display_msg, otp=otp, msg_text=msg_text, _dn=display_num, _iso=iso, _an=app_full_name, _ow=owner_id):
                                    for fw in _fws:
                                        kb = build_forward_table_kb(_dn, _iso, msg_text, otp, _an, _ow)
                                        kb.append([{"text": "Main channel", "_raw": True, "icon_custom_emoji_id": "5210956306952758910", "url": "https://t.me/terxo_update", "style": "primary"},
                                   {"text": "Number  Bot", "_raw": True, "icon_custom_emoji_id": "5352899869369446268", "style": "primary", "url": f"https://t.me/{BOT_USERNAME.lstrip('@')}"}])
                                        for btn in fw.get("buttons", []):
                                            b_obj = {"text": btn["text"], "url": btn["url"]}
                                            kb.append([b_obj])
                                        res = _send_fw(fw["chat_id"], display_msg, kb)
                                        if not res.get("ok"):
                                            print(f"❌ Group send failed [{fw['chat_id']}]: {res.get('description', 'Unknown error')}")
                                _fwd_executor.submit(_fw_job)  # গ্রুপে পাঠানো ব্যাকগ্রাউন্ডে — ইউজারের ইনবক্সে OTP আটকে থাকে না
                                        
                                if owner_id:
                                    _prog = _next_prog(owner_id, display_num) if owner_id else 1
                                    _rw = _reward_limited(display_num, iso, app_full_name, _prog)
                                    inbox_msg = build_inbox_otp_text(display_num, lang, app_full_name, prem_app_html, owner_id, _rw, iso=iso, prog=_prog)
                                    _otp_btn_text = otp if otp else "No Otp"
                                    _otp_copy_text = otp if otp else msg_text
                                    inbox_kb = build_inbox_otp_kb(otp, _otp_copy_text, _rw)
                                    
                                    reward = _rw
                                    if reward > 0:
                                        _lb_add_earn(owner_id, reward); update_balance(owner_id, reward)
                                    
                                    send_message(owner_id, inbox_msg, reply_markup={"inline_keyboard": inbox_kb})
                                    
                                    _increment_local_user(owner_id, "total_otps", 1)
                except: continue
        except: pass
        if first_run:
            first_run = False
            nexa_warmup_done = True
            print("🧹 Nexa warmup done — old OTPs skipped, now processing new ones only.")
        time.sleep(5)

def flush_old_updates():
    """Skip all pending Telegram updates so old messages are not reprocessed on restart."""
    try:
        res = api_call("getUpdates?offset=-1&timeout=0")
        if res and "result" in res and res["result"]:
            last_id = res["result"][-1]["update_id"]
            api_call(f"getUpdates?offset={last_id + 1}&timeout=0")
            print(f"🧹 Flushed old Telegram updates (last_id={last_id})")
        else:
            print("🧹 No pending Telegram updates to flush.")
    except Exception as e:
        print(f"⚠️ Could not flush old updates: {e}")

def _run_safe(fn, arg):
    """হ্যান্ডলারে এরর হলে চুপচাপ গিলে না ফেলে লগে দেখায় (কাজের লজিক বদলায় না)।"""
    try:
        fn(arg)
    except Exception:
        import traceback
        print(f"❌ {getattr(fn, '__name__', 'handler')} error:\n{traceback.format_exc()}", flush=True)

def main():
    global BOT_USERNAME
    res = api_call("getMe")
    if res.get("ok"): BOT_USERNAME = res["result"]["username"]
    print(f"🤖 Bot is starting... @{BOT_USERNAME}")
    print("🧩 BUILD: fwonly-v4 (ফরওয়ার্ড এররের কারণ লগে দেখায়)", flush=True)
    
    # 🧹 Flush old updates BEFORE starting background threads
    flush_old_updates()
    
    threading.Thread(target=panel_monitor_manager, daemon=True).start()
    threading.Thread(target=global_sms_listener, daemon=True).start()
    threading.Thread(target=live_traffic_worker, daemon=True).start()
    threading.Thread(target=number_expiry_worker, daemon=True).start()
    print("📡 Background APIs & Global SMS Listener Started!")
    
    # 🌟 PRO-LEVEL FAST SYSTEM: 500 Workers Pool
    executor = ThreadPoolExecutor(max_workers=500)
    
    offset = None
    while True:
        try:
            updates = api_call(f"getUpdates?timeout=50&offset={offset}", timeout=60)
            if updates and "result" in updates:
                for update in updates["result"]:
                    offset = update["update_id"] + 1
                    if "message" in update:
                        executor.submit(_run_safe, handle_message, update["message"])
                    elif "callback_query" in update:
                        executor.submit(_run_safe, handle_callback, update["callback_query"])
            elif not updates:
                # getUpdates নিজে থেকে ব্যর্থ হলে (নেটওয়ার্ক/টাইমআউট) সাথে সাথে আবার
                # try না করে একটু থেমে retry করো, নাহলে Telegram কে বারবার আঘাত করবে
                time.sleep(1)
        except Exception as e:
            time.sleep(2)

# ==========================================
# Keep-Alive Web Server (Flask + UptimeRobot ping)
# ==========================================
keep_alive_app = Flask(__name__)

@keep_alive_app.route("/")
def keep_alive_home():
    return "Bot is running!"

# ==========================================
# Live Traffic Mini App (টেলিগ্রামের ভেতরে খোলা ওয়েব পেজ)
# ==========================================
today_traffic = {}   # (দিন, সার্ভিস, দেশ) -> {"start","last","n"}  — শুধু মেমরিতে, রিস্টার্টে শূন্য হয়

def _note_today_traffic(service, iso):
    """প্রতিটা OTP এলে আজকের (বাংলাদেশ সময় সকাল ৬টা থেকে) ট্রাফিক হিসাবে যোগ করে।"""
    try:
        dk = _bd_day_key()
        for k in [k for k in list(today_traffic.keys()) if k[0] != dk]:
            today_traffic.pop(k, None)
        now = time.time()
        e = today_traffic.setdefault((dk, str(service), str(iso)), {"start": now, "last": now, "n": 0})
        e["last"] = now
        e["n"] += 1
    except Exception:
        pass

def _webapp_url():
    """Mini App-এর পাবলিক লিংক। WEBAPP_URL ভেরিয়েবল থাকলে সেটা, নাহলে Railway-র ডোমেইন।"""
    u = (os.environ.get("WEBAPP_URL") or "").strip().rstrip("/")
    if not u:
        d = (os.environ.get("RAILWAY_PUBLIC_DOMAIN") or "").strip()
        if d:
            u = "https://" + d
    if u and not u.startswith("http"):
        u = "https://" + u
    return (u + "/traffic") if u else ""

def _webapp_lb_url():
    u = _webapp_url()
    return (u[:-len("/traffic")] + "/leaderboard") if u else ""

def _iso_to_flag_emoji(iso):
    iso = str(iso or "").upper()
    if len(iso) == 2 and iso.isalpha():
        return chr(0x1F1E6 + ord(iso[0]) - 65) + chr(0x1F1E6 + ord(iso[1]) - 65)
    return "🌐"

def _iso_country_name(iso):
    for _c, fd in bot_settings.get("premium_flags", {}).items():
        if str(fd.get("iso", "")).upper() == str(iso).upper() and fd.get("name"):
            return str(fd["name"])
    return str(iso)

def build_traffic_api():
    now = time.time()
    snap = [t for t in list(recent_traffic) if now - t.get("time", 0) <= 3600]
    panel_names = {str(_p.get("name", "")).strip().lower() for _p in bot_settings.get("panels", []) if _p.get("name")}
    panel_names.update({"panel", "nexa", "voltx"})

    def svc_name(s):
        s = str(s or "Unknown")
        if s.strip().lower() in panel_names:
            return "Unknown"
        return s

    groups = {}
    last_otp = 0
    for t in snap:
        key = (svc_name(t.get("service")), str(t.get("iso", "XX")))
        g = groups.setdefault(key, {"times": []})
        g["times"].append(t.get("time", 0))
        last_otp = max(last_otp, t.get("time", 0))

    live = []
    for (srv, iso), g in groups.items():
        times = g["times"]
        n30 = sum(1 for x in times if now - x <= 1800)
        if n30 == 0:
            continue
        n10 = sum(1 for x in times if now - x <= 600)
        spark = [0] * 30
        for x in times:
            age = int((now - x) // 60)
            if 0 <= age < 30:
                spark[29 - age] += 1
        last = max(times)
        if srv == "Unknown" or not get_service_emoji_id(srv):
            continue   # শুধু যে সার্ভিসের লগো (premium app) যোগ করা আছে সেটাই দেখাবে; CLI/অচেনা নাম নয়
        live.append({"service": srv, "iso": iso, "country": _iso_country_name(iso), "flag": _iso_to_flag_emoji(iso),
                     "count": n30, "speed": "Fast" if n10 >= 15 else ("Good" if n10 >= 5 else "Slow"),
                     "spark": spark, "last_ago": int(now - last), "receiving": (now - last) <= 300,
                     "emoji": (get_service_emoji_id(srv) or "") if srv != "Unknown" else ""})
    live.sort(key=lambda x: (x["receiving"], x["count"]), reverse=True)

    dk = _bd_day_key()
    today = []
    for (d, srv, iso), e in list(today_traffic.items()):
        if d != dk:
            continue
        if svc_name(srv) == "Unknown" or not get_service_emoji_id(svc_name(srv)):
            continue   # লগো যোগ করা নেই এমন সার্ভিস (CLI নাম) দেখাবে না
        today.append({"service": svc_name(srv), "iso": iso, "country": _iso_country_name(iso), "flag": _iso_to_flag_emoji(iso),
                      "start": e["start"], "n": e["n"], "running": (now - e["last"]) <= 600,
                      "emoji": (get_service_emoji_id(svc_name(srv)) or "") if svc_name(srv) != "Unknown" else ""})
    today.sort(key=lambda x: x["start"], reverse=True)

    return {"now": now, "last_otp": last_otp, "bot": BOT_USERNAME.lstrip("@"),
            "countries": len({(x["iso"]) for x in live if x["receiving"]}),
            "live": live[:20], "today": today[:40]}

_LOGO_B64 = "/9j/4AAQSkZJRgABAQEASABIAAD/4gHYSUNDX1BST0ZJTEUAAQEAAAHIAAAAAAQwAABtbnRyUkdCIFhZWiAH4AABAAEAAAAAAABhY3NwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAA9tYAAQAAAADTLQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAlkZXNjAAAA8AAAACRyWFlaAAABFAAAABRnWFlaAAABKAAAABRiWFlaAAABPAAAABR3dHB0AAABUAAAABRyVFJDAAABZAAAAChnVFJDAAABZAAAAChiVFJDAAABZAAAAChjcHJ0AAABjAAAADxtbHVjAAAAAAAAAAEAAAAMZW5VUwAAAAgAAAAcAHMAUgBHAEJYWVogAAAAAAAAb6IAADj1AAADkFhZWiAAAAAAAABimQAAt4UAABjaWFlaIAAAAAAAACSgAAAPhAAAts9YWVogAAAAAAAA9tYAAQAAAADTLXBhcmEAAAAAAAQAAAACZmYAAPKnAAANWQAAE9AAAApbAAAAAAAAAABtbHVjAAAAAAAAAAEAAAAMZW5VUwAAACAAAAAcAEcAbwBvAGcAbABlACAASQBuAGMALgAgADIAMAAxADb/2wBDAAQDAwMDAgQDAwMEBAQFBgoGBgUFBgwICQcKDgwPDg4MDQ0PERYTDxAVEQ0NExoTFRcYGRkZDxIbHRsYHRYYGRj/2wBDAQQEBAYFBgsGBgsYEA0QGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBj/wAARCACgAKADASIAAhEBAxEB/8QAHQAAAQQDAQEAAAAAAAAAAAAABwAFBggDBAkCAf/EAEsQAAEDAwIEAwMIBgUJCQAAAAECAwQFBhEABxIhMUEIE1EUImEVMkJicYGRoQlScoKSwRYjM6KxFyRDU6OywtHSGCU0NmOTw9Ph/8QAGwEAAQUBAQAAAAAAAAAAAAAABQACAwQGAQf/xAA9EQABAwIDBQQIBAUEAwAAAAABAgMEABEFITESQVFhgSJxkbEGExQyQqHB0SNS4fAVM2JykgckgvFDosL/2gAMAwEAAhEDEQA/AOf+lpaWlSpaWlpaVKlpayMsOPupaaQpa1EJSlIyST0AHrozWx4f6h8kJuLcarx7QoowT7WR7Q4OuAg/NJ+PP6urkWA9KNmx13UPxDFYuHoCpK7X0GpJ4ADMnuFBhLaldBqZW7tPuBdCEuUe1qg8yro+435TZ/fXgH7tFRG4e01gAx9ubJRWJyOQrFZ55PqkEZ/AI1G61vVuTcS1B64XoTJ5BmnjyEgemR7356NM4TGR/NXtHgn70DXi+Jyc4scNp4uHP/BNz4qB5U4wPC1e62g7WKtQaSjv58krI/hTj89OzPhlpCPdmbrW+2vulCUn/ecGhc5KqE50uTJciSs9VPOKWfxJOjDsts01uM7Il1WrCl01hxLHmhIKnHCkq4RnkAAMk4PUADnyNRsNhEElvIbySaDz5OJxmi9InBKR+Vsf/RVWg54aKGfdi7r0Fa+wUhI/wdOmud4WbzSyXaLWaDVkjoGZCmyf4k4/PT5u7tKiwn2pFNqBnwHVlriWkBbawM4OORBHMH4HQoalVCA75kKXIjLHRTDimz+II1JKwuG2M28jvBqHC5uJTGUyYs4LSdNpsfQpNYLi2l3AtdC3axa1QaZT1kNt+c1/GjIH36himVozkHRnoe9u5NvLSGq+5PZTyLNRT5wI9OI+8Px1Jjfuz243+b7h2iLfqTnL5YpXJOfVXCM/xJV9ugb2ERl/yl7J4H70bRjOJxc5ccOJ/M2bn/BVj4FR5VW7S0aL08P9apdJNx2VPZuugqT5iZEHCnUJ9VITniA7lOcdwNBpbSm1FKgQRoHLgvRTZwdd1H8OxSLiDfrIywoDXiDwIOYPIivGlpaWqdEKWlpaWlSpaWlpaVKlqSWZZNfvm5GqLb8JT76/eWs+620jPNa1fRSP/wAGTr7Y1lVm+7tj0CjM8brpytxWeBlA+ctZ7AfmcAczowXrfNF2wtpzbLa57Eke5WK8jHmuuYwpCFDoRzGRyT0HPJ0XgQEqR7RIyQPEngKA4pirjbghQgFPqF8/dQPzK5cBqo6byNt2p7fbCsKgUFmNdV8pHC9PdGWIKu4SOxHoPe9SnpoQXHdtx3lWFVO4qo/OfJ90LOEND0Qgckj7NMLaVOOFSiTnudO0GEXFYx30VbW5JIbQNlO4D95mq0XDGYRL7pLjx1WrXuG5KeCRl3nOscWIpw9NSGFRXFozwYHqdEbaPZ2v7kXKKZR2W22mkh2XNkZSzEbz89Z/wSOZP3kXe252WsqzlgUGA3OmNgIXWKkylx5Sx85TKDlLSeY6Aq+OjRbjYcn8ftL4Dd3nd58qYp52SqzWnH7VQen7e1+W15rNIleWACXHEeWgA8xlS8DUsgV2vbdWXVojVQhx1Ptpfj8DiJBS+lSU/RJAJStXI9QPhroRcmym3d+mMu9aH8rPsHKH3JDrS8fqqUhSSpP1SSB218ieGvYqKjha22oqh0JdDjhP3qUdQn0sjNtlKGiFH98vpUbno85KOzIWFIyyt1zzI+Vc7Ylw1zcazIrFSlxFyWHXFPBSkxy4sqKUn3yAo8AHJPTPx0xVaw6tT2vNlU+Qy2ejike4fsUOR/HXSmb4YthZ7akP7cUxAIx/UOPMkfZwLGNOVh7E7abbPTpFp0NbLkxPAtUuS5L4Ed0IDpISk9wOvfOuo9MY5YS280VEC19L95ufKkj0bcZX/tlhCL6W07tPKuSk+iutAkpOPXUdkxlIJwOmup27Hhgsi9GHZVAixrcrSwoodjo4Yr6+oDjY5Jzz95GPiDrn9uBt1W7MuebQa9TnIc6KrhcaVzBHUKSeikkcwRyI1KlEXFGyuIbKGqTqOY4j9m1Tbb0NQS+Mjod1Qmzr/uuwat7dblSWwkqBdirypl79pH8xgj10WnqTYXiAp70uhIjWxfiEFx2CsgMTyBzUD3/aA4h9IEe9oHTYhaWoY1pRpUum1BqdBkOxpLKw4080opWhQPIgjodAy6uOS06NpHA/Tga5LwpEpXtcVXq3xoob+Sh8SeRzG4isddoNUtyuyaPWYT0ObGXwOsujBSf5g9QRyI6abNWVgT6R4iLM+Qq0qLA3AprBMOaQEIqDY5lKv5j6JPEOXENV3qtKnUWsSaXUorkWXGcLTzLgwpCgcEHQifBDNnWjdB05cjzq/hGKqlbUeSnYfR7yd3JSTvSdx3aHMVpaWlpaGUapazxIr0yW3GjtLddcUEIQgZKlE4AA7knWDRu2Ft+nQDVt0ria/wC67daK2QR/ayCPdA9SARj6yk6u4fEMp4N7t/IDWh2K4gnD4q5BFyMgOKjkkDvNhUgr0tnYnadu0aQ4gXpXGg9UpjZ96G0cgISex6gfHiV+roApSVqyTp3uSvVG67rnV+quFcqW6XFc+SB2SPgkYA+zWmyzkjRl9ftCwlAsgZAcvud9D8KgmEyVvHadX2lq4ngOSdEjh1rYhReNQ5aItn2bVq5LLVKpkmattHmrSygq4E5xxKPRIyQMnA1FaTECnk5Ge51dDYyfHTtxfW2S4cSJw0b25yW2kh+QtbbiSHD3ShQQEAchgnqdavD2BDY9pKNrMeeZ6UPxCQVqLSVWJBos7ZUOjWpslb1FoDrbiqnFbqlQmpHCXnHEBXPP0UAhIB5DBProMbkeNmh2hPft/beis3A/GJaXVJTqkQwodQ2lPvOj62Ug9sjmW28LwnW/+jxpEinyyibVokaiNvJVzSha3AsjvzbbUP3jqlMNKXK0kto4mmVe4nHXB5f89ZScpa3VAm5J8Sf35CjMJlKEbR/dquLH3739uOA1Ln7m0+2A8gL9jpFIaUtsHoCtwk5x8TpvmbkblAlbu/17rX38pxpkfgBy0CuK52aeJ7kCcmMro8ppQQf3sY0xyrhlBRStasjtp7sdLCQVorrbxdJCVUcJO9W7lOcKoO+F3rUnp7Qtt0fgU6yw/GXv9a482TeFLrzCD/ZVSmtgq+HE3wnP36rw5V33s8yT2A761nqNXJsczlw5KmE/6QIPAn78Y1TLSngfVN36XqyFhHvqtXQraHx02rf1XjWxuFRkWvUpSg0xPaeLkJxwnkFFXvNEnGCSRnqRqbeJuxIV3bSuXCW0CvUNxttCwn3pLLjgR5OB1PEtKkjseId9crGWC3MSy8ClKzwE+meQOugEC8are/6N+mzps5aao3LiUV+SVHjUpma2lKifXgCOfUnPrqXCVLYltOJyIUB88+hFRYg2lyOtJ0sf0qotyUJ6HKdadZW2tCilSFpKSk+hB6ag8uPwrII1d7xZJpFTvJMGLSmG6jSaXGXKntnC5SXFKSlK09ygJQQrrhRB6DVOKpG4Xlcsa1WKx0S46ZiEbO1u4fvWg+HSClRaJvamSnVCdRqvHqdNlORpcZwOsvNnCkKByCNGy/4UDd/aRG6NFjIauGlITHrsRofPSBydA+A5j6uR9DQScaxnU82cvT+hW4rKpqgqkVEexVBpfNBbUcBRH1Sc/YVDvrNRbAlh33FfI7j08qkxiOtQTOij8ZrMf1J+JB/uGnBVjQtIIJB181O927INibnT6O0k+wrPtEJZ58TK8lIz3xgp/d1BNZ+Swph1TStRR6HKblsIkNG6VAEdxr20krcCQM/AasBupixNkLS2yjHgkyW/lSphJ5qUTkA/vk/+2NC7amhJuPd+gUlxPG05MQt1OOqEe+r8knU43acmXt4kanTYZS4tElqmR0qWlCcpIRgqUQEguKVzJAGeejmFtFMVbg1UQnpqaz+Jq9oxSPGPutguHv8AdR5qPeKGEZhbq+FCSSfTRBtXa267lqLMGm0qTJlvc24jDSnHlj14AMhP1lYHx1bXbfwWUW0qD/S/eS74kCIw2HnY0B4Nttp/9SUofk2PsVqzO0X9GnaIt3b6zmaFaaxiJOdaLT9VVnHnBKvfLXXC3DxL6gAYJtIlxorZWlJcUOiQe/UnkPGiC23nVbN9keJ/TrXN+6NsqttvVhR7kYEWrMpbXIih1DoSlxBWn3kcgcA5Tzxy5nOibbddFK3SvuoNjhYcoyGEgdOfGf8AhOofvzd/9Jd/7qqaXSthVUcZaOeRbawyn8m8/frIKtQZO0VTfpy3GrmdZ8qQwolXtmEFttbfZOEk8SfXKuecD0NhoOw2wpPasCoDiRfTXdasViqV7SggnM7IPDtDM9AayblPLc/R5bbLBz5dSa4v4ZWNafhV2/tmpJre4d4IjuUugpSQmSMtBwgqK1juEpHIdyR10QodiS728FNBspshuoSKe3NppdISFSmnXMMkn5pVlaMnoVDOqdOVG4aAidQVv1CC2XC1KhKUtr30nBQ43y95JGMEcsa86DgiPbbo1Hnr9uVa2dFXiERcdhzYJNieV8/EVfWH4o9sKnXDb8uDMapzivJ9pktoUzw9PebycJ/Hl21XHxRbc0qxNymJdvNoapVYj+2MNIOUtqzhaUn9XOCPgoDtoCpmOpXxhZzrdqlx1istMNVOpy5iY6PLZTIeU4Gk/qpyTgfAafIxaM80pKU25Xv1z3/vKhmF+iYwySl6KshNrKBzvwNG3wwbZ0i+79mVG5EIdpFGYEp9pZwhxROEpUeyeSlH4Jxqx7niX2mg1cW1HiyDTEHyfaGIyBHA6cm85KPu6dtUFpVzVuix5TFKqkyG3KR5b6GHlIDyefuqAPvDmeR1o+2ulfGVnOeunRsWitNJQUk9bdeZpuKeif8AFJSnpTh2bDZAytxPfVi/FRtzb1tVuj3haTTDVJrzanUojf2QcGDxN+iVJUlWOxzqaWU87F/RryJBylLt7MrR+z7SyDj7wdVhiTLwvNdMt1uRUqqltxMeBA8xTgDizhLbSCcAk45DtzPIauJupbDm2vgWolgx1Jkzo1Thqklk8QckqcW84E4+cAUkfYnOolue0PpWyDu7znr9OdFIMZyDDTGkObShcX5br9Naj259Y+V9z70nP5UlyixENknuF4H56rlVWiuQsJGcnRvvmXR3Gmvk6eZlUlx0ib5SstMtJUXEJz3c973uwCQOudTzbPwhXrdnkVi5EsW7TXQHEGYnzpDiTzBSyDy/fI+w69AxFMeNDCX1hCbm1+HIamsvgSn3EghJKrC+7QAXPhVSotrVWoNKeYir8kci6r3U59Mnv8Outy6dt7os6mQJly0edTE1FBdhplsFv2hsHClpB5gAkdQM5yNdPNrbF2moF1Kp1lUo3NPpZ8udcctSXmoTgH9k0rHlh31Q0PdHzlA4BqV467oFX8QCqQhwKbo8BiJgc8LXl5f3++gfdrHNORH3yy2ggAElSteVhuuba7t1a5AdQgLWoZm1h9/tQxv1pV8+GC37xVlyp0B35Lmr7qbOAlR/2Z/fOq/6sfsilNz7f31Yznve207z2weziQUgj7y3+Gq5uJKXCFDB7jQv0kYSFtvIzCh5VS9G1+qXJgbm13H9q+0PA7QHdRn8MURpe8btSdAKKfTn5GT2+an/AAUdQGrSqoa/LrbqVj259x0uDmlfGoqKT+PQ6I3h2IZjX5MHz2aA5wn7yf5ag1r3UxTGvky4IXtlLfQEnKeIoHrj6Q/MdjqxDDfsjSHFbN7m+4G9s+XOoUFw4pLdQna2Q2m2+1lKy/yp9tfcSowpFJYrEh6r0enzG5XyHOkOKhu8JBKS3nABAwSB0OumdpeIywbt2dq12UuYzTJdIprkuTSJbiUOscKDw8HQOIKgAlSeXQEA8tcs69a7LLPytbUkTacv3ghKuJbY/wCID8R39dMbNcntwxES8S0DxJSoBXCfq56fdpTGxcNSxYjMEZgjyN+NFY6tsFbByOoOo+1SOrVdcmorcdcKnFEqWo91E5P5k6cKLWFtLA4jg6hDbq3XMqOTnnotbMbU17dG61U+muMwoMVIdn1SVkMQ2/VX6yjg8KBzOOwBIPYfi7nry9ewqjJhI9XsGitt1uQ3CoyrfraHZFJWsutrb5uRHFfOUkfSSrA4k+oyOecyu47b283HUXrypMesvcAQmuUp8x5yU4wnzFAHjwOQDyCR0B0+bg7ebf7W+HWt1e2aeKhUENtx0VysK4nON1aUcbLA91AGSQSCRy56G22uy1LufZek3PJrLkKv1JLs92X56kOJSpxSGkpWkhSQEtg45jKjy1bxebAxAAhohRvcnLQZmwuQTccOYveqeHxpEYlQX2ctM/tlWF7whbd1lwqtrdmbTs9GKvT23cfDjQ4jP8OsKvAXcD3Onbp2u+nsXI0hB/JKtD28K7vPtRdBpM+5BU4Z/wDCy5DLclp9I7cSk5Ch3BOe/Q51qRvENuOykA0+3HsfSVEWkn+FY1iFxI5OQUOgP1rRpedA1Bomp8BNzNHM7c+1GU9yhmSrl96E63Ing2sSkrC7n3cdmY6sUmnISVfAKccVj+HQpe8Q+5TrZSmnW4z9ZERaiP4nCNEHZ6g71741V2XNur5EtpklLkiOlEP2hX+raKE8Rx9JQPLp16NRGYSrtbR6AV0uukZEUXrbo21O0URUi1qSIcotltVYqbvtM5aD1S0MANhXcNoTnuSNCXdLc+VcsltlIVHp8UqMeOTzKjyLi8dVEAD0A5DuS5717YR9lbusi4KNUUVBue+5FqrUoqWzILXC6njCiSriQVpJJzyHTRE3h2FsSoUd6oWfUGrdq4a89ulzJPmRZicZw06rm2v0CiQenLrrc4FPgxU7TbZLhuArUXy66EZ2y5VlsSjPuuBb6xsDdp+nzqn7tzSY1Q9oZWOJORhQyCDyIIPUEHGNTOmb336LTfttN51hijukIcp7cxYQW+6UlRKkJPTAOPhoeJtmu1i5hQKNSZ1Rqi1ltMGGyp54qzjHAkE9e/TUcmNyadUX4UkBD7DimnEhQVwqScEZBIPMdjoXNxhwPEPgKsdDnRRiAhTd0Zc668bCbj7X3dtpCpe3yGaU3TWUpfoqyA9FH0ln/WJJyS4Op64PLXMfeu7v6Y7wXFcAc40zqi++j9grIQP4AnUMpVzVmmPEUyTIbecSWgWVqSvChgpBSQeY5Ed/TU2o9l0qn0ly6dxJ6GEJ/sqaDzcPYLxzJ+on7yBy0MiMhwumOT2tSrRIvc3VzNufeamkyBHSgvbtANVHdYfsd1OPhzqEqmbywSW1CLUGnYalnkFEp4xj15oGhbfFPFJ3HrtMCeFMeoPtAfAOKx+WNEKx7rVV9/7XXEj+yQUVFttpsAA8JynnjkOR6DkNRveppLO/V0pT0M9SvxAP89QYr6swkhtW0EqtfTUbuVUYO2nGlladkraBI/tUR49qpf4dyJD9600H35NvvBI9SDj/AItCmnVURWFRJcZuVFWOba+qfik9joh+HSpog73RIrpw3UI70NXxJTxAfijQ7uGmro121OkupKVRJTrBB+qsj/lqsJC2ojLrRzG0D8jYjQg1ajNgYrKbV8SW1D/2SfCwqf7QbabhbnXpKoe2UZMpTLHtUkSngy023xBI41HlxEkAY5nn6HR4Z/R/bzVd/wBpm1OzKSpXNQMx50/ghnGfv1peGvxHbdbA7Py22bTq1euaqyi9UX0Osx2W0oyllkLUSogDiVnh6rPXGug+119SNwtnaBfEyjikOViKJiYIe87ym1KPB7+E5ykJV0HXVR6RJQgAiyDmBu6cKNpabKtrf+9apTTv0c128vlHc+iMevs9Oed/3lp052B4ebqN83TtbZG8kZEG2fZnKpL+RPdcmPhZ8oAPe+W2205JPIq4ccjpq328aW7Fmb83TZtsPUSJTaVNVEjuKp/nPHhSAoqUpeCeLi7emit4CkvO7I3NelXlLen3Bcb77j7xyt7gbQConuStbh+/UrcqVETtpcsrcBrUbkZl7srTcc691jwaXLdFHXSro31qUyGspK48eiNNAlJyOZcJ5HXxnwUzaVb7cK397bjjOxWfKjJkQGHGEAZISpAwojn+tnTV4hLQ8U1275SJG1VcqcC1BDjtthi4EwGlOhJLh4AsKzk4zjto5bCUS+7O2Sp1B3Nr6qzcaXnnHXTKXLKELWS235quayB36c8A4Go3ZslQDiniVcM9PKnIjspGwEACqN2HtlXt0fFJWNjtzazNpyqPFkuS10ooV5q2lN+WtJcSrCVJcChyBwR01YBr9Hrtc2P/ADteh+xyN/8ATqM7N1ylXD+lZ3PuGmSW5MFNKdabfaPElZQqKySD3GUHnqw28G09A3pp9Jh1O5bkoopjrjyF0R5LanONISQvKTkDGRprkh8u9pRHGnJbbCbAUHHf0em2TnIXzeiRkdVxj/8ADqA+H6wUbitV61oW9F1W/clsTXoMmltRoimyy28ptt1pJQDwcglQ+ir4KGpnePhUo9o7bXFclH3R3Ecl0umSZzDUiUkoWtppSwlWEg4JTg4IOqG7cbp3Lt3u7Dv6jSymotyC86FqJRICz/WNuc8lKxkHPPoeozqwVJNgiQSo8Ra3DO5y8qaEDegWqw3i92x3Q25ptFdrF0y7utVckuNVZ+Mhl2JKKCktOBHu8Kk80q74UO3Mt7G+Hm4t27NiX7vbVqxHgTEodp9AiPGN5zGBwuvq+ekLHzUJKfdwSeeNWWoFzWVvTspTKvUaIiXQ67Fbkrp1TY4hkLzwqSoYVwrRyUORwCOR1G/ERvpE2W2Uk3HCjGTVZTggUxvyyWkvqSSFuHoEpSkqx9IgJHciBudMQC2lRBOp/WuKjMKIJSDbSh3vBBaodGY8PPhwoFJpFx15tQqL8PDJhwgMuKee5qBUFAFRJVhWBzUNAWT+jn3UERKot72e67jm2v2lAB9Aryzn8Bre8B15zrh8TN21S5KguZUJtFccVJkKytSvaW1KOfiVZP2asP4vd6Lz2h2toVfsSZEYclVYRJT7sdMkpR5K1pSEqOBkp69eXLT5eylaGmDlbNR3neTy3DlzvXWAqxLmt9OA3Cqmv+DnfqwqfIqUCzaTccptJPm02ppWsD6ja0oUfsT7x1W+qTZ67ifN4tyzLirUyqnupLSmVJOC2UnBRg9R19ddLPCN4lri3reuCg3izAVUKay1KYlQ2Cx5zSlFCwtHEQClXDzGMhXTloBfpE7Bp9I3LtzcCmRENGux3Ys5TYwHH2OHhWr6xbWBn0bGuLmyGSGV2KU5gfCeZ/N1riYzRUXAO0d+/u5dKrhtY+5V9/bYCWm2UJnoWlpsYShKQVfy037wyUyt8rpeQrKflBxOf2Tw/wAtSnw4U9MnelupvD+opcN+W4rsn3eAf7x/DQwr9RVVrmqFUXnilyXHzn6yyr+ep5bqlwQtw3K1k+AH3oPHSFYy4U6IbSOqlKPkkeNZrWrLtvXhTK4znjhSW3wB3CVZI+8ZH36IXiCorcHddVchjMCuR26gw4OiiRhWPvAP72hMk4OdHRLf+UvwsJDQ86uWc4Tw9VriKH8kj/Z/HUUD8eM7G3jtDpr8vKnYqfZJked8Obau5Vtk9FAD/lQUiRX5s9mHGQVvPrS0hI+kpRwB+J117odUFBolKtiI8pMenR2Kc2kEgBLSUt9P3dcw9hKCLj8SVn01aC42moolOJAzlDALyvuw3roJUbrsy3lKk1+9qDDltAu+xmWlx9agCQOBHEQSfXGm4bFVIUUoSSeAzopKdCALm1c591qr8t72XTViviEqrSnQr4F5ePyxrod4bJKLT8K1nU3GFvRFz3PiX3VuD+6Ua5m1ouqr0svghwuEqB68R5n89Wmpvi3pNEtKl0SnWO2WoMCPDSqRUSc+W0lGeFCBjPCTjPfVoRvXTXUkgBJIzIG+28jhXXFENJ2RRsneL+FQPExP21uWlxINEYfENFaS8sqQ6UpIU6k+6G8kpJHMcj0B1PN541zX3tNUbes+75dv1dQKkKYe8tuYMEGO6sc0oWDyUkjBxnKSdcyb/udV57lVe61IbbXUpCpKm2wQlsq+iOLngdOeidZviG3So1sQKDDUuoR4TfktZhIfXwD5qSspJIA5DPQYGnRozTrymVOBNvizIPcQD5WNMdUpCAtIueH/AHU+8GLVStjfq8mK1GdhT4dIMV+O8nhW0v2poFJHbHDqzm6Vq0/dWkU6BPuuu0IQH1vodoz6W1OlSQkpXnqBjI1R2t7732i/f6UwW3qJW3YSYM1xDDbZkspUFNhaCjqnGM4zgAZ5amdpeJDfKqSC1SafLra0Y40x4SXin7eFs4+/VyNhbKipKpCdoHgvPn7vnVORLeSgOpb3aXSLfO1GX/s3Ul5lUIbybh+U+PKU2uWhSVJV7pBHcHOMaAG0GxFHvXeusvPvyn7AoFScYMl7CHKmUKIQykp5DiAClkfNSfVSdPd6+IbfyAypup0ubQQ6ChDj9PDJyQR7qlNjn9mmi1t976tHbym29btqrbpUVnDLjlPS95ilHLjnHwcypeSTn0HbTn8LQ66lC5CbAb9u3d7v0pjM971XrPVa8Cnx1tVz7/3stzauwE1qps/5s2puHCpsIJQp08gG2k9EpQgZPYAAdSNb9Yq1nbn7aO0mqNtVm265FStKknHGhXNDiD1Q4kjIPVKkkHoRrmluZuHde4tfjz7lcUkRWfJYjhoMttgnKiEjlknqepwPQaKGxviJi7aWZJt+4aUmtRFSPNjMOqWj2fI98pWnso4JT0yM9zqo1FadeWwFDLQk2B7iq1uV7Xq24tbbQcCSTwGZqWbL2tUdi/GwzbdSk+ZBrEKTGpdRxwomoWnib+xfG2EKT2Vy6EEn/wAQlr1ndPYao2zR46Hqo2+zPhtOLCA4tskFAUrkCpC1gZIGcDPPVetxvEHtjuNYz1Letaq0qpRVe2Uqow56VrhSk80rTxJCuE4AUAeYwRzSkiR7eeL2BUqKzC3Gp8j5SQkJXVaYhKg/9Z1kkYX6lBwTz4RqRWFOXEfIm2VlJOV+RPGupf2k+tsR3gitPwl2RuXtnvRVpNz2lV6PCdpDrK5MloobUvzGyhKVjkokpPIE9zoheM1a7l8N7ct1xS3KRV48hBUc4S4lxpQ/FSPw0/07evaqqtgx75psZR+hUEORT/eTj89DHxB7iWtcu2rW3Fn1qHcFcuCfGbQinLLrcdtDnGVLXjhJKggADOBxE4wM15MB5tvYcQbjLMEb66l8bW2TYb6C1gJNneGa8Lzc/q5NYUmkwiepBylRH8S/4NAxRBUSNGzfipQqJEoG1dGdColAjJVJUP8ASSFp5k/EAk/as6CWquLqCCiMPgFj3nM/Oh/o6kutuT1DN5W0P7RkjxSAeppanu0l9qsPcJioSMrpkgezT2cZC2VHmcdyk4UPsI76gWvqSUnI66HRZCo7qXUaijEyI3LYXHeF0qFjRM3Vst/b2/vbKG6r5FqSTJpsllR4VNrHvN5HXAVj4pKfXQ/VUJqs8L6mx6N+7/ho1bZXHRr+sZW0N6vhsk8VEqK+ao7vPDeT8ScDuCU9xoW3HbdZsW75FGrcFtMpg8g6jjbdSfmrTnqk45fgeY0blBbafXxVENL3A6HeD9OVBsIlr2jAmZvNjU/GncoeShuVyIphPG4sqWrKj1KjzOtyFRKnUF8MGBKkq9GWVL/wGnunX/cNMIFNXToPP57FNjhQ+8oJ/PUsibq3E+2G6lundcds8i3Bj8IA+GHUDVeOxGWe2s/IfWr8l6WgXbQnxPkEnzp48N9BW34k6dDrFNUhcWPKccjy2cFBDCgOJKhy+cDzHpq3N13tclpVanwbX25qdyokIKnHae4llDGFYCVHhIBI58yNVW2SqzDm/lTrUaqVKopRTHVe2VJID7ilKbQSrClepA948saMN5X5uhEqsJmxqDT6lEcZ4n5ExYSG3OMjh5uJwOEA9D11rMLiJENTqPd2raXPyrx30yiPTsea20pUlLYuFqKE3uo65HhUu8RUOg1/aXyKs3F+U1TYzNMkOYLyXFuhKkpPUp4SrIBxyB7DThdNxW5sZs0F0qkldPgKbiMQ2FhsyHVHBccVg5UcKUpRBPYcsYg+5tWpUzbqTVauyyt2kKZnsOjmWXUuo+Yo88K5px3BGvO6UBW4FgS6BFnssrddamRXnSS2sAlSckA8lJVyIB7aJnDlJKkoT2wL8zf/AK+dZqIhx6NDizVq9n9arbBJtYbNhfXZAPzNTLbjcmg7z2DUvb6EluM297JMpspfntuJUniCgSB1GeeMpIyDqKWfu9RrTvCm7HKplRXJgTFUpqYHk+WUeYtTainr81Sc/HOmLZu1p231tzqXIlMS51Rlpd4IZUtKQlPClIJAyTknp6aDgr7FR8aaKvEdDjJryQhxJyFcPuZB9CUk6qSA5FQ0p1IC1m1s8uevnRuD6PxJsjEIbNzESnbQATYLCdR1J5G1W13F3FtGwadBl3TCdkR5zqmUKajIe4VJTxHiCiOx1Ry66e/e+59y1eyqLPnU52a5JQmJDUfKaWslPEhAPAO2OmjN4kqqqp7aUlRVxeTU8H95lf8A06BtoVql0huQ7Lrdy0uUopDTlFUgAp5548rSTzxjB0MxvZRK9keFrZ335itN/p1gogYX7a3curuCCSRko2y3ZVHZtHqVOcKJ8GTFUOz7Smz/AHgNaXCe3b00Spu6NytMqRTtxrpkoHRqoICwfty4sflqKT7wq9Vz8ot06So9VrgMJV/ElIP56zUhmMk9hR8P1r0qM7JUPxEgdxPkUjzpmbly0DhRIdA9OI6OO1NNj2NY9Q3outBdcQgxaJHePN91WU8Yz26gH0Cz6aie1G2RvSqvVquLEC1qdl2fMWeBKgnmW0n7Op7D4kaw7vbkJve4WYVIZ9kt2mJ9npsRKeABI5eYU9iQBy7AAeursVSozPtTxP8AQDx424DzoLia/wCJP/wtj3f/ACqG5P5L/mVv4JvxFQKrVOZWK1KqlQfU/KlOqedcV1UpRJJ1paWlrPLWVqKlamtOlISAlIyFLS0tLTadWRl1bLgWhRCgcgg4xqwFu3dbO8dqx7H3GlJhXBHHBSrgVjKz2Q4T3PLOeSvUK5mvevaFlByDohAnqjEpULoOo40LxPC0Tkg3KXE5pUNUn6g7wciNalV72Bcdg3Aql1+EpvJJZkoBLT6R3Qr/ABB5juNRgctGKzN6WV28mzNzaWLkt5QCEOOe9JigcgUqJyoDtzCh2PbW3XNi49cpjlx7R1xi4qYfeVBU4EymPqnOMn4K4T9ur68PS8PWwztDh8Q+/ShjWNrhkMYsNg6BY/lq6/AeSuhNQrbO86fZdSqcufEekGTGSy35SwkghwKOSQf1dTh3f5lsn2W2kK9C9JWr8gE6Dc+l1ClT3IFThSIcls4UzIbLax9x56wpR6jV7D/SCdAY9mYsBcnQ3uetWJeBYfOd9oeRtEgbza1TS9N0rivWEKbIDEOnpWHPZYySlK1DoVEklRHbJ5dtb1o7y3Za9KZpLgj1SnsDhZjzUcflD0SrIUB8M4+GoClknWZMc+hOmt4nPMgyQs7R7rW7tKkXhcAxxFLSdgbrb+Pfzok13f286lBfiUhqHQ0PoLTjkBspdKSMEBwkqAI9CND+2KuLevGm11bJfEJ9L/l/rlPMD7M6w+zH01jUwR2I0yTLlvvJfeVcpNxll4U6LCiRmlMMICUnUDfU4vndBF42wKQmioh4kof8wPKXjhChjB/a9dDrWwWTnkPy09W3ZVzXdUBEt2kSZy84UttOG0ftLPup+86gmvScRfLrous2GQ4VJHai4awUoshAzzOQ6mo5gk8tE/bbaGXdEZdzXLJFDtOKPMfqD54C8kdQ3n8OLp2GTy1LI9g7c7TspqW5tTZr1dSAtq3oB4kJPbzSe37WB8FaHu4m7FxX/JQxJUiDSWD/AJtTIvustAcgT+srHLJ6dgNdEVqEPWSzdW5I+vDu1oUrEZOKfh4b2W97pGX/AAB94/1HsjdtU97n7qRKzS2bIsiJ8lWlBwltlA4VSyD89zvjPMJPPPM8+glJycnSJzr5oRMmOSl7a+g3AcqO4fh7MBkMsjLUk5kk6kneTvNLS0tLVSrtLS0tLSpUtLS0tKlSyR007UK461btTRUaJU5UCUjo9HcKFfYcdR8Dy006WpG3VtK2kGxpjjaXElCxcHjR1geIFut05FL3Ms+lXPHTy9o8sMvp+I5Yz9nDreaonhzuo+ZT7lq1pyF/6CaguNpPpk8Qx+8NV8HLXtLq09FEaNNY6vR9AX3jPxrOL9F2EXMJxTPJB7P+JunwAqykTw80WqkLt7dG3JyD04lhKv7qlafIvhSrriuVz0BSfXzHP+jVVW5jyDkL5+ut5m4aoynDc19A+q4Roqxj0IatW+f2qg5gWMA9iaCObYv4pI8qtFI8K0+MkmTd9AaT+sVr/mkaYpmydgUQldy7sUZhKfnNxeFa/wAOIn8tV5dr9ReBDst5f7aidaS5ry85WdSO+kMS3Zbue4D701v0fxZR/Em2H9KAD4q2vKj1Iqfh5tElUGmVW75aPmqknymCfvwMfunUduXxAXZUacaTbjMS2KYBwpj0pHAvHxc6j90J0IVOKV1J14zoNIx95YKWgEDlRSP6MREqDkkqdUN6ztW7h7o6Csz8l6Q8t15xTi1niUpRyVH1J7nWHS0tA1KKjdRrRAAZClpaWlptdpaWlpaVKv/Z"

@keep_alive_app.route("/logo.jpg")
def logo_jpg():
    import base64
    from flask import Response
    r = Response(base64.b64decode(_LOGO_B64), mimetype="image/jpeg")
    r.headers["Cache-Control"] = "public, max-age=86400"
    return r

# ---------------- 🏆 Leaderboard Mini App ----------------
def _tg_user_from_init(init_data):
    """Telegram Mini App initData যাচাই করে ইউজারের তথ্য দেয় (নকল হলে None)।"""
    import hmac, hashlib
    from urllib.parse import parse_qsl
    try:
        if not init_data or not TOKEN:
            return None
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        h = pairs.pop("hash", "")
        secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
        _ok = False
        for _skip in ((), ("signature",)):   # নতুন Telegram-এ signature ফিল্ড থাকে; দুই নিয়মেই যাচাই
            dcs = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()) if k not in _skip)
            if hmac.compare_digest(hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest(), h):
                _ok = True
                break
        if not _ok:
            return None
        if time.time() - int(pairs.get("auth_date", 0) or 0) > 86400 * 2:
            return None
        return json.loads(pairs.get("user", "{}"))
    except Exception:
        return None

def _lb_link_sig(uid):
    import hmac, hashlib
    return hmac.new((TOKEN or "x").encode(), ("lb" + str(uid)).encode(), hashlib.sha256).hexdigest()[:16]

def _lb_url_for(uid):
    """প্রতিটা ইউজারের নিজের কীবোর্ডে সাইন করা লিংক — initData না এলেও ইউজারকে চেনা যায়।"""
    u = _webapp_lb_url()
    return (u + f"?u={uid}&s={_lb_link_sig(uid)}") if u else ""

def _lb_identify(init_data, uid_q, sig_q):
    """(user dict, কারণ) — আগে Telegram initData, না হলে লিংকের সাইন করা u/s দিয়ে।"""
    import hmac
    u = _tg_user_from_init(init_data)
    if u and u.get("id"):
        return u, "ok"
    try:
        if uid_q and sig_q and str(uid_q).isdigit() and hmac.compare_digest(_lb_link_sig(uid_q), str(sig_q)):
            rec = local_users_db.get(str(uid_q), {})
            nm = (rec.get("name") or "").strip()
            parts = nm.split(" ", 1)
            return {"id": int(uid_q), "first_name": parts[0] if nm else "", "last_name": parts[1] if len(parts) > 1 else "", "username": rec.get("username", "")}, "link"
    except Exception:
        pass
    return None, ("no_init" if not init_data else "bad_init")

def _lb_period(tab):
    """(লেবেল, শেষ হওয়ার সময় epoch) — আজ: পরের সকাল ৬টা, সপ্তাহ: পরের সোমবার সকাল ৬টা।"""
    s = _bd_now() - timedelta(hours=6)
    day0 = s.replace(hour=0, minute=0, second=0, microsecond=0)
    if tab == "today":
        return s.strftime("%d %b"), (day0 + timedelta(days=1, hours=6)).timestamp()
    if tab == "week":
        try:
            _st = float(bot_settings.get("lb_start") or 0)
            _lbl = "From " + (datetime.fromtimestamp(_st, timezone(timedelta(hours=6))).strftime("%d %b")) if _st else ""
        except Exception:
            _lbl = ""
        return _lbl, 0   # অটো-রিসেট নেই — অ্যাডমিন Clear করলেই নতুন করে শুরু
    return "All time", 0

def _lb_period_rows(tab):
    if tab in ("all", "week"):
        # Week = আগের লিডারবোর্ডের ডাটা (অ্যাডমিন শেষ Clear করার পর থেকে) — বেশি OTP যার সে উপরে
        return sorted(_lb_rows(), key=lambda x: (x[1], x[2]), reverse=True)
    dk, wk = _bd_day_key(), _bd_week_key()
    if tab == "today":
        ok = bot_settings.get("lb_base_dk") == dk
        ob = (bot_settings.get("lb_day_base") or {}) if ok else {}
        eb = (bot_settings.get("lb_day_ebase") or {}) if ok else {}
    else:
        ok = bot_settings.get("lb_base_wk") == wk
        ob = (bot_settings.get("lb_week_base") or {}) if ok else {}
        eb = (bot_settings.get("lb_week_ebase") or {}) if ok else {}
    rows = []
    for uid, d in local_users_db.items():
        if tab == "today":
            cnt = int(d.get("day_otps", 0) or 0) if d.get("day_key") == dk else 0
            earn = float(d.get("day_earn", 0) or 0) if d.get("earn_day_key") == dk else 0.0
        else:
            cnt = int(d.get("week_otps", 0) or 0) if d.get("week_key") == wk else 0
            earn = float(d.get("week_earn", 0) or 0) if d.get("earn_week_key") == wk else 0.0
        cnt = max(0, cnt - int(ob.get(str(uid), 0) or 0))
        earn = max(0.0, earn - float(eb.get(str(uid), 0) or 0))
        if cnt > 0:
            rows.append((uid, cnt, earn))
    rows.sort(key=lambda x: (x[1], x[2]), reverse=True)
    return rows

_LB_CACHE = {}
def _lb_cached_rows(tab):
    c = _LB_CACHE.get(tab)
    if c and time.time() - c[0] < 5:
        return c[1]
    rows = [r for r in _lb_period_rows(tab) if not local_users_db.get(str(r[0]), {}).get("banned")]
    _LB_CACHE[tab] = (time.time(), rows)
    return rows

def _lb_mask_raw(uid):
    """ইউজারের পুরো নাম (HTML escape ছাড়া — পেজ নিজে escape করে)।"""
    rec = local_users_db.get(str(uid), {})
    nm = (rec.get("name") or "").strip() or (("@" + rec["username"]) if rec.get("username") else "")
    return nm.lstrip("@") or "User"

def _pp_tok(uid):
    import hmac, hashlib
    return f"{uid}-" + hmac.new((TOKEN or "x").encode(), ("pp" + str(uid)).encode(), hashlib.sha256).hexdigest()[:10]

_PP_CACHE = {}
@keep_alive_app.route("/favicon.ico")
def favicon_ico():
    from flask import Response
    return Response("", status=204)

@keep_alive_app.route("/api/pp/<tok>")
def api_pp(tok):
    """ইউজারের Telegram প্রোফাইল ছবি (বট থেকে এনে ক্যাশ করে)। ছবি না থাকলে 404 — পেজ তখন অক্ষর দেখায়।"""
    import hmac
    from flask import Response
    try:
        uid, sig = str(tok).rsplit("-", 1)
        if not uid.isdigit() or not hmac.compare_digest(_pp_tok(uid), f"{uid}-{sig}"):
            return Response("", status=404)
    except Exception:
        return Response("", status=404)
    hit = _PP_CACHE.get(uid)
    if hit and time.time() - hit[0] < (3600 if hit[1] else 600):
        data = hit[1]
    else:
        data = None
        try:
            res = api_call("getUserProfilePhotos", {"user_id": int(uid), "limit": 1}, timeout=15)
            photos = (res.get("result") or {}).get("photos") or []
            if photos:
                sizes = photos[0]
                pick = next((s for s in sizes if int(s.get("width", 0) or 0) >= 160), sizes[-1])
                fi = api_call("getFile", {"file_id": pick["file_id"]}, timeout=15)
                fp = (fi.get("result") or {}).get("file_path")
                if fp:
                    rr = tg_session.get(FILE_URL + fp, timeout=20)
                    if rr.status_code == 200 and rr.content:
                        data = rr.content
        except Exception:
            data = None
        if len(_PP_CACHE) > 400:
            _PP_CACHE.clear()
        _PP_CACHE[uid] = (time.time(), data)
    if not data:
        r = Response("", status=204)   # ছবি নেই — 404 এর বদলে 204, লগে হলুদ লাইন আসে না (পেজে অক্ষর-আইকনই দেখায়)
        r.headers["Cache-Control"] = "public, max-age=300"
        return r
    r = Response(data, mimetype="image/jpeg")
    r.headers["Cache-Control"] = "public, max-age=3600"
    return r

def build_lb_api(tab, init_data, uid_q="", sig_q=""):
    if tab not in ("today", "week", "all"):
        tab = "week"
    rows = _lb_cached_rows(tab)
    out, prev = [], None
    _fetched = 0
    for i, (uid, cnt, earn) in enumerate(rows[:10], 1):
        _rec = local_users_db.get(str(uid), {})
        if not (_rec.get("name") or _rec.get("username")) and _fetched < 8:
            _fetched += 1
            try: _lb_name(uid)   # নাম সেভ না থাকলে একবার Telegram থেকে এনে সেভ করে রাখে
            except Exception: pass
        out.append({"rank": i, "tok": _pp_tok(uid), "name": _lb_mask_raw(uid), "otp": cnt, "earn": round(earn, 2), "gap": (prev - cnt) if prev is not None else 0})
        prev = cnt
    label, closes = _lb_period(tab)
    res = {"tab": tab, "label": label, "closes": closes, "now": time.time(), "rows": out, "total": len(rows), "me": None, "bot": BOT_USERNAME.lstrip("@")}
    u, _why = _lb_identify(init_data, uid_q, sig_q)
    res["why"] = _why
    if u and u.get("id"):
        uid = str(u.get("id"))
        nm = (str(u.get("first_name") or "") + " " + str(u.get("last_name") or "")).strip() or str(u.get("username") or "") or "You"
        me = {"name": nm, "tok": _pp_tok(uid), "uid": uid}
        for t in ("today", "week"):
            rr = _lb_cached_rows(t)
            pos = next((i for i, x in enumerate(rr, 1) if str(x[0]) == uid), 0)
            me[t] = {"rank": pos, "otp": (rr[pos - 1][1] if pos else 0), "earn": round((rr[pos - 1][2] if pos else 0.0), 2)}
        rec = local_users_db.get(uid, {})
        me["balance"] = round(float(rec.get("balance", 0) or 0), 2)
        me["refers"] = int(rec.get("total_refers", 0) or 0)
        me["total_otps"] = int(rec.get("total_otps", 0) or 0)
        try:
            me["withdrawn"] = round(sum(float(w.get("amount", 0) or 0) for w in local_withdrawals_db.values()
                                        if str(w.get("user_id")) == uid and str(w.get("status", "")).lower() == "approved"), 2)
        except Exception:
            me["withdrawn"] = 0.0
        me["min_withdraw"] = float(bot_settings.get("min_withdraw", 0) or 0)
        me["wd_on"] = bool(bot_settings.get("withdraw_on", True))
        me["methods"] = [{"i": i, "name": str(mm).strip(), "emoji": (wm_label(mm) or "")} for i, mm in enumerate(bot_settings.get("w_methods", []))]
        me["links"] = [{"text": str(b.get("text", "")), "url": b["url"]} for b in (bot_settings.get("custom_messages", {}).get("withdrawal", {}).get("buttons", []) or []) if isinstance(b, dict) and b.get("url")]
        res["me"] = me
    return res

@keep_alive_app.route("/api/lb")
def api_lb():
    from flask import Response, request
    try:
        body = json.dumps(build_lb_api(request.args.get("tab", "week"), request.headers.get("X-Init", ""), request.args.get("u", ""), request.args.get("s", "")), ensure_ascii=False)
    except Exception as e:
        body = json.dumps({"error": str(e)[:80], "rows": [], "me": None, "closes": 0, "now": time.time(), "label": "", "tab": "today"})
    r = Response(body, mimetype="application/json")
    r.headers["Cache-Control"] = "no-store"
    return r

@keep_alive_app.route("/leaderboard")
def page_leaderboard():
    from flask import Response
    r = Response(LB_HTML, mimetype="text/html")
    r.headers["Cache-Control"] = "no-store"
    return r

LB_HTML = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,viewport-fit=cover">
<title>TERXO Leaderboard</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{--bg:#0a0508;--red:#e11d2e;--red2:#8e0f1d;--tx:#f4eefc;--mut:#a89bc2;--gold:#f5b400}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:radial-gradient(1200px 500px at 80% -100px,#7a1630,transparent),radial-gradient(900px 500px at -10% 0,#1b1250,transparent),var(--bg);color:var(--tx);font:15px/1.35 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;padding:0 12px 130px;min-height:100vh}
.hero{position:relative;text-align:center;padding:26px 0 14px}
.lang{position:absolute;right:0;top:12px;display:flex;background:#2a0f1a;border:1px solid #5a2336;border-radius:999px;padding:3px}
.lang button{border:0;background:none;color:#e8d5e0;font-weight:800;font-size:13px;padding:7px 12px;border-radius:999px}
.lang button.on{background:linear-gradient(#e11d2e,#a30f20);color:#fff}
.lg{width:112px;height:112px;margin:8px auto 10px;border-radius:50%;background:#000;overflow:hidden;box-shadow:0 0 0 3px #3aa7ff,0 0 26px #2e8dff99}
.lg img{width:100%;height:100%;object-fit:cover;display:block}
.hero h1{margin:0;font-size:44px;font-weight:900;font-style:italic;letter-spacing:1px;background:linear-gradient(#fff,#cfa8ff);-webkit-background-clip:text;background-clip:text;color:transparent}
.tag{margin:4px 0 0;color:#cfd0ff;font-weight:600;letter-spacing:.4px}
.lbh{display:flex;align-items:center;gap:12px;border:2px solid var(--red);border-radius:24px;padding:12px 14px;background:linear-gradient(#150609,#0c0407);margin-top:6px}
.tro{font-size:34px;line-height:1}
.lbh b{font-size:19px;display:block;white-space:nowrap}.lbh small{color:#a9b7ff;font-size:12px;display:block;line-height:1.25}.lbh>div:nth-child(2){min-width:0;flex:1}
.livep{margin-left:auto;flex:none;display:flex;align-items:center;gap:6px;background:linear-gradient(#e11d2e,#a30f20);border-radius:999px;padding:9px 13px;font-weight:900;font-size:14px}
.livep i{width:11px;height:11px;border-radius:50%;background:#ff5b6b;box-shadow:0 0 0 0 #ff5b6b99;animation:lp 1.4s infinite}
@keyframes lp{100%{box-shadow:0 0 0 9px #ff5b6b00}}
.tabs{display:flex;gap:4px;margin:14px 0;border:1.5px solid #3a2733;border-radius:999px;padding:5px;background:#0d0609}
.tabs button{flex:1;border:0;background:none;color:#f1e7f7;font-weight:800;font-size:16px;padding:12px 4px;border-radius:999px}
.tabs button.on{background:linear-gradient(#e11d2e,#a30f20);box-shadow:0 4px 14px #e11d2e66;color:#fff}
.pod{display:grid;grid-template-columns:1fr 1.12fr 1fr;gap:8px;align-items:end;margin:112px 0 16px}
.pc{position:relative;border-radius:26px;padding:50px 6px 12px;text-align:center;border:1.5px solid}
.pc.p1{border-color:#8a6a00;background:linear-gradient(#3a2d04,#1a1304);padding-top:62px;padding-bottom:18px}
.pc.p2{border-color:#6b7280;background:linear-gradient(#3b4150,#1c1f28)}
.pc.p3{border-color:#8a5a2b;background:linear-gradient(#4a2a14,#22130a)}
.pav{position:absolute;left:50%;top:-34px;transform:translateX(-50%);width:84px;height:84px;border-radius:50%;padding:5px;display:grid;place-items:center}
.p1 .pav{top:-46px;width:104px;height:104px;background:linear-gradient(#ffe27a,#c58a00)}
.p2 .pav{background:linear-gradient(#f1f5f9,#8b95a3)}.p3 .pav{background:linear-gradient(#f0b27a,#9a5b27)}
.av{position:relative;overflow:hidden;width:100%;height:100%;border-radius:50%;display:grid;place-items:center;font-weight:900;color:#fff;font-size:30px;border:3px solid #0b0b1d}.av img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.crown{position:absolute;left:50%;top:-84px;transform:translateX(-50%);font-size:44px;filter:drop-shadow(0 4px 8px #0008)}
.rb{position:absolute;left:50%;top:38px;transform:translateX(-50%);width:34px;height:34px;border-radius:50%;display:grid;place-items:center;font-weight:900;border:3px solid #fff;color:#1b1b1b;font-size:17px}
.p1 .rb{top:46px;background:#f5b400}.p2 .rb{background:#e2e8f0}.p3 .rb{background:#d9944f}
.pn{margin-top:14px;font-weight:900;letter-spacing:1px;font-size:17px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.p1 .pn{color:#ffd84a;font-size:19px}
.po{color:var(--mut);font-weight:700;font-size:14px;margin-top:2px}
.list{display:flex;flex-direction:column;gap:12px}
.rw{position:relative;display:flex;align-items:center;gap:10px;border-radius:26px;padding:14px;border:2px solid #7a1220;background:linear-gradient(135deg,#190509,#4a0912)}
.rw.r1{border-color:#f5b400;background:linear-gradient(135deg,#b07600,#f5b400 60%,#c98b00);color:#fff}
.rw.r2{border-color:#cfd6df;background:linear-gradient(135deg,#59647a,#97a3b8 60%,#6d7890)}
.rw.r3{border-color:#e69a56;background:linear-gradient(135deg,#7c3a14,#b86a2f 60%,#8e4a1d)}
.rn{width:42px;height:42px;border-radius:50%;background:#f4ecee;color:#1b1650;font-weight:900;font-size:17px;display:grid;place-items:center;flex:none}
.rw .av{width:60px;height:60px;flex:none;border:4px solid #ffffff55;font-size:28px}
.mid{flex:1;min-width:0}
.nm{font-weight:900;font-size:19px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.st{color:#d9ffe4;font-weight:700;font-size:14px;margin-top:4px;display:flex;flex-direction:column;gap:1px}.st span{white-space:nowrap}
.st b{color:#7dffb0}.r1 .st b,.r2 .st b,.r3 .st b{color:#d9ffcf}
.bar{height:11px;border-radius:99px;background:#ffffff22;margin-top:10px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:99px;background:linear-gradient(90deg,#f5b400,#ff9d00)}
.rt{text-align:right;flex:none}
.big{font-size:36px;font-weight:900;line-height:1}.big small{font-size:18px;margin-left:4px;opacity:.85}
.gap{font-weight:800;font-size:13px;white-space:nowrap;margin-top:8px;opacity:.95}
.empty{text-align:center;color:var(--mut);padding:50px 0;font-weight:700}
.prof{border:2px solid var(--red);border-radius:26px;padding:18px;background:linear-gradient(135deg,#190509,#3a0710)}
.prof .top{display:flex;align-items:center;gap:14px}
.prof .av{width:76px;height:76px;flex:none}
.prof h3{margin:0;font-size:24px}.prof small{color:var(--mut)}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:16px}
.cell{background:#ffffff10;border:1px solid #ffffff1a;border-radius:18px;padding:12px 6px;text-align:center}
.cell small{display:block;color:var(--mut);font-weight:700;font-size:12px;letter-spacing:.5px}
.cell b{display:block;font-size:22px;margin:3px 0}.cell span{font-size:13px;color:#7dffb0;font-weight:700}
.g2{grid-template-columns:1fr 1fr}.g1{grid-template-columns:1fr}.wms{display:flex;flex-wrap:wrap;gap:10px}.wm{flex:1 1 44%;display:flex;align-items:center;justify-content:center;gap:8px;border:0;color:#fff;font-weight:800;font-size:16px;padding:13px 10px;border-radius:16px;background:linear-gradient(#e11d2e,#a30f20);box-shadow:0 4px 14px #e11d2e55}.wm img{width:24px;height:24px;object-fit:contain}.wmi{font-size:20px}.hint{margin-top:10px;color:var(--mut);font-size:13px;font-weight:600;text-align:center}.wls{display:flex;flex-direction:column;gap:8px;margin-top:12px}.wl{display:block;text-align:center;border:1.5px solid #3a2733;border-radius:14px;padding:11px;color:#cfd0ff;font-weight:800}
.sec{margin:18px 0 8px;font-weight:900;font-size:17px}
.me{position:fixed;left:10px;right:10px;bottom:10px;z-index:9;display:flex;align-items:center;gap:10px;border:2.5px solid var(--red);border-radius:28px;padding:10px 12px;background:linear-gradient(#150609,#0a0407);box-shadow:0 -6px 24px #000a}
.me .c{text-align:center;min-width:46px}.me .c b{display:block;font-size:26px;line-height:1.1}.me .c small{font-weight:800;color:#a9b7ff;letter-spacing:.5px;font-size:13px}
.me .av{width:62px;height:62px;flex:none;border:4px solid #9b8cff;font-size:26px}
.me .nmw{flex:1;min-width:0}.me .nmw b{display:block;font-size:19px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.me .nmw small{color:#a9b7ff;font-weight:700;font-size:15px}
.earn{border:2px solid #b04bff;border-radius:18px;background:linear-gradient(#e11d2e,#a30f20);padding:9px 14px;text-align:center;flex:none}
.earn b{display:block;color:#7dffb0;font-size:22px;line-height:1.1}.earn small{font-weight:800;font-size:15px}
</style></head><body>
<div class="hero">
 <div class="lang"><button data-l="bn">বাং</button><button data-l="en" class="on">EN</button></div>
 <div class="lg"><img src="/logo.jpg" alt="TERXO"></div>
 <h1>TERXO</h1><div class="tag" id="tag">Fast • Easy • Reliable</div>
</div>
<div class="lbh"><div class="tro">🏆</div><div><b id="ttl">Today Leaderboard</b><small id="sub">—</small></div><div class="livep"><i></i>LIVE</div></div>
<div class="tabs" id="tabs"></div>
<div id="view"></div>
<div class="me" id="me"></div>
<script>
const tg=window.Telegram&&Telegram.WebApp;if(tg){tg.ready();tg.expand();try{tg.setHeaderColor('#0a0508');tg.setBackgroundColor('#0a0508')}catch(e){}}
let LANG='en',TAB='week',D={},SKEW=0;const PK=()=>TAB==='profile'?'week':TAB;
try{const l=localStorage.getItem('lblang');if(l)LANG=l}catch(e){}
const T={en:{today:'Today',week:'Weekly',all:'All-Time',profile:'Profile',tT:'Today Leaderboard',tW:'Weekly Leaderboard',tA:'All-Time Leaderboard',tP:'My Profile',closes:'closes in',rank:'RANK',otp:'OTP',earn:'My Earning',lead:'Leading',none:'No OTP yet — be the first!',join:'Get 1 OTP to join',alltime:'since last reset',me:'You',bal:'BALANCE',tot:'TOTAL OTP',ref:'REFERS',todayL:'TODAY',weekL:'WEEK',allL:'ALL-TIME',open:'Open from the bot to see your profile',tk:'tk',uid:'USER ID',wdn:'TOTAL WITHDRAWN',minw:'MINIMUM WITHDRAW',meth:'WITHDRAW',off:'Withdrawals are currently off',hint:'Tap a method — the bot chat opens to continue',need:'Need',more:'more to withdraw',rk:'RANK'},
bn:{today:'আজ',week:'সাপ্তাহিক',all:'সব সময়',profile:'প্রোফাইল',tT:'আজকের লিডারবোর্ড',tW:'সাপ্তাহিক লিডারবোর্ড',tA:'সব সময়ের লিডারবোর্ড',tP:'আমার প্রোফাইল',closes:'শেষ হতে',rank:'র‍্যাংক',otp:'OTP',earn:'আমার আয়',lead:'এগিয়ে',none:'এখনো কোনো OTP নেই — প্রথম হও!',join:'১টি OTP নিয়ে যোগ দাও',alltime:'শেষ রিসেটের পর',me:'আপনি',bal:'ব্যালেন্স',tot:'মোট OTP',ref:'রেফার',todayL:'আজ',weekL:'সপ্তাহ',allL:'সব সময়',open:'প্রোফাইল দেখতে বট থেকে খুলুন',tk:'টাকা',uid:'ইউজার আইডি',wdn:'মোট উইথড্র',minw:'সর্বনিম্ন উইথড্র',meth:'উইথড্র',off:'উইথড্র এখন বন্ধ আছে',hint:'মেথডে চাপ দিন — বটের চ্যাট খুলে যাবে',need:'আরও',more:'লাগবে উইথড্র করতে',rk:'র‍্যাংক'}};
const t=k=>T[LANG][k]||k;
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const hue=s=>{let h=0;for(const c of s)h=(h*31+c.charCodeAt(0))%360;return h};
const av=(n,k)=>`<div class="av" style="background:hsl(${hue(n)},65%,48%)"><span>${esc((n[0]||'?').toUpperCase())}</span>${k?`<img src="/api/pp/${k}" alt="" onerror="this.remove()">`:''}</div>`;
const fm=v=>(Math.round(v*100)/100).toString();
function cd(sec){if(sec<=0)return '00:00:00';const d=Math.floor(sec/86400);sec%=86400;const h=Math.floor(sec/3600),m=Math.floor(sec%3600/60),s=Math.floor(sec%60);const p=x=>String(x).padStart(2,'0');return (d?d+'d ':'')+p(h)+':'+p(m)+':'+p(s)}
function head(){const d=D[PK()];
 document.getElementById('ttl').textContent=t({today:'tT',week:'tW',all:'tA',profile:'tP'}[TAB]);
 let sub='—';if(TAB==='profile'){sub=(D.week&&D.week.me)?D.today.me.name:'—'}
 else if(d){if(d.closes){sub=d.label+' • '+t('closes')+' '+cd(d.closes-(Date.now()/1000+SKEW))}else sub=(d.label?d.label+' • ':'')+t('alltime')}
 document.getElementById('sub').textContent=sub}
function tabs(){document.getElementById('tabs').innerHTML=['week','today','profile'].map(k=>`<button data-t="${k}" class="${k===TAB?'on':''}">${t(k)}</button>`).join('')}
function podium(r){const o=[r[1],r[0],r[2]],c=['p2','p1','p3'];
 return '<div class="pod">'+o.map((x,i)=>{if(!x)return '<div></div>';return `<div class="pc ${c[i]}">${c[i]==='p1'?'<div class="crown">👑</div>':''}<div class="pav">${av(x.name,x.tok)}</div><div class="rb">${x.rank}</div><div class="pn">${esc(x.name)}</div><div class="po">${x.otp} OTP</div></div>`}).join('')+'</div>'}
function rows(r){const top=Math.max(1,r[0]?r[0].otp:1);
 return '<div class="list">'+r.map(x=>{const cl=x.rank<=3?'r'+x.rank:'';const gp=x.rank===1?'👑 '+t('lead'):'+'+x.gap+' OTP → #'+(x.rank-1);
 return `<div class="rw ${cl}"><div class="rn">${String(x.rank).padStart(2,'0')}</div>${av(x.name,x.tok)}<div class="mid"><div class="nm">${esc(x.name)}</div><div class="st"><span>⚡ ${x.otp} OTP</span><span>💵 <b>${fm(x.earn)} ${t('tk')}</b></span></div><div class="bar"><i style="width:${Math.max(4,Math.round(x.otp/top*100))}%"></i></div></div><div class="rt"><div class="big">${x.otp}<small>OTP</small></div><div class="gap">${gp}</div></div></div>`}).join('')+'</div>'}
function profile(){const w=D.week,m=w&&w.me;if(!m)return `<div class="empty">${t('open')}<br><small style="opacity:.6">${w&&w.why?esc(w.why):''}</small></div>`;
 const cell=(l,k)=>{const z=m[k]||{};return `<div class="cell"><small>${l}</small><b>${z.rank?'#'+z.rank:'—'}</b><div style="font-weight:800">${z.otp||0} OTP</div><span>${fm(z.earn||0)} ${t('tk')}</span></div>`};
 const kv=(l,v)=>`<div class="cell"><small>${l}</small><b>${v}</b></div>`;
 const meth=(m.methods||[]).map(x=>`<button class="wm" data-i="${x.i}">${x.emoji?`<img src="/api/emoji/${x.emoji}" alt="" onerror="this.remove()">`:'<span class="wmi">💳</span>'}<span>${esc(x.name)}</span></button>`).join('');
 const links=(m.links||[]).map(x=>`<a class="wl" data-u="${esc(x.url)}">${esc(x.text)}</a>`).join('');
 const lack=m.balance<m.min_withdraw?`<div class="hint">${t('need')} ৳${fm(m.min_withdraw-m.balance)} ${t('more')}</div>`:'';
 return `<div class="prof"><div class="top">${av(m.name,m.tok)}<div><h3>${esc(m.name)}</h3><small>${t('uid')}: ${esc(m.uid)}</small></div></div>
 <div class="grid g2">${cell(t('weekL'),'week')}${cell(t('todayL'),'today')}</div>
 <div class="grid g2">${kv(t('bal'),'৳'+fm(m.balance))}${kv(t('wdn'),'৳'+fm(m.withdrawn))}${kv(t('ref'),m.refers)}${kv(t('tot'),m.total_otps)}</div>
 <div class="grid g1">${kv(t('minw'),'৳'+fm(m.min_withdraw))}</div>
 <div class="sec">${t('meth')}</div>${m.wd_on?`<div class="wms">${meth}</div><div class="hint">${t('hint')}</div>${lack}${links?`<div class="wls">${links}</div>`:''}`:`<div class="empty" style="padding:18px 0">${t('off')}</div>`}</div>`}
function view(){const el=document.getElementById('view');
 if(TAB==='profile'){el.innerHTML=profile();return}
 const d=D[TAB];if(!d){el.innerHTML='<div class="empty">…</div>';return}
 if(!d.rows.length){el.innerHTML=`<div class="empty">${t('none')}</div>`;return}
 el.innerHTML=podium(d.rows)+rows(d.rows)}
function meBar(){const d=D[PK()],el=document.getElementById('me');const m=d&&d.me;
 if(!m){el.style.display='none';return}el.style.display='flex';
 const z=m[PK()]||{};
 el.innerHTML=`<div class="c"><b>${z.rank?'#'+z.rank:'-'}</b><small>${t('rank')}</small></div>${av(m.name,m.tok)}<div class="nmw"><b>${esc(m.name)}</b><small>${z.otp?(z.otp+' OTP'):t('join')}</small></div><div class="c"><b>${z.otp||0}</b><small>OTP</small></div><div class="earn"><b>${fm(z.earn||0)}</b><small>${t('earn')}</small></div>`}
function render(){tabs();head();view();meBar();document.querySelectorAll('.lang button').forEach(b=>b.classList.toggle('on',b.dataset.l===LANG));
 document.getElementById('tag').textContent='Fast • Easy • Reliable'}
document.addEventListener('click',e=>{const wm=e.target.closest('.wm');if(wm){const u='https://t.me/'+(D.week&&D.week.bot||'')+'?start=wd_'+wm.dataset.i;if(tg){tg.openTelegramLink(u);setTimeout(()=>tg.close(),150)}else location.href=u;return}
 const wl=e.target.closest('.wl');if(wl){const u=wl.dataset.u;if(tg&&/^https:\/\/t\.me\//.test(u))tg.openTelegramLink(u);else if(tg)tg.openLink(u);else window.open(u,'_blank');return}
 const b=e.target.closest('[data-t]');if(b){TAB=b.dataset.t;render();pull();return}
 const l=e.target.closest('[data-l]');if(l){LANG=l.dataset.l;try{localStorage.setItem('lblang',LANG)}catch(x){}render()}});
async function pull(){const k=PK();
 try{const q=new URLSearchParams(location.search);const r=await fetch('/api/lb?tab='+k+'&u='+encodeURIComponent(q.get('u')||'')+'&s='+encodeURIComponent(q.get('s')||''),{cache:'no-store',headers:{'X-Init':(tg&&tg.initData)||''}});const d=await r.json();D[k]=d;SKEW=d.now-Date.now()/1000;render()}catch(e){}}
render();pull();setInterval(pull,8000);setInterval(head,1000);
</script></body></html>'''

@keep_alive_app.route("/api/traffic")
def api_traffic():
    from flask import Response
    try:
        body = json.dumps(build_traffic_api(), ensure_ascii=False)
    except Exception as e:
        body = json.dumps({"error": str(e)[:80], "live": [], "today": []})
    r = Response(body, mimetype="application/json")
    r.headers["Cache-Control"] = "no-store"
    return r

_EMO_CACHE = {}

@keep_alive_app.route("/api/emoji/<eid>")
def api_emoji(eid):
    """সার্ভিসের Premium ইমুজি (লোগো) ছবি আকারে — Telegram থেকে এনে ক্যাশ করে পেজে দেয়।"""
    from flask import Response
    if not str(eid).isdigit() or len(str(eid)) > 25:
        return Response("", status=404)
    hit = _EMO_CACHE.get(eid)
    if hit is None:
        try:
            res = api_call("getCustomEmojiStickers", {"custom_emoji_ids": [eid]}, timeout=15)
            st = (res.get("result") or [None])[0]
            if not st:
                return Response("", status=404)
            if st.get("is_animated") or st.get("is_video"):
                fid = (st.get("thumbnail") or {}).get("file_id")
            else:
                fid = st.get("file_id")
            if not fid:
                fid = (st.get("thumbnail") or {}).get("file_id")
            if not fid:
                return Response("", status=404)
            fi = api_call("getFile", {"file_id": fid}, timeout=15)
            fp = (fi.get("result") or {}).get("file_path")
            if not fp:
                return Response("", status=404)
            rr = tg_session.get(FILE_URL + fp, timeout=20)
            if rr.status_code != 200 or not rr.content:
                return Response("", status=404)
            ext = fp.rsplit(".", 1)[-1].lower()
            mime = {"webp": "image/webp", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webm": "video/webm"}.get(ext, "image/webp")
            hit = (rr.content, mime)
            if len(_EMO_CACHE) > 300:
                _EMO_CACHE.clear()
            _EMO_CACHE[eid] = hit
        except Exception:
            return Response("", status=404)
    r = Response(hit[0], mimetype=hit[1])
    r.headers["Cache-Control"] = "public, max-age=86400"
    return r

@keep_alive_app.route("/traffic")
def page_traffic():
    from flask import Response
    r = Response(WEBAPP_HTML.replace("__BOT__", BOT_USERNAME.lstrip("@")), mimetype="text/html")
    r.headers["Cache-Control"] = "no-store"
    return r

WEBAPP_HTML = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,viewport-fit=cover">
<title>TERXO Live OTP</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{--bg1:#dbe8ff;--bg2:#eef3ff;--tx:#0f1f4d;--mut:#5d6b94;--ok:#16a34a;--okb:#7be0a4;--warn:#e08a00;--warnb:#f6c453;--bad:#e11d48;--badb:#f59db0}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:linear-gradient(#dbe8ff,#eef3ff 300px,#f4f7ff);min-height:100vh;color:var(--tx);font:15px/1.35 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;padding:12px 14px 34px}
.hero{background:linear-gradient(135deg,#1d2f9c,#2a4be0 55%,#3f6bff);border-radius:26px;padding:14px;color:#fff;box-shadow:0 10px 26px #2a4be055,0 0 0 4px #ffffff55}
.top{display:flex;align-items:center;gap:12px}
.lg{width:58px;height:58px;border-radius:50%;background:#000;overflow:hidden;flex:none;box-shadow:0 0 0 2px #5ad1ff88,0 0 14px #35b7ff99}.lg img{width:100%;height:100%;display:block;object-fit:cover}
.top h1{margin:0;font-size:22px;font-weight:800;letter-spacing:-.3px}.top h1 b{color:#ffc83d}
.top small{display:block;font-size:12px;color:#cdd8ff;font-weight:500}
.livepill{margin-left:auto;display:flex;align-items:center;gap:6px;background:#ffffff22;border-radius:999px;padding:6px 11px;font-weight:800;font-size:12px;color:#7dffb0}
.dot{width:9px;height:9px;border-radius:50%;background:#2cf27d;animation:p 1.4s infinite}
@keyframes p{0%{box-shadow:0 0 0 0 #2cf27d99}100%{box-shadow:0 0 0 10px #2cf27d00}}
.tick{position:relative;height:84px;margin-top:12px;border-radius:20px;background:linear-gradient(#0d1a63,#142a8f);border:2px solid #5a76ff66;overflow:hidden}
.tick:before{content:"";position:absolute;inset:0;background:repeating-linear-gradient(0deg,transparent 0 21px,#ffffff14 21px 22px)}
.tick .lbl{position:absolute;left:12px;top:8px;font-size:12px;font-weight:800;letter-spacing:2px;color:#a9baff;display:flex;align-items:center;gap:6px}
.tick .lbl i{width:8px;height:8px;border-radius:50%;background:#2cf27d}
.coinw{position:absolute;right:10px;bottom:10px;animation:bob 3.6s ease-in-out infinite}
@keyframes bob{0%,100%{transform:translateY(38px)}35%,65%{transform:translateY(-12px)}}
.coin{position:relative;display:flex;align-items:center;gap:8px;background:linear-gradient(135deg,#ffb100,#ffd24a);color:#2b1b00;border-radius:999px;padding:6px 16px 6px 6px;font-weight:900;font-size:26px;box-shadow:0 4px 14px #0006}
.coin .f{width:40px;height:40px;border-radius:50%;background:#fff;display:grid;place-items:center;font-size:24px}
.coin small{font-size:13px;font-weight:800;margin-left:-3px}
.sky{position:absolute;inset:0;overflow:hidden;pointer-events:none}
.bal{position:absolute;bottom:-44px;display:flex;align-items:center;gap:5px;background:linear-gradient(135deg,#ffb100,#ffd24a);color:#2b1b00;border-radius:999px;padding:3px 11px 3px 3px;font-weight:900;font-size:14px;box-shadow:0 3px 10px #0006;opacity:0;animation:bal 3.8s ease-in-out forwards}
.bal .f{width:26px;height:26px;border-radius:50%;background:#fff;display:grid;place-items:center;font-size:16px}
@keyframes bal{0%{transform:translateY(0) scale(.7);opacity:0}20%{transform:translateY(-70px) scale(1);opacity:1}62%{transform:translateY(-62px) scale(1);opacity:1}100%{transform:translateY(14px) scale(.8);opacity:0}}
.coin.go{animation:cin .7s cubic-bezier(.2,.9,.3,1.2)}
@keyframes cin{0%{transform:translateX(-160%) scale(.6);opacity:0}100%{transform:none;opacity:1}}
.vol{display:flex;align-items:center;gap:6px;margin-top:12px}
.vb{border:0;color:#fff;background:#ffffff1f;border:1px solid #ffffff30;border-radius:999px;padding:11px 12px;font-weight:800;font-size:14px;white-space:nowrap;display:flex;align-items:center;gap:6px;flex:none}
.vb:active{background:#ffffff40}
.eq{flex:1;min-width:0;overflow:hidden;display:flex;align-items:center;justify-content:center;gap:5px;height:44px}
.eq i{width:6px;border-radius:4px;background:#ffffff33;height:14px}
.eq i.on{background:linear-gradient(#69ff9e,#1fc760);box-shadow:0 0 8px #2cf27d99;animation:bar 1.1s ease-in-out infinite alternate}
@keyframes bar{0%{transform:scaleY(.65)}100%{transform:scaleY(1.05)}}
.snd{margin-top:8px;text-align:center;font-size:12px;color:#cdd8ff}
.stats{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:14px 0 12px}
.st{display:flex;align-items:center;gap:10px;border-radius:20px;padding:12px;border:2px solid}
.st.g{background:linear-gradient(135deg,#e1f9ea,#c6f1d6);border-color:#8fe0ae}
.st.p{background:linear-gradient(135deg,#f1e8ff,#e2d3ff);border-color:#c8aef7}
.ic{width:46px;height:46px;border-radius:14px;display:grid;place-items:center;flex:none;color:#fff}
.g .ic{background:linear-gradient(#22c55e,#15803d)}.p .ic{background:linear-gradient(#a855f7,#6d28d9)}
.st b{display:block;font-size:20px;line-height:1.1;white-space:nowrap}.st span{font-size:12px;color:var(--mut)}
.chips{display:flex;gap:9px;overflow-x:auto;padding:2px 2px 12px;scrollbar-width:none}.chips::-webkit-scrollbar{display:none}
.chip{flex:none;display:flex;align-items:center;gap:8px;padding:9px 15px;border-radius:999px;background:#fff;color:var(--tx);font-weight:700;box-shadow:0 2px 8px #1d2f9c1a}
.chip.on{background:linear-gradient(135deg,#2b6bff,#1747d8);color:#fff}
h2{font-size:20px;margin:6px 0 10px;display:flex;justify-content:space-between;align-items:baseline;font-weight:800}h2 small{color:var(--mut);font-weight:500;font-size:13px}
.card{background:#fff;border:2px solid var(--okb);border-radius:22px;padding:14px;margin-bottom:12px;box-shadow:0 8px 20px #1d2f9c14;background-image:linear-gradient(#effcf4,#fff 60%)}
.card.Good{border-color:var(--warnb);background-image:linear-gradient(#fff8e6,#fff 60%)}
.card.Slow{border-color:var(--badb);background-image:linear-gradient(#fff0f3,#fff 60%)}
.row{display:flex;align-items:center;gap:8px}.row>div:not(.fl):not(.spd){min-width:0;flex:1 1 auto}
.fl{width:46px;height:46px;border-radius:50%;background:#fff;box-shadow:0 2px 8px #0002;display:grid;place-items:center;font-size:28px;flex:none}
.nm{font-weight:800;font-size:18px;display:flex;align-items:center;gap:7px;flex-wrap:wrap;row-gap:2px}
.sv{display:inline-flex;align-items:center;gap:6px;color:var(--mut);font-size:14px;font-weight:600}
.bi{width:22px;height:22px;display:inline-grid;place-items:center;flex:none}.bi img{width:22px;height:22px;object-fit:contain}
.sv .bi,.sv .bi img{width:30px;height:30px}.chip .bi,.chip .bi img{width:28px;height:28px}
.bd{width:22px;height:22px;border-radius:7px;display:inline-grid;place-items:center;font-size:12px;font-weight:800;color:#fff}
.new{background:#ef4444;color:#fff;font-size:11px;font-weight:900;border-radius:6px;padding:2px 7px}
.spd{margin-left:auto;flex:none;display:flex;align-items:center;gap:6px;border:2px solid;border-radius:16px;padding:3px 10px 3px 6px;background:#fff}
.spd small{display:block;font-size:9px;font-weight:900;letter-spacing:1.5px;color:#2b4fd6;text-align:center}.spd b{font-size:15px}
.Fast .spd{border-color:var(--okb)}.Good .spd{border-color:var(--warnb)}.Slow .spd{border-color:var(--badb)}
.nd{transform-origin:19px 22px;animation:sw .9s ease-in-out infinite alternate}@keyframes sw{from{transform:rotate(-16deg)}to{transform:rotate(16deg)}}
.c-Fast{color:var(--ok)}.c-Good{color:var(--warn)}.c-Slow{color:var(--bad)}
svg.sp{width:100%;height:auto;overflow:visible;margin:6px 0 4px;display:block}
.ft{display:flex;align-items:center;gap:10px}
.rxs{font-size:14px;font-weight:700;flex:1;display:flex;align-items:center;gap:8px;color:var(--ok);min-width:0}
.rxs .ck{width:24px;height:24px;border-radius:50%;background:var(--ok);color:#fff;display:grid;place-items:center;font-size:14px;flex:none}
.rxs span.t{line-height:1.2;font-size:13px}
.idl{color:var(--mut);font-size:14px;font-weight:600;flex:1}
.btn{border:0;border-radius:16px;padding:12px 13px;font-weight:800;font-size:15px;color:#fff;background:linear-gradient(135deg,#22c55e,#15803d);box-shadow:0 6px 14px #16a34a55;white-space:nowrap;flex:none}
.btn:active{transform:scale(.97)}
.bar{height:11px;border-radius:99px;margin-top:10px;background:repeating-linear-gradient(135deg,#bfeed0 0 8px,#d9f6e4 8px 16px);overflow:hidden;position:relative;width:62%}
.bar i{position:absolute;inset:0 auto 0 0;background:linear-gradient(90deg,#22c55e,#6ee7a0);border-radius:99px}
.tcard{background:#fff;border-radius:22px;padding:4px 14px;box-shadow:0 8px 20px #1d2f9c14}
.tr{display:flex;align-items:center;gap:10px;padding:11px 0;border-top:1px solid #e5eaf8}.tr:first-child{border-top:0}
.tr .fl{width:40px;height:40px;font-size:24px}
.pill{margin-left:auto;font-size:12px;font-weight:800;padding:6px 11px;border-radius:999px}
.pill.run{background:#dcfce7;color:var(--ok)}.pill.old{background:#eef1fb;color:var(--mut)}
.empty{color:var(--mut);text-align:center;padding:26px 0}
</style></head><body>
<div class="hero">
 <div class="top"><div class="lg"><img alt="TERXO" src="/logo.jpg"></div>
 <div><h1>TERXO <b>Live OTP</b></h1><small id="clk">—</small></div>
 <div class="livepill"><span class="dot"></span>LIVE</div></div>
 <div class="tick"><div class="lbl"><i></i>LIVE OTP</div><div class="sky" id="sky"></div><div class="coinw"><div class="coin" id="coin" style="display:none"><div class="f" id="cf">🌍</div><span id="cn">0</span><small>OTP</small></div></div></div>
 <div class="vol"><button class="vb" id="vm">🔉 Vol −</button><div class="eq" id="eq"></div><button class="vb" id="vp">🔊 Vol +</button></div>
 <div class="snd" id="snd">🔔 Tap anywhere once to turn sound on</div>
</div>
<div class="stats">
 <div class="st g"><div class="ic"><svg width="24" height="24" viewBox="0 0 24 24" fill="#fff"><rect x="3" y="13" width="4" height="8" rx="1"/><rect x="10" y="8" width="4" height="13" rx="1"/><rect x="17" y="3" width="4" height="18" rx="1"/></svg></div><div><b id="sc">0</b><span>countries working now</span></div></div>
 <div class="st p"><div class="ic"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg></div><div><b id="lo">—</b><span>last OTP received</span></div></div>
</div>
<div class="chips" id="chips"></div>
<h2>🟢 Live now <small>tap Get Number to start</small></h2><div id="live"></div>
<h2>Today's traffic <small id="tc"></small></h2><div class="tcard" id="today"></div>
<script>
const tg=window.Telegram&&Telegram.WebApp;if(tg){tg.ready();tg.expand();try{tg.setHeaderColor('#dbe8ff');tg.setBackgroundColor('#dbe8ff')}catch(e){}}
const BOT="__BOT__";let DATA=null,FILTER="All",PREV=null,VOL=6,AC=null;
try{const v=localStorage.getItem('tvol');if(v!==null)VOL=Math.max(0,Math.min(10,+v))}catch(e){}
const hue=s=>{let h=0;for(const c of s)h=(h*31+c.charCodeAt(0))%360;return h};
let EMO={};const _H={};function hh(id){const el=document.getElementById(id);return{set innerHTML(h){if(_H[id]!==h){_H[id]=h;el.innerHTML=h}}}}
const lbs=s=>`<span class="bd" style="background:hsl(${hue(s)},65%,46%)">${(s[0]||'?').toUpperCase()}</span>`;
function lb(s){const t=document.createElement('template');t.innerHTML=lbs(s);return t.content.firstChild}
const bdg=s=>EMO[s]?`<span class="bi"><img src="/api/emoji/${EMO[s]}" alt="${esc(s)}" onerror="this.replaceWith(lb(this.alt))"></span>`:lbs(s);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const bd=t=>new Date(t*1000).toLocaleTimeString('en-US',{hour:'numeric',minute:'2-digit',timeZone:'Asia/Dhaka'});
/* ---- sound ---- */
function unlock(){if(!AC){try{AC=new(window.AudioContext||window.webkitAudioContext)()}catch(e){}}
 if(AC&&AC.state==='suspended'){try{AC.resume()}catch(e){}}
 document.getElementById('snd').textContent=(AC&&VOL>0)?'🔊 Sound on — beep on every new OTP':(VOL>0?'🔇 Sound not supported here':'🔇 Muted (tap Vol + )')}
['touchstart','click'].forEach(e=>document.addEventListener(e,unlock,{passive:true}));
function beep(){if(!AC||VOL<=0)return;try{const t=AC.currentTime,g=AC.createGain();g.gain.setValueAtTime(0.0001,t);g.gain.exponentialRampToValueAtTime(Math.max(.02,VOL/10*.5),t+.02);g.gain.exponentialRampToValueAtTime(.001,t+.4);g.connect(AC.destination);
 [880,1320].forEach((f,i)=>{const o=AC.createOscillator();o.type='sine';o.frequency.value=f;o.connect(g);o.start(t+i*.13);o.stop(t+i*.13+.22)})}catch(e){}}
function setVol(v){VOL=Math.max(0,Math.min(10,v));try{localStorage.setItem('tvol',VOL)}catch(e){}drawEq();unlock();beep()}
document.getElementById('vm').onclick=()=>setVol(VOL-1);document.getElementById('vp').onclick=()=>setVol(VOL+1);
const H=[14,22,30,38,30,24,34,40,30,22,16,24];
function drawEq(){const on=Math.round(VOL/10*H.length);document.getElementById('eq').innerHTML=H.map((h,i)=>`<i class="${i<on?'on':''}" style="height:${h}px;animation-delay:${(i*.09).toFixed(2)}s"></i>`).join('')}
drawEq();
/* ---- ui ---- */
function spark(a,col){const m=Math.max(1,...a),w=300,h=56,st=w/(a.length-1);
 const pts=a.map((v,i)=>[i*st,h-8-(v/m)*(h-18)]);const p=pts.map(q=>q[0].toFixed(1)+','+q[1].toFixed(1)).join(' ');
 const e=pts[pts.length-1];
 return `<svg class="sp" viewBox="0 0 ${w} ${h}"><polygon points="0,${h} ${p} ${w},${h}" fill="${col}" fill-opacity=".12"/><polyline points="${p}" fill="none" stroke="${col}" stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round"/><circle cx="${e[0]-8}" cy="${e[1]}" r="6" fill="#fff" stroke="${col}" stroke-width="3"/></svg>`}
function gauge(sp){const c=sp==='Fast'?'#16a34a':sp==='Good'?'#e08a00':'#e11d48',a=sp==='Fast'?60:sp==='Good'?0:-60;
 return `<svg width="38" height="26" viewBox="0 0 38 26"><path d="M4 22A15 15 0 0 1 34 22" fill="none" stroke="#e5e9f5" stroke-width="5" stroke-linecap="round"/><path d="M4 22A15 15 0 0 1 34 22" fill="none" stroke="${c}" stroke-width="5" stroke-linecap="round" stroke-dasharray="${sp==='Fast'?47:sp==='Good'?32:16} 60"/><g transform="rotate(${a} 19 22)"><g class="nd" style="animation-duration:${sp==='Fast'?.55:sp==='Good'?.9:1.4}s"><line x1="19" y1="22" x2="19" y2="10" stroke="#1b2550" stroke-width="2.4" stroke-linecap="round"/></g></g><circle cx="19" cy="22" r="2.6" fill="#1b2550"/></svg>`}
function getnum(){const u=`https://t.me/${BOT}?start=getnumber`;if(tg){tg.openTelegramLink(u);setTimeout(()=>tg.close(),150)}else location.href=u}
document.addEventListener('click',e=>{const c=e.target.closest('.chip');if(c){FILTER=c.dataset.s;render()}if(e.target.closest('.btn'))getnum()});
function render(){if(!DATA)return;const d=DATA;EMO={};[...d.live,...d.today].forEach(x=>{if(x.emoji)EMO[x.service]=x.emoji});
 document.getElementById('sc').textContent=d.countries;
 document.getElementById('lo').textContent=d.last_otp?bd(d.last_otp):'—';
 const svs=['All',...new Set(d.live.map(x=>x.service))];if(!svs.includes(FILTER))FILTER='All';
 hh('chips').innerHTML=svs.map(s=>`<div class="chip ${s===FILTER?'on':''}" data-s="${esc(s)}">${s==='All'?'▦ All Platforms':bdg(s)}</div>`).join('');
 const nw=new Set(d.today.filter(t=>d.now-t.start<=900).map(t=>t.service+'|'+t.iso));
 const L=d.live.filter(x=>FILTER==='All'||x.service===FILTER);
 hh('live').innerHTML=L.length?L.map(x=>{const col=x.speed==='Fast'?'#16a34a':x.speed==='Good'?'#e08a00':'#e11d48';
  return `<div class="card ${x.speed}"><div class="row"><div class="fl">${x.flag}</div>
  <div><div class="nm">${esc(x.country)}${nw.has(x.service+'|'+x.iso)?'<span class="new">NEW</span>':''}</div><div class="sv">${bdg(x.service)}</div></div>
  <div class="spd">${gauge(x.speed)}<div><small>SPEED</small><b class="c-${x.speed}">⚡ ${x.speed}</b></div></div></div>${spark(x.spark,col)}
  <div class="ft"><div class="${x.receiving?'rxs':'idl'}">${x.receiving?'<span class="ck">✓</span><span class="t">Receiving · '+x.count+' in 30m</span>':'Last OTP '+Math.floor(x.last_ago/60)+'m ago'}</div>
  <button class="btn">⚡ Get Number →</button></div>${x.receiving?`<div class="bar"><i style="width:${Math.min(100,Math.round(x.count/30*100))}%"></i></div>`:''}</div>`}).join(''):'<div class="empty">No traffic in the last 30 minutes…</div>';
 document.getElementById('tc').textContent=d.today.length+' today';
 hh('today').innerHTML=d.today.length?d.today.map(x=>`<div class="tr"><div class="fl">${x.flag}</div>
  <div><div class="nm" style="font-size:16px">${esc(x.country)}</div><div class="sv">${bdg(x.service)}</div></div>
  <div class="pill ${x.running?'run':'old'}">${x.running?'● Running':'Start '+bd(x.start)}</div></div>`).join(''):'<div class="empty">No traffic yet today</div>'}
let PN=null;
function balloon(flag,i){const s=document.getElementById('sky');if(!s)return;const e=document.createElement('div');e.className='bal';
 e.style.left=(3+(i%4)*10+Math.random()*3)+'%';e.style.animationDelay=(i*0.4)+'s';e.innerHTML='<span class="f">'+flag+'</span>OTP';s.appendChild(e);setTimeout(()=>e.remove(),4800+i*400)}
function ticker(d){const tot=d.today.reduce((s,x)=>s+(x.n||0),0);const top=d.live.slice().sort((a,b)=>a.last_ago-b.last_ago)[0];
 const c=document.getElementById('coin');
 if(tot||top){c.style.display='flex';document.getElementById('cn').textContent=tot||(top?top.count:0);if(top)document.getElementById('cf').textContent=top.flag}
 const cur={};d.today.forEach(x=>{cur[x.service+'|'+x.iso]=x});
 if(PN!==null){const fresh=[];for(const k in cur){const dn=cur[k].n-(PN[k]||0);if(dn>0)fresh.push([cur[k].flag,Math.min(dn,3)])}
  if(!fresh.length&&PREV!==null&&d.last_otp>PREV&&top)fresh.push([top.flag,1]);
  if(fresh.length){c.classList.remove('go');void c.offsetWidth;c.classList.add('go');beep();try{tg&&tg.HapticFeedback&&tg.HapticFeedback.impactOccurred('light')}catch(e){}
   let n=0;fresh.forEach(([f,k])=>{for(let i=0;i<k&&n<6;i++,n++)balloon(f,n)})}}
 PN={};for(const k in cur)PN[k]=cur[k].n;PREV=d.last_otp}
async function pull(){try{const r=await fetch('/api/traffic',{cache:'no-store'});DATA=await r.json();if(PREV===null)PREV=DATA.last_otp||0;ticker(DATA);render()}catch(e){}}
function clk(){document.getElementById('clk').textContent=new Date().toLocaleTimeString('en-US',{hour:'numeric',minute:'2-digit',second:'2-digit',timeZone:'Asia/Dhaka'})+' (BD)'}
clk();setInterval(clk,1000);pull();setInterval(pull,3000);
</script></body></html>'''

def _web_port():
    """Railway যে পোর্ট দেয় (PORT ভেরিয়েবল) সেটাতেই ওয়েব সার্ভার চলবে; না থাকলে 8000।"""
    try:
        return int(os.environ.get("PORT") or 8000)
    except Exception:
        return 8000

def run_keep_alive():
    # use_reloader=False এবং debug=False না হলে Flask আলাদা প্রসেস স্পন করার চেষ্টা করে, যেটা bot থ্রেডকে আটকে দিতে পারে
    import logging as _lg
    _lg.getLogger('werkzeug').setLevel(_lg.ERROR)   # প্রতিটা পেজ/ছবির রিকোয়েস্ট (GET /api/...) লগে আসবে না; শুধু আসল error আসবে
    keep_alive_app.run(host="0.0.0.0", port=_web_port(), debug=False, use_reloader=False)

if __name__ == "__main__":
    threading.Thread(target=run_keep_alive, daemon=True).start()
    print(f"🌐 Keep-Alive (Flask) server started on port {_web_port()}")
    _wu_dbg = _webapp_url()
    print(f"🧭 Mini App URL: {_wu_dbg}" if _wu_dbg else "⚠️ Mini App URL পাওয়া যায়নি — Railway-তে Generate Domain করুন (বা WEBAPP_URL দিন)। তাই TRAFFIC আগের মতো লেখা দেখাচ্ছে।")
    while True:
        try:
            main()
        except Exception as e:
            print(f"⚠️ Bot crashed, restarting in 3s... Error: {e}")
            time.sleep(3)
