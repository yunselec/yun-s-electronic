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
"""
import os, sys, json, gzip, time, threading, secrets, ipaddress, socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

APP_VER = "0.1.0"                                   # 버전 — 고칠 때마다 올림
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


def main():
    load()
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
