import base64, hashlib, hmac, json, os, socket, struct
from contextlib import contextmanager
from urllib.parse import parse_qs, unquote, urlparse

class PGError(Exception):
    def __init__(self, code: str, message: str, detail: str = ""): super().__init__(f"{code}: {message}"); self.code, self.message, self.detail = code, message, detail

_pack = lambda t, b: t + struct.pack("!I", len(b) + 4) + b

def _dec(v: bytes | None, oid: int):
    if v is None: return None
    s = v.decode("utf-8")
    if oid == 16: return s == "t"
    if oid in (20, 21, 23): return int(s)
    if oid in (700, 701, 1700): return float(s)
    return json.loads(s) if oid in (114, 3802) else s

def _enc(p) -> bytes:
    if p is None: return struct.pack("!i", -1)
    b = (b"true" if p else b"false") if isinstance(p, bool) else (json.dumps(p, ensure_ascii=False) if isinstance(p, (dict, list)) else str(p)).encode("utf-8")
    return struct.pack("!i", len(b)) + b

class PGConn:
    def __init__(self, dsn: str):
        u, qs = urlparse(dsn), parse_qs(urlparse(dsn).query)
        user, pw, db, port, sd = unquote(u.username or "postgres"), unquote(u.password or ""), unquote((u.path or "/postgres").lstrip("/") or "postgres"), u.port or 5432, qs.get("host", [None])[0]
        if sd and sd.startswith("/"):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); self.sock.connect(os.path.join(sd, f".s.PGSQL.{port}"))
        else: self.sock = socket.create_connection((u.hostname or "127.0.0.1", port), timeout=15)
        self.sock.settimeout(60); self._startup(user, pw, db)

    def _recv(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            ch = self.sock.recv(n - len(buf))
            if not ch: raise PGError("08006", "unexpected EOF")
            buf.extend(ch)
        return bytes(buf)

    def _msg(self) -> tuple[bytes, bytes]: t = self._recv(1); return t, self._recv(struct.unpack("!I", self._recv(4))[0] - 4)
    def _err(self, b: bytes) -> PGError: f = {chr(p[0]): p[1:].decode("utf-8", "replace") for p in b.split(b"\x00") if p}; return PGError(f.get("C", "XX000"), f.get("M", "postgres error"), f.get("D", ""))

    def _startup(self, user: str, pw: str, db: str):
        kv = f"user\x00{user}\x00database\x00{db}\x00client_encoding\x00UTF8\x00\x00".encode()
        self.sock.sendall(struct.pack("!II", len(kv) + 8, 196608) + kv)
        cb, sc = f"n=,r={base64.b64encode(os.urandom(18)).decode()}", {}
        while True:
            t, b = self._msg()
            if t == b"R":
                (code,) = struct.unpack("!I", b[:4])
                if code == 3: self.sock.sendall(_pack(b"p", pw.encode() + b"\x00"))
                elif code == 5: self.sock.sendall(_pack(b"p", ("md5" + hashlib.md5(hashlib.md5(pw.encode() + user.encode()).hexdigest().encode() + b[4:8]).hexdigest()).encode() + b"\x00"))
                elif code == 10: init = f"n,,{cb}".encode(); self.sock.sendall(_pack(b"p", b"SCRAM-SHA-256\x00" + struct.pack("!i", len(init)) + init))
                elif code == 11:
                    sf = b[4:].decode(); ks = dict(p.split("=", 1) for p in sf.split(","))
                    spw = hashlib.pbkdf2_hmac("sha256", pw.encode(), base64.b64decode(ks["s"]), int(ks["i"]))
                    ck, sk, cnp = hmac.new(spw, b"Client Key", "sha256").digest(), hmac.new(spw, b"Server Key", "sha256").digest(), f"c=biws,r={ks['r']}"
                    am = f"{cb},{sf},{cnp}".encode()
                    proof = base64.b64encode(bytes(x ^ y for x, y in zip(ck, hmac.new(hashlib.sha256(ck).digest(), am, "sha256").digest()))).decode()
                    sc["v"] = base64.b64encode(hmac.new(sk, am, "sha256").digest()).decode(); self.sock.sendall(_pack(b"p", f"{cnp},p={proof}".encode()))
                elif code == 12 and dict(p.split("=", 1) for p in b[4:].decode().split(",")).get("v") != sc.get("v"): raise PGError("28P01", "SCRAM mismatch")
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
                for i in range(n):
                    (ln,) = struct.unpack("!i", b[pos:pos + 4]); pos += 4
                    row.append(None if ln == -1 else _dec(b[pos:pos + ln], oids[i]))
                    if ln > 0: pos += ln
                rows.append(tuple(row))
            elif t == b"E" and err is None: err = self._err(b)
            elif t == b"Z":
                if err: raise err
                return rows

    def exec_script(self, sql: str): self.sock.sendall(_pack(b"Q", sql.encode("utf-8") + b"\x00")); self._drain()
    def query(self, sql: str, params: list | None = None) -> list[tuple]:
        if not params: self.sock.sendall(_pack(b"Q", sql.encode("utf-8") + b"\x00")); return self._drain()
        pm = _pack(b"P", b"\x00" + sql.encode("utf-8") + b"\x00\x00\x00")
        bm = _pack(b"B", b"\x00\x00\x00\x00" + struct.pack("!H", len(params)) + b"".join(_enc(x) for x in params) + b"\x00\x00")
        self.sock.sendall(pm + bm + _pack(b"D", b"P\x00") + _pack(b"E", b"\x00\x00\x00\x00\x00") + _pack(b"S", b"")); return self._drain()
    def execute(self, sql: str, params: list | None = None): self.query(sql, params)
    def one(self, sql: str, params: list | None = None): r = self.query(sql, params); return r[0] if r else None

    @contextmanager
    def tx(self):
        self.execute("BEGIN")
        in_commit = False
        try:
            yield self
            in_commit = True
            self.execute("COMMIT")
        except BaseException:
            if not in_commit:
                try: self.execute("ROLLBACK")
                except Exception: pass
            raise

    def close(self):
        try: self.sock.sendall(_pack(b"X", b""))
        except Exception: pass
        self.sock.close()
    def __enter__(self): return self
    def __exit__(self, *_): self.close()

connect = PGConn
