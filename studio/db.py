import base64, hashlib, hmac, json, os, socket, struct, time
from contextlib import contextmanager
from urllib.parse import parse_qs, unquote, urlparse
class PGError(Exception):
    def __init__(self, code: str, message: str): super().__init__(f"{code}: {message}"); self.code, self.message = code, message
_pack = lambda t, b: t + struct.pack("!I", len(b) + 4) + b
def _dec(v: bytes | None, oid: int):
    if v is None: return None
    s = v.decode("utf-8")
    return (s == "t") if oid == 16 else int(s) if oid in (20, 21, 23) else float(s) if oid in (700, 701, 1700) else json.loads(s) if oid in (114, 3802) else s
_enc = lambda p: struct.pack("!i", -1) if p is None else (struct.pack("!i", len(b)) + b if (b := (b"true" if p else b"false") if isinstance(p, bool) else (json.dumps(p, ensure_ascii=False) if isinstance(p, (dict, list)) else str(p)).encode("utf-8")) is not None else b"")
_RFQ = (b"Z\x00\x00\x00\x05I", b"Z\x00\x00\x00\x05T", b"Z\x00\x00\x00\x05E")
_ALLOWED_HOSTS = {"localhost", "127.0.0.1", "::1"}
def _validate_dsn(dsn: str) -> tuple[str, str, str, int, str | None, str | None]:
    if not dsn.startswith(("postgres://", "postgresql://")):
        raise ValueError("DATABASE_URL은 postgres:// 또는 postgresql://로 시작해야 합니다")
    u = urlparse(dsn)
    qs = parse_qs(u.query, keep_blank_values=True)
    extra = [k for k in qs if k != "host"]
    if extra: raise ValueError(f"DATABASE_URL에는 host 외의 쿼리 매개변수를 쓸 수 없습니다: {', '.join(extra)}")
    user, pw, db, port = unquote(u.username or "postgres"), unquote(u.password or ""), unquote((u.path or "/postgres").lstrip("/") or "postgres"), u.port or 5432
    hn = u.hostname
    if hn is not None and hn.lower() not in _ALLOWED_HOSTS: raise ValueError(f"허용되지 않는 데이터베이스 호스트입니다: {hn}")
    host_vals = qs.get("host")
    if host_vals is not None:
        if len(host_vals) != 1 or not (sd := host_vals[0]): raise ValueError("DATABASE_URL의 host 매개변수가 올바르지 않습니다")
        if sd.startswith("/"): return user, pw, db, port, os.path.join(sd, f".s.PGSQL.{port}"), None
        if sd.lower() in _ALLOWED_HOSTS: return user, pw, db, port, None, sd
        raise ValueError(f"허용되지 않는 데이터베이스 호스트입니다: {sd}")
    return user, pw, db, port, None, hn or "127.0.0.1"
class PGConn:
    def __init__(self, dsn: str):
        user, pw, db, port, unix_path, tcp_host = _validate_dsn(dsn)
        self._unix_path = unix_path
        self._tcp_addr = None if self._unix_path else (tcp_host, port)
        self._pid, self._key, self._busy, self.notices = 0, 0, False, []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) if self._unix_path else socket.create_connection(self._tcp_addr, timeout=15)
        if self._unix_path: self.sock.connect(self._unix_path)
        self.sock.settimeout(int(os.environ.get("STUDIO_DB_TIMEOUT", "300"))); self._startup(user, pw, db)
        try: self.execute("SET client_connection_check_interval = '1s'")
        except (PGError, OSError): pass
    def _recv(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            if not (ch := self.sock.recv(n - len(buf))): raise PGError("08006", "unexpected EOF")
            buf.extend(ch)
        return bytes(buf)
    def _msg(self): t = self._recv(1); return t, self._recv(struct.unpack("!I", self._recv(4))[0] - 4)
    def _err(self, b: bytes): f = {chr(p[0]): p[1:].decode("utf-8", "replace") for p in b.split(b"\x00") if p}; return PGError(f.get("C", "XX000"), f.get("M", "postgres error"))
    def _startup(self, user: str, pw: str, db: str):
        kv = f"user\x00{user}\x00database\x00{db}\x00client_encoding\x00UTF8\x00\x00".encode(); self.sock.sendall(struct.pack("!II", len(kv) + 8, 196608) + kv); cb, sc = f"n=,r={base64.b64encode(os.urandom(18)).decode()}", {}
        while True:
            t, b = self._msg()
            if t == b"R":
                (code,) = struct.unpack("!I", b[:4])
                if code == 3: self.sock.sendall(_pack(b"p", pw.encode() + b"\x00"))
                elif code == 5: self.sock.sendall(_pack(b"p", ("md5" + hashlib.md5(hashlib.md5(pw.encode() + user.encode()).hexdigest().encode() + b[4:8]).hexdigest()).encode() + b"\x00"))
                elif code == 10: init = f"n,,{cb}".encode(); self.sock.sendall(_pack(b"p", b"SCRAM-SHA-256\x00" + struct.pack("!i", len(init)) + init))
                elif code == 11:
                    sf = b[4:].decode(); ks = dict(p.split("=", 1) for p in sf.split(",")); spw = hashlib.pbkdf2_hmac("sha256", pw.encode(), base64.b64decode(ks["s"]), int(ks["i"]))
                    ck, sk, cnp = hmac.new(spw, b"Client Key", "sha256").digest(), hmac.new(spw, b"Server Key", "sha256").digest(), f"c=biws,r={ks['r']}"; am = f"{cb},{sf},{cnp}".encode()
                    proof = base64.b64encode(bytes(x ^ y for x, y in zip(ck, hmac.new(hashlib.sha256(ck).digest(), am, "sha256").digest()))).decode()
                    sc["v"] = base64.b64encode(hmac.new(sk, am, "sha256").digest()).decode(); self.sock.sendall(_pack(b"p", f"{cnp},p={proof}".encode()))
                elif code == 12 and dict(p.split("=", 1) for p in b[4:].decode().split(",")).get("v") != sc.get("v"): raise PGError("28P01", "SCRAM mismatch")
            elif t == b"K" and len(b) >= 8: self._pid, self._key = struct.unpack("!II", b[:8])
            elif t == b"E": raise self._err(b)
            elif t == b"Z": return
    def _drain(self) -> list[tuple]:
        oids, rows, err = [], [], None
        while True:
            t, b = self._msg()
            if t == b"T":
                (n,), pos, oids = struct.unpack("!H", b[:2]), 2, []
                for _ in range(n): end = b.index(b"\x00", pos); oids.append(struct.unpack("!I", b[end + 7:end + 11])[0]); pos = end + 19
            elif t == b"D":
                (n,), pos, row = struct.unpack("!H", b[:2]), 2, []
                for i in range(n): (ln,) = struct.unpack("!i", b[pos:pos + 4]); pos += 4; row.append(None if ln == -1 else _dec(b[pos:pos + ln], oids[i])); pos += max(0, ln)
                rows.append(tuple(row))
            elif t == b"N": self.notices.append({chr(p[0]): p[1:].decode("utf-8", "replace") for p in b.split(b"\x00") if p})
            elif t == b"E" and err is None: err = self._err(b)
            elif t == b"Z":
                self._busy = False
                if err: raise err
                return rows
    def cancel(self):
        if not (self._pid and self._key): return
        cs = None
        try:
            if self._unix_path: cs = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); cs.settimeout(2.0); cs.connect(self._unix_path)
            else: cs = socket.create_connection(self._tcp_addr, timeout=2.0)
            cs.sendall(struct.pack("!IIII", 16, 80877102, self._pid, self._key))
        except OSError: pass
        finally:
            if cs is not None:
                try: cs.close()
                except OSError: pass
    def _cancel_and_drain(self):
        self.cancel()
        deadline, tail = time.monotonic() + 2.0, b""
        try:
            while time.monotonic() < deadline:
                self.sock.settimeout(max(0.05, min(0.5, deadline - time.monotonic())))
                ch = self.sock.recv(4096)
                if not ch: break
                tail = (tail + ch)[-16:]
                if any(tail.endswith(m) for m in _RFQ): break
        except OSError: pass
        finally: self._busy = False
    def exec_script(self, sql: str):
        self._busy, self.notices = True, []; self.sock.sendall(_pack(b"Q", sql.encode("utf-8") + b"\x00")); self._drain()
    def query(self, sql: str, params: list | None = None) -> list[tuple]:
        self._busy, self.notices = True, []
        if not params: self.sock.sendall(_pack(b"Q", sql.encode("utf-8") + b"\x00")); return self._drain()
        self.sock.sendall(_pack(b"P", b"\x00" + sql.encode("utf-8") + b"\x00\x00\x00") + _pack(b"B", b"\x00\x00\x00\x00" + struct.pack("!H", len(params)) + b"".join(_enc(x) for x in params) + b"\x00\x00") + _pack(b"D", b"P\x00") + _pack(b"E", b"\x00\x00\x00\x00\x00") + _pack(b"S", b"")); return self._drain()
    execute, one = lambda self, s, p=None: self.query(s, p), lambda self, s, p=None: (r[0] if (r := self.query(s, p)) else None)
    @contextmanager
    def tx(self):
        self.execute("BEGIN")
        try:
            yield self
            self.execute("COMMIT")
        except BaseException:
            if self._busy:
                self._cancel_and_drain()
                self.close()
            else:
                try:
                    self.execute("ROLLBACK")
                except BaseException:
                    self.close()
            raise
    def close(self):
        if self._busy: self._cancel_and_drain()
        try: self.sock.sendall(_pack(b"X", b""))
        except Exception: pass
        try: self.sock.close()
        except Exception: pass
    __enter__, __exit__ = lambda self: self, lambda self, *_: self.close()
connect = PGConn
