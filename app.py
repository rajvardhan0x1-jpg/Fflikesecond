from flask import Flask, request, jsonify
import asyncio
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from google.protobuf.json_format import MessageToJson
import binascii
import aiohttp
import requests
import json
import like_pb2
import like_count_pb2
import uid_generator_pb2
import time
from collections import defaultdict
from datetime import datetime, timezone, timedelta
import random
import os
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ============ CONFIG ==============
API_KEY          = "raj"
JWT_API_URL      = "https://all-in-one-jwt.vercel.app/token"
AUTO_UPDATE_URL  = "https://auto-update-devil.vercel.app/"

DEFAULT_BD_CLIENT_URL  = "https://clientbp.ggpolarbear.com"
DEFAULT_IND_CLIENT_URL = "https://client.ind.freefiremobile.com"
DEFAULT_US_CLIENT_URL  = "https://client.us.freefiremobile.com"

OB_AES_KEY = b'4>!?DMF*4U+:T$.4'
OB_AES_IV  = b'tru1*eN!tIC.b}j~'

OB_USER_AGENT       = "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)"
OB_X_GA_SV          = "1794159117"
OB_X_UNITY_VERSION  = "2018.4.12f1"
DEFAULT_RELEASE_VER = "OB56"

KEY_LIMIT          = 90
TOKEN_CACHE_TTL    = 4 * 60 * 60
FAILED_TTL         = 300
AUTO_SYNC_INTERVAL = 30 * 60  # हर 30 मिनट में ऑटो-चेक
BASE_DIR           = os.path.dirname(os.path.abspath(__file__))

# ============== APP =============
app = Flask(__name__)

TOKEN_CACHE     = {}
FAILED_ACCOUNTS = {}
tracker         = defaultdict(lambda: [0, time.time()])
liked_cache     = defaultdict(set)

GAME_CONFIG = {
    "release_version": DEFAULT_RELEASE_VER,
    "current_version": "1.135.3",
    "play_version": "1.135.1",
    "client_urls": {
        "BD": DEFAULT_BD_CLIENT_URL,
        "IND": DEFAULT_IND_CLIENT_URL,
        "US": DEFAULT_US_CLIENT_URL,
    },
    "last_synced": 0.0,
    "source": "default",
}


# ============ HELPERS ============
def run_async(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor() as pool:
        return pool.submit(asyncio.run, coro).result()


def get_today_midnight_timestamp():
    now = datetime.now()
    return datetime(now.year, now.month, now.day).timestamp()


def sync_game_config(force=False):
    now = time.time()
    if not force and (now - GAME_CONFIG["last_synced"] < AUTO_SYNC_INTERVAL):
        return GAME_CONFIG

    try:
        resp = requests.get(AUTO_UPDATE_URL, timeout=8, verify=False)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict):
                rel_ver = str(data.get("latest_release_version") or "").strip()
                if rel_ver:
                    GAME_CONFIG["release_version"] = rel_ver

                if data.get("current_version"):
                    GAME_CONFIG["current_version"] = str(data["current_version"]).strip()
                if data.get("play_version"):
                    GAME_CONFIG["play_version"] = str(data["play_version"]).strip()

                c_urls = data.get("client_url")
                if isinstance(c_urls, dict):
                    ind_u = str(c_urls.get("ind") or "").strip().rstrip("/")
                    us_u  = str(c_urls.get("us") or "").strip().rstrip("/")
                    etc_u = str(c_urls.get("etc") or c_urls.get("bd") or "").strip().rstrip("/")
                    if ind_u:
                        GAME_CONFIG["client_urls"]["IND"] = ind_u
                    if us_u:
                        GAME_CONFIG["client_urls"]["US"] = us_u
                    if etc_u:
                        GAME_CONFIG["client_urls"]["BD"] = etc_u

                GAME_CONFIG["last_synced"] = now
                GAME_CONFIG["source"] = "auto-update-api"
                print(
                    f"🔄 [AUTO-UPDATE] Synced -> Release={GAME_CONFIG['release_version']} | "
                    f"IND={GAME_CONFIG['client_urls']['IND']} | BD={GAME_CONFIG['client_urls']['BD']}"
                )
    except Exception as e:
        print(f"⚠️ [AUTO-UPDATE] Sync skipped/failed ({e}) — using current config")

    return GAME_CONFIG


def _account_file(server_name):
    if server_name == "IND":
        return os.path.join(BASE_DIR, "accounts_ind.json")
    elif server_name in {"BR", "US", "SAC", "NA"}:
        return os.path.join(BASE_DIR, "accounts_br.json")
    else:
        return os.path.join(BASE_DIR, "accounts_bd.json")


def load_accounts(server_name):
    filename = _account_file(server_name)

    if not os.path.exists(filename):
        fallback = os.path.join(BASE_DIR, "accounts_ind.json")
        print(f"⚠️ {os.path.basename(filename)} not found, trying accounts_ind.json")
        if not os.path.exists(fallback):
            print("❌ No account file found")
            return []
        filename = fallback

    accounts = []
    print(f"📂 Loading from: {os.path.basename(filename)} for server {server_name}")
    try:
        with open(filename, "r", encoding="utf-8") as f:
            data = json.load(f)

        if not isinstance(data, list):
            print(f"❌ {os.path.basename(filename)} must be a JSON array []")
            return []

        for item in data:
            if not isinstance(item, dict):
                continue
            uid      = str(item.get("uid", "")).strip()
            password = str(item.get("password", "")).strip()
            if uid and password and uid.lower() != "uid" and password.lower() != "password":
                accounts.append({"uid": uid, "password": password})

    except json.JSONDecodeError as e:
        print(f"❌ Invalid JSON in {os.path.basename(filename)}: {e}")
        return []
    except Exception as e:
        print(f"❌ Error loading accounts: {e}")
        return []

    print(f"✅ Total {len(accounts)} accounts loaded for {server_name}")
    return accounts


async def generate_jwt_token(session, uid, password):
    try:
        url = f"{JWT_API_URL}?uid={uid}&password={password}"
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=20), ssl=False) as response:
            if response.status == 200:
                data = await response.json(content_type=None)
                if isinstance(data, dict):
                    token = data.get('jwt_token') or data.get('token')
                    if token:
                        FAILED_ACCOUNTS.pop(uid, None)
                        return token, "OK"
            FAILED_ACCOUNTS[uid] = time.time()
            return None, f"JWT_HTTP_{response.status}"
    except asyncio.TimeoutError:
        FAILED_ACCOUNTS[uid] = time.time()
        return None, "JWT_TIMEOUT"
    except Exception as e:
        FAILED_ACCOUNTS[uid] = time.time()
        return None, f"JWT_ERR:{type(e).__name__}"


async def get_valid_token(session, uid, password):
    if uid in TOKEN_CACHE:
        cached = TOKEN_CACHE[uid]
        remaining = (cached["expires_at"] - datetime.now(timezone.utc)).total_seconds()
        if remaining > 0:
            return cached["token"], "CACHE_HIT"

    now = time.time()
    if uid in FAILED_ACCOUNTS and (now - FAILED_ACCOUNTS[uid]) < FAILED_TTL:
        return None, "FAILED_COOLDOWN"

    token, reason = await generate_jwt_token(session, uid, password)
    if not token:
        return None, reason

    TOKEN_CACHE[uid] = {
        "token": token,
        "expires_at": datetime.now(timezone.utc) + timedelta(seconds=TOKEN_CACHE_TTL),
    }
    print(f"🆕 [CACHE STORED] UID {uid} — cached for 4 hours")
    return token, "FRESH_TOKEN"


def encrypt_message(plaintext):
    cipher = AES.new(OB_AES_KEY, AES.MODE_CBC, OB_AES_IV)
    padded = pad(plaintext, AES.block_size)
    return binascii.hexlify(cipher.encrypt(padded)).decode('utf-8')


def enc(uid):
    message = uid_generator_pb2.uid_generator()
    fields  = list(message.DESCRIPTOR.fields)
    setattr(message, fields[0].name, int(uid))
    if len(fields) > 1:
        setattr(message, fields[1].name, 1)
    return encrypt_message(message.SerializeToString())


def create_protobuf_message(user_id, region):
    message = like_pb2.like()
    message.uid = int(user_id)
    message.region = region
    return message.SerializeToString()


def decode_protobuf(binary):
    try:
        items = like_count_pb2.Info()
        items.ParseFromString(binary)
        return items
    except Exception as e:
        print(f"[PROTO-ERR] {e} | BytesLen={len(binary) if binary else 0}")
        return None


# ============== API CALLS ==============
def _get_headers(token):
    return {
        'User-Agent': OB_USER_AGENT,
        'Accept': "*/*",
        'Accept-Encoding': "deflate, gzip",
        'X-GA-SV': OB_X_GA_SV,
        'Authorization': f"Bearer {token}",
        'X-GA': "v1 1",
        'ReleaseVersion': GAME_CONFIG["release_version"],
        'Content-Type': "application/x-www-form-urlencoded",
        'X-Unity-Version': OB_X_UNITY_VERSION,
    }


def _client_url(server_name):
    sync_game_config(force=False)
    urls = GAME_CONFIG["client_urls"]
    if server_name == "IND":
        return urls["IND"]
    elif server_name in {"BR", "US", "SAC", "NA"}:
        return urls["US"]
    else:
        return urls["BD"]


def get_player_info(encrypted_uid, server_name, token):
    try:
        edata = bytes.fromhex(encrypted_uid)
        url = f"{_client_url(server_name)}/GetPlayerPersonalShow"
        response = requests.post(
            url,
            data=edata,
            headers=_get_headers(token),
            verify=False,
            timeout=12
        )
        print(f"[INFO] {server_name} -> HTTP {response.status_code} | Bytes={len(response.content)} | URL={url}")
        if response.status_code != 200:
            print(f"[INFO-BODY] {response.text[:160]}")
            return None
        return decode_protobuf(response.content)
    except Exception as e:
        print(f"[INFO-EXC] {e}")
        return None


def _like_url(server_name):
    return f"{_client_url(server_name)}/LikeProfile"


async def send_like(session, encrypted_uid, token, url):
    try:
        edata = bytes.fromhex(encrypted_uid)
        async with session.post(
            url,
            data=edata,
            headers=_get_headers(token),
            timeout=aiohttp.ClientTimeout(total=15),
            ssl=False
        ) as response:
            body = await response.read()
            return response.status, len(body)
    except asyncio.TimeoutError:
        return 408, 0
    except Exception:
        return 500, 0


async def process_account(session, target_uid, encrypted_uid, account, url, semaphore):
    async with semaphore:
        try:
            token, token_status = await get_valid_token(session, account['uid'], account['password'])
            if not token:
                print(f"❌ [{account['uid']}] Token Failed: {token_status}")
                return {"uid": account['uid'], "status": 0, "reason": token_status}

            http_status, body_len = await send_like(session, encrypted_uid, token, url)
            if http_status == 200:
                liked_cache[target_uid].add(account['uid'])
                print(f"✅ [{account['uid']}] Like Request HTTP 200 (resp_bytes={body_len})")
                return {"uid": account['uid'], "status": 200, "reason": "HTTP_200_OK"}
            else:
                print(f"⚠️ [{account['uid']}] Like Request Failed: HTTP {http_status}")
                return {"uid": account['uid'], "status": http_status, "reason": f"LIKE_HTTP_{http_status}"}
        except Exception as e:
            return {"uid": account['uid'], "status": 500, "reason": f"ERR:{type(e).__name__}"}


async def send_all_likes(target_uid, server_name, url, accounts, max_likes=None):
    protobuf_message = create_protobuf_message(target_uid, server_name)
    encrypted_uid    = encrypt_message(protobuf_message)

    already_liked = liked_cache.get(target_uid, set())
    fresh_accounts = [acc for acc in accounts if acc['uid'] not in already_liked]

    print(f"📊 Total: {len(accounts)} | Fresh: {len(fresh_accounts)} | Already Liked: {len(already_liked)} | MaxLikes: {max_likes}")

    if not fresh_accounts:
        return {
            'http_200_success': 0,
            'failed': 0,
            'total_accounts': len(accounts),
            'already_liked_cached': len(already_liked),
            'attempted_now': 0,
            'max_likes_cap': max_likes,
            'failure_reasons': {}
        }

    random.shuffle(fresh_accounts)

    if max_likes is not None and int(max_likes) > 0:
        batch = fresh_accounts[:int(max_likes)]
    else:
        batch = fresh_accounts[:2000]

    semaphore = asyncio.Semaphore(5 if max_likes else 25)
    connector = aiohttp.TCPConnector(ssl=False, limit=50)
    async with aiohttp.ClientSession(connector=connector) as session:
        tasks = [
            process_account(session, target_uid, encrypted_uid, acc, url, semaphore)
            for acc in batch
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    http_200_count = 0
    failed_count = 0
    failure_reasons = defaultdict(int)

    for r in results:
        if isinstance(r, dict):
            if r.get("status") == 200:
                http_200_count += 1
            else:
                failed_count += 1
                failure_reasons[r.get("reason", "UNKNOWN")] += 1
        else:
            failed_count += 1
            failure_reasons["TASK_EXCEPTION"] += 1

    return {
        'http_200_success': http_200_count,
        'failed': failed_count,
        'total_accounts': len(accounts),
        'already_liked_cached': len(already_liked),
        'attempted_now': len(batch),
        'max_likes_cap': max_likes,
        'failure_reasons': dict(failure_reasons)
    }


async def find_working_check_token(accounts):
    connector = aiohttp.TCPConnector(ssl=False)
    async with aiohttp.ClientSession(connector=connector) as session:
        for account in accounts:
            token, reason = await get_valid_token(session, account['uid'], account['password'])
            if token:
                print(f"✅ Check Token ready from UID: {account['uid']}")
                return token
    return None


# ============== ROUTES ================
@app.route('/', methods=['GET'])
def home():
    sync_game_config(force=False)
    return jsonify({
        "status": "online",
        "api": f"RDX UID PASS LIKE API ({GAME_CONFIG['release_version']})",
        "release_version": GAME_CONFIG["release_version"],
        "current_version": GAME_CONFIG["current_version"],
        "client_urls": GAME_CONFIG["client_urls"],
        "auto_update_source": GAME_CONFIG["source"],
        "token_cache_ttl": f"{TOKEN_CACHE_TTL}s (4 hours)",
        "failed_cooldown": f"{FAILED_TTL}s",
        "channel": "t.me/rajvardhan_12",
        "endpoints": {
            "/like": "?uid=UID&server_name=IND&key=raj&max_likes=5",
            "/sync-update": "?key=raj",
            "/reset-cache": "?key=raj",
        },
    })


@app.route('/sync-update', methods=['GET'])
def manual_sync_update():
    if request.args.get("key") != API_KEY:
        return jsonify({"error": "Invalid key"}), 403
    cfg = sync_game_config(force=True)
    return jsonify({
        "message": "Game config synced from auto-update API",
        "config": cfg,
    })


@app.route('/like', methods=['GET'])
def handle_requests():
    sync_game_config(force=False)

    uid           = request.args.get("uid")
    server_name   = request.args.get("server_name", "").upper()
    key           = request.args.get("key")
    max_likes_arg = request.args.get("max_likes")
    client_ip     = request.remote_addr or "unknown"

    if key != API_KEY:
        return jsonify({"error": "Invalid or missing API key 🔑"}), 403
    if not uid or not server_name:
        return jsonify({"error": "UID and server_name are required"}), 400

    valid_servers = ["IND", "BR", "US", "SAC", "NA", "BD", "RU", "ID", "ME", "PK"]
    if server_name not in valid_servers:
        return jsonify({"error": f"Invalid server. Use: {valid_servers}"}), 400

    max_likes = None
    if max_likes_arg is not None and str(max_likes_arg).strip().isdigit() and int(max_likes_arg) > 0:
        max_likes = int(max_likes_arg)

    accounts = load_accounts(server_name)
    if not accounts:
        return jsonify({"error": f"No accounts found for server {server_name}"}), 500

    today_midnight = get_today_midnight_timestamp()
    count, last_reset = tracker[client_ip]
    if last_reset < today_midnight:
        tracker[client_ip] = [0, time.time()]
        count = 0
    if count >= KEY_LIMIT:
        return jsonify({"error": "Daily limit reached",
                        "remains": f"(0/{KEY_LIMIT})"}), 429

    check_token = run_async(find_working_check_token(accounts))
    if not check_token:
        return jsonify({"error": "Token generation failed - no valid accounts working"}), 500

    encrypted_uid = enc(uid)

    before = get_player_info(encrypted_uid, server_name, check_token)
    if before is None:
        return jsonify({"error": "Invalid UID or server", "status": 0}), 200
    try:
        before_data = json.loads(MessageToJson(before))
        before_like = int(before_data['AccountInfo'].get('Likes', 0))
    except Exception:
        return jsonify({"error": "Data parsing failed", "status": 0}), 200

    like_url = _like_url(server_name)
    send_stats = run_async(send_all_likes(uid, server_name, like_url, accounts, max_likes=max_likes))

    time.sleep(1.5)

    after = get_player_info(encrypted_uid, server_name, check_token)
    if after is None:
        return jsonify({"error": "Could not verify likes after command",
                        "status": 0}), 200

    try:
        after_data   = json.loads(MessageToJson(after))
        after_like   = int(after_data['AccountInfo']['Likes'])
        player_id    = int(after_data['AccountInfo']['UID'])
        player_name  = str(after_data['AccountInfo']['PlayerNickname'])

        like_given = after_like - before_like
        status     = 1 if like_given > 0 else 2

        if like_given > 0:
            tracker[client_ip][0] += 1
            count += 1

        remains = KEY_LIMIT - count

        return jsonify({
            "LikesGivenByAPI":    like_given,
            "LikesafterCommand":  after_like,
            "LikesbeforeCommand": before_like,
            "PlayerNickname":     player_name,
            "UID":                player_id,
            "status":             status,
            "remains":            f"({remains}/{KEY_LIMIT})",
            "AccountsStats": {
                "TotalAccounts":       send_stats['total_accounts'],
                "AttemptedNow":        send_stats['attempted_now'],
                "MaxLikesCap":         send_stats['max_likes_cap'],
                "HTTP_200_Success":    send_stats['http_200_success'],
                "FailedAccounts":      send_stats['failed'],
                "AlreadyLikedCached":  send_stats['already_liked_cached'],
                "FailureReasons":      send_stats['failure_reasons']
            }
        })
    except Exception as e:
        return jsonify({"error": str(e), "status": 0}), 500


@app.route('/reset-cache', methods=['GET'])
def reset_cache():
    if request.args.get("key") != API_KEY:
        return jsonify({"error": "Invalid key"}), 403
    liked_cache.clear()
    TOKEN_CACHE.clear()
    FAILED_ACCOUNTS.clear()
    sync_game_config(force=True)
    return jsonify({
        "message": "liked_cache, TOKEN_CACHE, and FAILED_ACCOUNTS cleared + game config synced",
        "release_version": GAME_CONFIG["release_version"],
        "client_urls": GAME_CONFIG["client_urls"],
        "Channel": "t.me/rajvardhan_12"
    })


# ============= ENTRY POINT ==============
if __name__ == '__main__':
    sync_game_config(force=True)
    print(f"🚀 Server started - Smart Like System! ({GAME_CONFIG['release_version']} | 4H Token Cache)")
    print(f"🌐 Client URLs: {GAME_CONFIG['client_urls']}")
    print(f"⏱️  Token Cache TTL = {TOKEN_CACHE_TTL}s (4 hours)")
    app.run(host='0.0.0.0', port=5069, debug=False, use_reloader=False)
