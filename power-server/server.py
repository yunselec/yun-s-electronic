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
"""
import os, sys, re, json, gzip, time, shutil, threading, secrets, ipaddress, socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

APP_VER = "0.2.0"                                   # 버전 — 고칠 때마다 올림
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
    if not is_local(h.client_address[0]):
        h.send_obj(403, {"error": "백업 · 되돌리기는 서버 PC 에서만 쓸 수 있습니다"}); return True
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
    if not is_local(self.client_address[0]):
        return self.send_obj(403, {"error": "백업 · 되돌리기는 서버 PC 에서만 쓸 수 있습니다"})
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
        return self.send_obj(200, {"name": name})
    if p == "/api/backup/restore":
        try:
            before = restore(str(b.get("name", "")))
        except ValueError as e:
            return self.send_obj(400, {"error": str(e)})
        except OSError as e:
            return self.send_obj(507, {"error": "되돌리지 못했습니다 — 지금 자료는 그대로입니다 (%s)" % e})
        print("되돌리기 :", b.get("name"), "(직전 상태 백업 :", before, ")")
        return self.send_obj(200, {"before": before, "rev": state["rev"]})
    return self.send_obj(404, {"error": "없는 주소"})


H.do_POST = _do_POST


def main():
    load_safe()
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
