# -*- coding: utf-8 -*-
"""전력파트 사내 웹 서버 (파이썬 표준 라이브러리만 · 인터넷 연결 없이 동작)

폴더 :
  server.py        ← 이 파일
  index.html       ← 화면 (서버가 그대로 내려 줌)
  data/            ← 서버가 처음 켤 때 만듦 (data.json · backup/)
켜기 : python server.py  →  검은 창에 나오는 주소를 브라우저로 열기

수정 이력
  v0.1.0  2026-12-14  처음 만듦 — '사내 웹 서버 만들기' 문서 2장 기본 서버 그대로
                      (판 번호 409 · 안전하게 쓰기 · 잠금 · 사내 대역만 · 매일 백업 60개)
  v0.2.0  2026-12-14  3장 백업 · 되돌리기 — 큰 작업 전 백업 (special-*, 20개) · 백업 목록 · 바뀌는 내용 미리 보기 ·
                      되돌리기 (직전 상태를 한 번 더 백업) · 데이터 크기 · 디스크 남은 공간 (폴더 크기는 1분에 한 번만 셈) ·
                      data.json 이 깨져 있으면 옆으로 옮겨 두고 빈 상태로 켬 · 남은 임시 파일 정리.
                      로그인 (4장) 전까지 백업 · 되돌리기는 서버 PC (127.0.0.1) 에서만.
  v0.3.0  2026-12-15  4장 로그인 · 권한 — 비밀번호는 scrypt 해시만 · 로그인 토큰은 해시만 저장 (12시간) ·
                      5번 틀리면 1분 잠금 · 역할 (총괄 관리자 · 관리자 · 편집자 · 조회=로그인 없이 보기만) ·
                      회원가입 → 승인 대기 → 관리자 승인 · 거절 · 막기 · 비밀번호 초기화 · IP 고정 ·
                      서버가 요청마다 역할 확인 (저장 = 편집자 이상 · 백업 · 계정 = 관리자 이상) · 감사 기록 ·
                      처음 켤 때 검은 창에서 총괄 관리자를 정함 (python server.py --admin 으로 다시 정하기).
                      백업 · 되돌리기는 '서버 PC 에서만' → '관리자 로그인' 으로 바뀜.
"""
import os, sys, re, json, gzip, time, shutil, threading, secrets, ipaddress, socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

APP_VER = "0.3.0"                                   # 버전 — 고칠 때마다 올림
PORT = int(os.environ.get("PORT", "3000"))
DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(DIR, "data")   # 시험할 때만 다른 폴더로
DATA_FILE = os.path.join(DATA_DIR, "data.json")
BACKUP_DIR = os.path.join(DATA_DIR, "backup")
KEEP_BACKUPS = 60                                   # 매일 백업 60개까지
MAX_BODY = 20 * 1024 * 1024                         # 한 번에 받는 최대 크기
KEY_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")

# 접속 허용 : 사설 대역 (사내망) 만 — 그 밖은 403
ALLOW = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128")]

LOCK = threading.Lock()                             # 저장 · 읽기를 한 줄로 (여럿이 같이 저장해도 섞이지 않게)
state = {"data": {}, "revs": {}, "rev": 0}           # data : 항목 → 글자(JSON) · revs : 항목마다 판 번호 · rev : 전체 판


def write_atomic(path, raw):
    """임시 파일에 다 쓴 뒤 바꿔치기 — 쓰다가 꺼져도 예전 파일은 그대로"""
    tmp = "%s.%s.tmp" % (path, secrets.token_hex(4))
    with open(tmp, "wb") as f:
        f.write(raw)
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)


def load():
    os.makedirs(BACKUP_DIR, exist_ok=True)
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "rb") as f:
            o = json.loads(f.read().decode("utf-8"))
        state.update(data=o.get("data", {}), revs=o.get("revs", {}), rev=o.get("rev", 0))


def save_file():
    raw = json.dumps(state, ensure_ascii=False).encode("utf-8")
    write_atomic(DATA_FILE, raw)


def daily_backup():
    """하루에 한 번 data.json 을 압축해 backup/ 에 (오래된 것부터 지움)"""
    name = os.path.join(BACKUP_DIR, "data-%s.json.gz" % time.strftime("%Y-%m-%d"))
    if os.path.exists(DATA_FILE) and not os.path.exists(name):
        with open(DATA_FILE, "rb") as f:
            write_atomic(name, gzip.compress(f.read(), 6))
        old = sorted(x for x in os.listdir(BACKUP_DIR) if x.startswith("data-"))
        for x in old[:max(0, len(old) - KEEP_BACKUPS)]:
            os.remove(os.path.join(BACKUP_DIR, x))


def ip_allowed(ip):
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
        if a.version == 6 and a.ipv4_mapped:
            a = a.ipv4_mapped
        return any(a in n for n in ALLOW)
    except ValueError:
        return False


class H(BaseHTTPRequestHandler):
    server_version = "InHouse/" + APP_VER

    def log_message(self, *a):                      # 검은 창에 요청마다 찍지 않음 (필요하면 지움)
        pass

    def send_obj(self, code, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        gz = len(raw) > 1024 and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if gz:
            raw = gzip.compress(raw, 5 if len(raw) < 262144 else 1)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers(); self.wfile.write(raw)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("too big")
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def guard(self):
        if not ip_allowed(self.client_address[0]):
            self.send_obj(403, {"error": "사내망에서만 쓸 수 있습니다"}); return False
        return True

    def do_GET(self):
        if not self.guard():
            return
        p = urlparse(self.path).path
        if p in ("/", "/index.html"):
            with open(os.path.join(DIR, "index.html"), "rb") as f:
                raw = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers(); self.wfile.write(raw); return
        if p == "/api/state":                       # 처음 열 때 : 모든 항목 + 판 번호
            with LOCK:
                return self.send_obj(200, {"data": state["data"], "revs": state["revs"], "rev": state["rev"], "ver": APP_VER})
        if p == "/api/rev":                         # 3초마다 : 전체 판만 (바뀌었는지)
            return self.send_obj(200, {"rev": state["rev"]})
        if extra_get(self, p):                       # 3장 : 백업 · 디스크
            return
        self.send_obj(404, {"error": "없는 주소"})

    def do_PUT(self):
        if not self.guard():
            return
        p = urlparse(self.path).path
        if not p.startswith("/api/data/"):
            return self.send_obj(404, {"error": "없는 주소"})
        key = p[len("/api/data/"):]
        if not key or len(key) > 60 or set(key) - KEY_OK:
            return self.send_obj(400, {"error": "항목 이름이 올바르지 않습니다"})
        try:
            b = self.body(); value = b["value"]; base = int(b.get("rev", 0))
            json.loads(value)                       # JSON 글자인지 확인
        except Exception:
            return self.send_obj(400, {"error": "보낸 값이 올바르지 않습니다"})
        with LOCK:
            cur = state["revs"].get(key, 0)
            if base != cur:                         # 그사이 다른 사람이 저장 → 덮어쓰지 않고 알림 (화면이 다시 받아 합침)
                return self.send_obj(409, {"error": "다른 사람이 먼저 저장했습니다", "rev": cur, "value": state["data"].get(key)})
            old = state["data"].get(key)
            state["data"][key] = value
            state["revs"][key] = cur + 1
            state["rev"] += 1
            try:
                save_file()
            except OSError as e:                    # 디스크가 가득 차는 등 → 메모리도 되돌림
                if old is None:
                    state["data"].pop(key, None)
                else:
                    state["data"][key] = old
                state["revs"][key] = cur; state["rev"] -= 1
                return self.send_obj(507, {"error": "저장하지 못했습니다 (%s)" % e})
            return self.send_obj(200, {"rev": cur + 1})


def backup_loop():
    while True:
        try:
            daily_backup()
        except Exception as e:
            print("백업 실패 :", e)
        time.sleep(600)                              # 10분마다 확인 (하루 한 번만 만듦)


# ====================== 3장 : 백업 · 되돌리기 · 디스크 (v0.2.0) ======================
KEEP_SPECIAL = 20                                   # 큰 작업 전 백업 20개까지
BACKUP_NAME = re.compile(r"^(data-\d{4}-\d{2}-\d{2}|special-\d{8}-\d{6}-\d{3}-[a-z]+)\.json\.gz$")
SPECIAL_WHY = {"manual": "직접 백업", "restore": "되돌리기 직전"}


def load_safe():
    """켤 때 : 남은 임시 파일 정리 · data.json 이 깨져 있으면 옆으로 옮겨 두고 빈 상태로 (백업에서 되돌리면 됨)"""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    for x in os.listdir(DATA_DIR):
        if x.endswith(".tmp"):
            try:
                os.remove(os.path.join(DATA_DIR, x))
            except OSError:
                pass
    try:
        load()
    except (ValueError, UnicodeDecodeError) as e:
        bad = DATA_FILE + ".broken-" + time.strftime("%Y%m%d-%H%M%S")
        os.replace(DATA_FILE, bad)
        print("!! data.json 이 깨져 있어 %s 로 옮겼습니다 (%s) — 서버 PC 화면의 '백업 · 되돌리기' 에서 되돌려 주세요" % (os.path.basename(bad), e))


def is_local(ip):
    """서버 PC 자신인지 (로그인이 생기기 전까지 관리 기능은 여기서만)"""
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
        if a.version == 6 and a.ipv4_mapped:
            a = a.ipv4_mapped
        return a.is_loopback
    except ValueError:
        return False


def special_backup(why):
    """큰 작업 (되돌리기 · 한꺼번에 올리기 · 합치기) 전 백업 — LOCK 을 잡은 채로 부름. 만든 파일 이름을 돌려줌"""
    t = time.time()
    name = "special-%s-%03d-%s.json.gz" % (time.strftime("%Y%m%d-%H%M%S", time.localtime(t)), int(t * 1000) % 1000, why)
    raw = json.dumps(state, ensure_ascii=False).encode("utf-8")
    write_atomic(os.path.join(BACKUP_DIR, name), gzip.compress(raw, 6))
    old = sorted(x for x in os.listdir(BACKUP_DIR) if x.startswith("special-"))
    for x in old[:max(0, len(old) - KEEP_SPECIAL)]:
        os.remove(os.path.join(BACKUP_DIR, x))
    return name


def backup_list():
    out = []
    for x in os.listdir(BACKUP_DIR):
        if not BACKUP_NAME.match(x):
            continue
        st = os.stat(os.path.join(BACKUP_DIR, x))
        kind = "daily" if x.startswith("data-") else "special"
        why = "매일 백업" if kind == "daily" else SPECIAL_WHY.get(x.split("-")[-1].split(".")[0], "큰 작업 전")
        out.append({"name": x, "kind": kind, "why": why, "size": st.st_size,
                    "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)), "t": st.st_mtime})
    out.sort(key=lambda o: -o["t"])
    return out


def read_backup(name):
    if not BACKUP_NAME.match(name or ""):
        raise ValueError("백업 이름이 올바르지 않습니다")
    with open(os.path.join(BACKUP_DIR, name), "rb") as f:
        o = json.loads(gzip.decompress(f.read()).decode("utf-8"))
    if not isinstance(o.get("data"), dict):
        raise ValueError("백업 파일 모양이 올바르지 않습니다")
    return o


def _label(r):
    if isinstance(r, dict):
        for k in ("name", "title", "id"):
            if r.get(k):
                return str(r[k])[:60]
    return json.dumps(r, ensure_ascii=False)[:60]


def diff_preview(cur, bak):
    """되돌리면 무엇이 바뀌는지 — 항목마다 : 다시 생김 · 없어짐 · 바뀜 (줄에 _id 가 있으면 줄 단위로)"""
    out = []
    for key in sorted(set(cur) | set(bak)):
        a, b = cur.get(key), bak.get(key)
        if a == b:
            continue
        e = {"key": key, "back": [], "gone": [], "changed": [], "note": ""}
        try:
            la = json.loads(a) if a is not None else []
            lb = json.loads(b) if b is not None else []
        except ValueError:
            la = lb = None
        if isinstance(la, list) and isinstance(lb, list) and all(isinstance(r, dict) and "_id" in r for r in la + lb):
            ma = {r["_id"]: r for r in la}; mb = {r["_id"]: r for r in lb}
            e["back"] = [_label(mb[i]) for i in mb if i not in ma]
            e["gone"] = [_label(ma[i]) for i in ma if i not in mb]
            e["changed"] = [_label(mb[i]) for i in mb if i in ma and ma[i] != mb[i]]
            e["count"] = [len(la), len(lb)]
        else:
            e["note"] = "항목 전체가 백업 때 값으로 바뀜" if b is not None else "항목이 없어짐 (백업 때는 없던 항목)"
        out.append(e)
    return out


def restore(name):
    """백업으로 되돌리기 — 직전 상태를 special-…-restore 로 한 번 더 백업. 판 번호는 모두 올려 다른 화면이 다시 받게"""
    bak = read_backup(name)
    with LOCK:
        before = special_backup("restore")
        old = (dict(state["data"]), dict(state["revs"]), state["rev"])
        for key in set(state["data"]) | set(bak["data"]):
            if state["data"].get(key) != bak["data"].get(key):
                state["revs"][key] = state["revs"].get(key, 0) + 1
        state["data"] = dict(bak["data"])
        state["rev"] += 1
        try:
            save_file()
        except OSError:
            state["data"], state["revs"], state["rev"] = dict(old[0]), dict(old[1]), old[2]
            raise
    return before


SIZE_CACHE = {"t": 0, "v": 0}


def data_size():
    """data 폴더 크기 — 1분에 한 번만 셈 (사진이 많아지면 셀 때마다 디스크가 바쁨)"""
    if time.time() - SIZE_CACHE["t"] > 60:
        n = 0
        for root, _, files in os.walk(DATA_DIR):
            for x in files:
                try:
                    n += os.path.getsize(os.path.join(root, x))
                except OSError:
                    pass
        SIZE_CACHE.update(t=time.time(), v=n)
    return SIZE_CACHE["v"]


def sys_info(local):
    du = shutil.disk_usage(DATA_DIR)
    pct = round(du.used * 100.0 / du.total, 1) if du.total else 0
    return {"data": data_size(), "free": du.free, "total": du.total, "pct": pct,
            "level": "red" if pct >= 95 else "yellow" if pct >= 85 else "ok", "local": local}


def extra_get(h, p):
    if p == "/api/sys":
        h.send_obj(200, sys_info(is_local(h.client_address[0]))); return True
    if not p.startswith("/api/backup"):
        return False
    if not need(h, "admin"):                          # 4장 : 관리자 로그인이 있어야 (v0.2.0 의 '서버 PC 에서만' 대신)
        return True
    if p == "/api/backup/list":
        h.send_obj(200, {"list": backup_list()}); return True
    if p.startswith("/api/backup/preview/"):
        try:
            bak = read_backup(p[len("/api/backup/preview/"):])
        except (OSError, ValueError) as e:
            h.send_obj(400, {"error": "백업을 읽지 못했습니다 (%s)" % e}); return True
        with LOCK:
            cur = dict(state["data"])
        h.send_obj(200, {"diff": diff_preview(cur, bak["data"])}); return True
    h.send_obj(404, {"error": "없는 주소"}); return True


def _do_POST(self):
    if not self.guard():
        return
    p = urlparse(self.path).path
    if not p.startswith("/api/backup/"):
        return self.send_obj(404, {"error": "없는 주소"})
    who = need(self, "admin")                         # 4장 : 관리자 로그인이 있어야
    if not who:
        return
    try:
        b = self.body()
    except Exception:
        return self.send_obj(400, {"error": "보낸 값이 올바르지 않습니다"})
    if p == "/api/backup/now":
        try:
            with LOCK:
                name = special_backup("manual")
        except OSError as e:
            return self.send_obj(507, {"error": "백업하지 못했습니다 (%s)" % e})
        audit(who, "지금 백업")
        return self.send_obj(200, {"name": name})
    if p == "/api/backup/restore":
        try:
            before = restore(str(b.get("name", "")))
        except ValueError as e:
            return self.send_obj(400, {"error": str(e)})
        except OSError as e:
            return self.send_obj(507, {"error": "되돌리지 못했습니다 — 지금 자료는 그대로입니다 (%s)" % e})
        print("되돌리기 :", b.get("name"), "(직전 상태 백업 :", before, ")")
        audit(who, "백업으로 되돌리기 : %s" % b.get("name"))
        return self.send_obj(200, {"before": before, "rev": state["rev"]})
    return self.send_obj(404, {"error": "없는 주소"})


H.do_POST = _do_POST


# ====================== 4장 : 로그인 · 권한 (v0.3.0) ======================
import hashlib, hmac, getpass

USERS_FILE = os.path.join(DATA_DIR, "users.json")   # 계정 · 로그인 (비밀번호 · 토큰은 해시만) — 화면에 그대로 보내지 않음
AUDIT_FILE = os.path.join(DATA_DIR, "audit.json")   # 감사 기록 : 누가 · 언제 · 무엇을 (비밀 값은 안 남김)
SESSION_SEC = 12 * 3600                             # 로그인 유지 12시간
FAIL_MAX, FAIL_LOCK_SEC = 5, 60                     # 5번 틀리면 1분 잠금
KEEP_AUDIT = 1000
ROLES = {"super": 3, "admin": 2, "editor": 1}       # 조회는 로그인 없이
ROLE_KO = {"super": "총괄 관리자", "admin": "관리자", "editor": "편집자"}
STATUS_KO = {"pending": "승인 대기", "active": "사용 중", "blocked": "막힘"}
ID_RE = re.compile(r"^[A-Za-z0-9_.-]{3,30}$")
U = {"users": {}, "sessions": {}}                   # users : 아이디(소문자) → 계정 · sessions : 토큰 해시 → {u, exp}
ULOCK = threading.RLock()
FAILS = {}                                          # 아이디 → [틀린 횟수, 잠금 풀리는 때]
AUDIT_LOCK = threading.Lock()
DUMMY = {"salt": "00" * 16, "hash": "00" * 32}       # 없는 아이디도 같은 시간 걸리게


def pw_make(pw):
    salt = secrets.token_bytes(16)
    return {"salt": salt.hex(), "hash": hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32).hex()}


def pw_check(pw, rec):
    try:
        h = hashlib.scrypt(pw.encode("utf-8"), salt=bytes.fromhex(rec["salt"]), n=16384, r=8, p=1, dklen=32).hex()
    except (ValueError, KeyError, TypeError):
        return False
    return hmac.compare_digest(h, rec["hash"])


def tok_hash(t):
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


def norm_ip(ip):
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
        return str(a.ipv4_mapped) if a.version == 6 and a.ipv4_mapped else str(a)
    except ValueError:
        return ip


def users_load():
    if os.path.exists(USERS_FILE):
        with open(USERS_FILE, "rb") as f:
            o = json.loads(f.read().decode("utf-8"))
        U.update(users=o.get("users", {}), sessions=o.get("sessions", {}))


def users_save():
    """ULOCK 을 잡은 채로 부름 · 끝난 로그인은 지움"""
    now = time.time()
    U["sessions"] = {k: v for k, v in U["sessions"].items() if v.get("exp", 0) > now}
    write_atomic(USERS_FILE, json.dumps(U, ensure_ascii=False).encode("utf-8"))


def who_str(u):
    return "%s(%s)" % (u.get("name") or u["id"], u["id"]) if isinstance(u, dict) else str(u)


def audit(u, what):
    e = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "who": who_str(u) if u else "-", "what": what}
    with AUDIT_LOCK:
        try:
            with open(AUDIT_FILE, "rb") as f:
                lst = json.loads(f.read().decode("utf-8"))
        except (OSError, ValueError):
            lst = []
        lst.append(e)
        try:
            write_atomic(AUDIT_FILE, json.dumps(lst[-KEEP_AUDIT:], ensure_ascii=False).encode("utf-8"))
        except OSError as ex:
            print("감사 기록 실패 :", ex)


def kill_sessions(uid):
    U["sessions"] = {k: v for k, v in U["sessions"].items() if v.get("u") != uid}


def current_user(h):
    a = h.headers.get("Authorization") or ""
    if not a.startswith("Bearer "):
        return None
    with ULOCK:
        s = U["sessions"].get(tok_hash(a[7:].strip()))
        if not s or s.get("exp", 0) < time.time():
            return None
        u = U["users"].get(s["u"])
        if not u or u.get("status") != "active":
            return None
        ip = norm_ip(h.client_address[0])
        if u.get("ip") and u["ip"] != ip:                    # IP 고정
            return None
        if u["role"] == "super" and not is_local(ip):        # 총괄 관리자는 서버 PC 에서만
            return None
        return dict(u)


def need(h, level):
    """요청마다 역할 확인 — 없으면 401 · 모자라면 403 을 보내고 None"""
    u = current_user(h)
    if not u:
        h.send_obj(401, {"error": "로그인해 주세요"}); return None
    if ROLES.get(u["role"], 0) < ROLES[level]:
        h.send_obj(403, {"error": "권한이 없습니다 (%s 이상)" % ROLE_KO[level]}); return None
    return u


def pub_user(u, full=False):
    o = {"id": u["id"], "name": u.get("name", ""), "role": u.get("role", ""), "status": u.get("status", ""),
         "mustChange": bool(u.get("must_change"))}
    if full:
        o.update(created=u.get("created", ""), last=u.get("last_login", ""), ip=u.get("ip") or "", hasLastIp=bool(u.get("last_ip")))
    return o


def set_super(uid, name, pw):
    """검은 창에서 : 총괄 관리자 만들기 (이미 있으면 그 비밀번호를 새로)"""
    with ULOCK:
        for u in U["users"].values():
            if u["role"] == "super":
                u.update(pw=pw_make(pw), status="active", must_change=False); kill_sessions(u["id"]); users_save()
                return u
        u = {"id": uid, "name": name, "role": "super", "status": "active", "pw": pw_make(pw), "created": time.strftime("%Y-%m-%d %H:%M")}
        U["users"][uid.lower()] = u; users_save()
        return u


def make_super_cli():
    sup = [u for u in U["users"].values() if u["role"] == "super"]
    if sup:
        print("총괄 관리자 '%s' 의 비밀번호를 새로 정합니다." % sup[0]["id"]); uid, name = sup[0]["id"], sup[0].get("name", "")
    else:
        print("총괄 관리자를 만듭니다 (이 계정은 서버 PC 에서만 로그인됩니다).")
        while True:
            uid = input("아이디 (영문 · 숫자 · _ . - 3~30자) : ").strip()
            if ID_RE.match(uid):
                break
            print("  아이디가 올바르지 않습니다")
        name = input("표시 이름 (예 : 총괄) : ").strip()[:30] or uid
    while True:
        p1 = getpass.getpass("비밀번호 (8자 이상 · 화면에 안 보임) : "); p2 = getpass.getpass("한 번 더 : ")
        if len(p1) < 8:
            print("  8자 이상으로 해 주세요"); continue
        if p1 != p2:
            print("  두 번 넣은 비밀번호가 다릅니다"); continue
        break
    u = set_super(uid, name, p1)
    audit(u, "총괄 관리자 비밀번호 정함 (서버 검은 창)")
    print("총괄 관리자 '%s' 준비됨 — 서버 PC 브라우저 (http://127.0.0.1:%d) 에서 로그인하세요." % (u["id"], PORT))


def users_daily_backup():
    name = os.path.join(BACKUP_DIR, "users-%s.json.gz" % time.strftime("%Y-%m-%d"))
    if os.path.exists(USERS_FILE) and not os.path.exists(name):
        with open(USERS_FILE, "rb") as f:
            write_atomic(name, gzip.compress(f.read(), 6))
        old = sorted(x for x in os.listdir(BACKUP_DIR) if x.startswith("users-"))
        for x in old[:max(0, len(old) - KEEP_BACKUPS)]:
            os.remove(os.path.join(BACKUP_DIR, x))


_daily_backup3 = daily_backup


def daily_backup():                                 # 3장 매일 백업 + 계정 파일도
    _daily_backup3(); users_daily_backup()


# ---------- 요청 처리 ----------
def api_login(h, b):
    uid = str(b.get("id", "")).strip(); pw = str(b.get("pw", "")); key = uid.lower(); now = time.time()
    with ULOCK:
        f = FAILS.get(key)
        if f and f[1] > now:
            return h.send_obj(429, {"error": "%d번 틀려 잠겼습니다 — %d초 뒤 다시" % (FAIL_MAX, int(f[1] - now) + 1)})
        u = U["users"].get(key)
    ok = pw_check(pw, u["pw"] if u else DUMMY) and u is not None   # scrypt 는 잠금 밖에서 (느림)
    with ULOCK:
        if not ok:
            f = FAILS.setdefault(key, [0, 0]); f[0] += 1
            if f[0] >= FAIL_MAX:
                f[0], f[1] = 0, now + FAIL_LOCK_SEC
                audit(None, "로그인 %d번 틀림 → 1분 잠금 : %s" % (FAIL_MAX, uid[:30]))
                return h.send_obj(429, {"error": "%d번 틀려 1분 동안 잠겼습니다" % FAIL_MAX})
            return h.send_obj(401, {"error": "아이디 또는 비밀번호가 틀렸습니다 (%d번 남음)" % (FAIL_MAX - f[0])})
        FAILS.pop(key, None)
        u = U["users"][key]; ip = norm_ip(h.client_address[0])
        if u["status"] == "pending":
            return h.send_obj(403, {"error": "승인 대기 중입니다 — 관리자 승인 뒤 쓸 수 있습니다"})
        if u["status"] != "active":
            return h.send_obj(403, {"error": "막힌 계정입니다 — 관리자에게 문의해 주세요"})
        if u["role"] == "super" and not is_local(ip):
            return h.send_obj(403, {"error": "총괄 관리자는 서버 PC 에서만 로그인할 수 있습니다"})
        if u.get("ip") and u["ip"] != ip:
            return h.send_obj(403, {"error": "이 계정은 정해진 PC 에서만 로그인할 수 있습니다 (IP 고정)"})
        t = secrets.token_hex(24)
        U["sessions"][tok_hash(t)] = {"u": key, "exp": now + SESSION_SEC}
        u["last_login"] = time.strftime("%Y-%m-%d %H:%M"); u["last_ip"] = ip
        try:
            users_save()
        except OSError as e:
            return h.send_obj(507, {"error": "저장하지 못했습니다 (%s)" % e})
        return h.send_obj(200, {"token": t, "user": pub_user(u)})


def api_signup(h, b):
    uid = str(b.get("id", "")).strip(); name = str(b.get("name", "")).strip()[:30]; pw = str(b.get("pw", ""))
    if not ID_RE.match(uid):
        return h.send_obj(400, {"error": "아이디는 영문 · 숫자 · _ . - 3~30자입니다"})
    if not name:
        return h.send_obj(400, {"error": "이름을 넣어 주세요"})
    if len(pw) < 8:
        return h.send_obj(400, {"error": "비밀번호는 8자 이상입니다"})
    rec = pw_make(pw)
    with ULOCK:
        if uid.lower() in U["users"]:
            return h.send_obj(409, {"error": "이미 있는 아이디입니다"})
        if sum(1 for u in U["users"].values() if u["status"] == "pending") >= 50:
            return h.send_obj(429, {"error": "승인 대기가 너무 많습니다 — 관리자에게 문의해 주세요"})
        u = {"id": uid, "name": name, "role": "editor", "status": "pending", "pw": rec, "created": time.strftime("%Y-%m-%d %H:%M")}
        U["users"][uid.lower()] = u
        try:
            users_save()
        except OSError as e:
            U["users"].pop(uid.lower(), None)
            return h.send_obj(507, {"error": "저장하지 못했습니다 (%s)" % e})
    audit(u, "회원가입 요청")
    return h.send_obj(200, {"ok": True})


def api_password(h, b):
    me = current_user(h)
    if not me:
        return h.send_obj(401, {"error": "로그인해 주세요"})
    old, new = str(b.get("old", "")), str(b.get("new", ""))
    if len(new) < 8:
        return h.send_obj(400, {"error": "새 비밀번호는 8자 이상입니다"})
    if new == old:
        return h.send_obj(400, {"error": "지금과 다른 비밀번호로 해 주세요"})
    with ULOCK:
        u = U["users"][me["id"].lower()]
        rec = u["pw"]
    if not pw_check(old, rec):
        return h.send_obj(403, {"error": "지금 비밀번호가 틀렸습니다"})
    nrec = pw_make(new)
    with ULOCK:
        mine = tok_hash((h.headers.get("Authorization") or "")[7:].strip())
        u["pw"] = nrec; u["must_change"] = False
        U["sessions"] = {k: v for k, v in U["sessions"].items() if v.get("u") != me["id"].lower() or k == mine}   # 다른 곳 로그인은 끊음
        users_save()
    audit(me, "비밀번호 바꿈")
    return h.send_obj(200, {"ok": True})


def api_user_action(h, uid, act, b):
    me = need(h, "admin")
    if not me:
        return
    key = uid.lower()
    with ULOCK:
        u = U["users"].get(key)
        if not u:
            return h.send_obj(404, {"error": "없는 계정입니다"})
        if key == me["id"].lower():
            return h.send_obj(400, {"error": "자기 계정은 여기서 바꿀 수 없습니다"})
        if u["role"] == "super":
            return h.send_obj(403, {"error": "총괄 관리자 계정은 바꿀 수 없습니다"})
        is_super = me["role"] == "super"
        if u["role"] == "admin" and u["status"] != "pending" and not is_super:
            return h.send_obj(403, {"error": "관리자 계정은 총괄 관리자만 바꿀 수 있습니다"})
        role = str(b.get("role", "editor"))
        if act in ("approve", "role"):
            if role not in ("editor", "admin"):
                return h.send_obj(400, {"error": "역할이 올바르지 않습니다"})
            if role == "admin" and not is_super:
                return h.send_obj(403, {"error": "관리자 권한은 총괄 관리자만 줄 수 있습니다"})
        temp = None
        if act == "approve":
            if u["status"] != "pending":
                return h.send_obj(400, {"error": "승인 대기 계정이 아닙니다"})
            u.update(status="active", role=role); what = "계정 승인 %s → %s" % (who_str(u), ROLE_KO[role])
        elif act == "reject":
            if u["status"] != "pending":
                return h.send_obj(400, {"error": "승인 대기 계정이 아닙니다"})
            U["users"].pop(key); what = "가입 거절 %s" % who_str(u)
        elif act == "role":
            if u["status"] != "active":
                return h.send_obj(400, {"error": "사용 중인 계정만 역할을 바꿀 수 있습니다"})
            u["role"] = role; kill_sessions(key); what = "역할 바꿈 %s → %s" % (who_str(u), ROLE_KO[role])
        elif act == "block":
            u["status"] = "blocked"; kill_sessions(key); what = "계정 막음 %s" % who_str(u)
        elif act == "unblock":
            if u["status"] != "blocked":
                return h.send_obj(400, {"error": "막힌 계정이 아닙니다"})
            u["status"] = "active"; what = "막기 풂 %s" % who_str(u)
        elif act == "reset":
            temp = secrets.token_urlsafe(9)
            u["pw"] = pw_make(temp); u["must_change"] = True; kill_sessions(key); FAILS.pop(key, None)
            what = "비밀번호 초기화 %s" % who_str(u)
        elif act == "iplock":
            if b.get("on"):
                if not u.get("last_ip"):
                    return h.send_obj(400, {"error": "아직 로그인한 적이 없어 PC 를 정할 수 없습니다"})
                u["ip"] = u["last_ip"]; kill_sessions(key); what = "IP 고정 켬 %s" % who_str(u)
            else:
                u.pop("ip", None); what = "IP 고정 끔 %s" % who_str(u)
        else:
            return h.send_obj(404, {"error": "없는 작업입니다"})
        try:
            users_save()
        except OSError as e:
            users_load()                                 # 파일에 있던 그대로 되돌림
            return h.send_obj(507, {"error": "저장하지 못했습니다 (%s)" % e})
    audit(me, what)                                      # 임시 비밀번호는 기록에 안 남김
    return h.send_obj(200, {"ok": True, "temp": temp} if temp else {"ok": True})


_extra_get3 = extra_get


def extra_get(h, p):                                # 3장 GET + 4장 GET
    if p == "/api/me":
        u = current_user(h)
        h.send_obj(200, {"user": pub_user(u) if u else None}); return True
    if p == "/api/users":
        me = need(h, "admin")
        if me:
            with ULOCK:
                lst = [pub_user(u, True) for u in U["users"].values()]
            order = {"pending": 0, "active": 1, "blocked": 2}
            lst.sort(key=lambda o: (order.get(o["status"], 3), -ROLES.get(o["role"], 0), o["id"].lower()))
            h.send_obj(200, {"list": lst, "me": me["role"]})
        return True
    if p == "/api/audit":
        if need(h, "admin"):
            try:
                with open(AUDIT_FILE, "rb") as f:
                    lst = json.loads(f.read().decode("utf-8"))
            except (OSError, ValueError):
                lst = []
            h.send_obj(200, {"list": lst[-200:][::-1]})
        return True
    return _extra_get3(h, p)


_do_PUT2 = H.do_PUT


def _do_PUT4(self):                                 # 저장은 편집자 이상만 (서버가 확인)
    if not self.guard():
        return
    if not need(self, "editor"):
        return
    return _do_PUT2(self)


H.do_PUT = _do_PUT4
_do_POST3 = H.do_POST


def _do_POST4(self):
    p = urlparse(self.path).path
    if p not in ("/api/login", "/api/logout", "/api/signup", "/api/password") and not p.startswith("/api/users/"):
        return _do_POST3(self)
    if not self.guard():
        return
    try:
        b = self.body()
        if not isinstance(b, dict):
            raise ValueError
    except Exception:
        return self.send_obj(400, {"error": "보낸 값이 올바르지 않습니다"})
    if p == "/api/login":
        return api_login(self, b)
    if p == "/api/signup":
        return api_signup(self, b)
    if p == "/api/password":
        return api_password(self, b)
    if p == "/api/logout":
        a = self.headers.get("Authorization") or ""
        with ULOCK:
            if U["sessions"].pop(tok_hash(a[7:].strip()), None):
                users_save()
        return self.send_obj(200, {"ok": True})
    parts = p.split("/")                             # /api/users/<아이디>/<작업>
    if len(parts) != 5 or not ID_RE.match(parts[3]):
        return self.send_obj(404, {"error": "없는 주소"})
    return api_user_action(self, parts[3], parts[4], b)


H.do_POST = _do_POST4


def main():
    load_safe()
    users_load()
    if "--admin" in sys.argv or (not any(u["role"] == "super" for u in U["users"].values()) and sys.stdin and sys.stdin.isatty()):
        make_super_cli()
    elif not any(u["role"] == "super" for u in U["users"].values()):
        print("!! 총괄 관리자가 아직 없습니다 — 검은 창에서 python server.py --admin 으로 만들어 주세요 (그 전에는 보기만 됨)")
    threading.Thread(target=backup_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    srv.daemon_threads = True
    try:
        ips = sorted({a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)})
    except OSError:
        ips = []
    print("전력파트 서버 v%s 켜짐 — 이 PC : http://127.0.0.1:%d · 다른 PC : %s" % (APP_VER, PORT, " · ".join("http://%s:%d" % (i, PORT) for i in ips)))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
