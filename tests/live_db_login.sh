#!/usr/bin/env bash
set -euo pipefail

# Live verification for H11 database login rules using throwaway containers and dirs.
# Never touches studio-pg or /var/lib/studio.

IMAGE="postgres@sha256:1b1eb5b6a5814539681da4115da7c68dba070af277f94e0a771b05d3b2ff4b3a"
MSG_RULES_REVERTED="데이터베이스 로그인 규칙을 바꾸지 못해 이전 규칙으로 되돌렸습니다"

if [ "$(id -u)" -ne 0 ]; then
    echo "Must run as root" >&2
    exit 1
fi
for cmd in docker git python3; do
    command -v "$cmd" >/dev/null 2>&1 || { echo "Missing command: $cmd" >&2; exit 1; }
done

REPO_ROOT="$(git rev-parse --show-toplevel)"
RAND="$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
C_NEW="studio-pg-test-new-${RAND}"
C_OLD="studio-pg-test-trust-${RAND}"
TMP="$(mktemp -d "/tmp/studio-db-login-${RAND}-XXXXXX")"

case "$C_NEW:$C_OLD" in
    *":studio-pg"|studio-pg:*)
        echo "Refusing to use studio-pg" >&2
        exit 1
        ;;
esac
case "$TMP" in
    /var/lib/studio|/var/lib/studio/*)
        echo "Refusing to use /var/lib/studio" >&2
        exit 1
        ;;
esac

cleanup() {
    docker rm -f -v "$C_NEW" >/dev/null 2>&1 || true
    docker rm -f -v "$C_OLD" >/dev/null 2>&1 || true
    rm -rf "$TMP"
}
trap cleanup EXIT

STUB_BIN="$TMP/stub_bin"
mkdir -p "$STUB_BIN"
REAL_PYTHON="$(command -v python3)"
REAL_GIT="$(command -v git)"

"$REAL_PYTHON" - "$STUB_BIN" "$REAL_PYTHON" "$REAL_GIT" <<'PY'
import os, sys
stub_bin, real_py, real_git = sys.argv[1], sys.argv[2], sys.argv[3]

py_stub = os.path.join(stub_bin, "python3")
with open(py_stub, "w", encoding="utf-8") as f:
    f.write(f"""#!{real_py}
import os, sys
args = sys.argv[1:]
if len(args) >= 3 and args[0] == "-m" and args[1] == "venv":
    vbin = os.path.join(args[2], "bin")
    os.makedirs(vbin, exist_ok=True)
    for name in ("python", "pip"):
        p = os.path.join(vbin, name)
        with open(p, "w", encoding="utf-8") as wf:
            wf.write("#!/usr/bin/env bash\\nexit 0\\n")
        os.chmod(p, 0o755)
    sys.exit(0)
os.execv({real_py!r}, [{real_py!r}, *args])
""")
os.chmod(py_stub, 0o755)

git_stub = os.path.join(stub_bin, "git")
with open(git_stub, "w", encoding="utf-8") as f:
    f.write(f"""#!{real_py}
import io, os, sys, tarfile
args = sys.argv[1:]
if "archive" in args:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        ti = tarfile.TarInfo("requirements.txt")
        ti.size = 0
        tf.addfile(ti, io.BytesIO(b""))
    sys.stdout.buffer.write(buf.getvalue())
    sys.stdout.buffer.flush()
    sys.exit(0)
os.execv({real_git!r}, [{real_git!r}, *args])
""")
os.chmod(git_stub, 0o755)

nice_stub = os.path.join(stub_bin, "nice")
with open(nice_stub, "w", encoding="utf-8") as f:
    f.write("#!/usr/bin/env bash\nexit 0\n")
os.chmod(nice_stub, 0o755)
PY

make_install_copy() {
    local dest="$1" container="$2" root_dir="$3" opt_dir="$4" bin_path="$5" pg_src="$6"
    local lock_file="${7:-$TMP/install.lock}"
    "$REAL_PYTHON" - "$REPO_ROOT/deploy/install" "$dest" "$container" "$root_dir" "$opt_dir" "$bin_path" "$pg_src" "$lock_file" <<'PY'
import os, sys
src_p, dst_p, cont, root, opt, bin_p, pg_src, lock_p = sys.argv[1:9]
txt = open(src_p, encoding="utf-8").read()
for old, new in (
    ('CONTAINER="studio-pg"', f'CONTAINER="{cont}"'),
    ('ROOT="/var/lib/studio"', f'ROOT="{root}"'),
    ('OPT="/opt/studio"', f'OPT="{opt}"'),
    ('BIN="/usr/local/bin/studio"', f'BIN="{bin_p}"'),
    ('PG_SRC="$REPO_ROOT/deploy/pg"', f'PG_SRC="{pg_src}"'),
    ('LOCK_FILE="/run/studio-install.lock"', f'LOCK_FILE="{lock_p}"'),
):
    assert txt.count(old) == 1, old
    txt = txt.replace(old, new, 1)
with open(dst_p, "w", encoding="utf-8") as f:
    f.write(txt)
os.chmod(dst_p, 0o755)
PY
}

assert_locked_state() {
    local container="$1" root_dir="$2" label="$3"
    local pg_dir="$root_dir/pg"

    cmp -s "$REPO_ROOT/deploy/pg/pg_hba.conf" "$pg_dir/pg_hba.conf" || { echo "FAIL [$label]: pg_hba.conf mismatch" >&2; exit 1; }
    cmp -s "$REPO_ROOT/deploy/pg/pg_ident.conf" "$pg_dir/pg_ident.conf" || { echo "FAIL [$label]: pg_ident.conf mismatch" >&2; exit 1; }
    [ "$(stat -c '%a' "$pg_dir/pg_hba.conf")" = "600" ] || { echo "FAIL [$label]: pg_hba.conf mode" >&2; exit 1; }
    [ "$(stat -c '%a' "$pg_dir/pg_ident.conf")" = "600" ] || { echo "FAIL [$label]: pg_ident.conf mode" >&2; exit 1; }
    local want_ug
    want_ug="$(stat -c '%u:%g' "$pg_dir")"
    [ "$(stat -c '%u:%g' "$pg_dir/pg_hba.conf")" = "$want_ug" ] || { echo "FAIL [$label]: pg_hba.conf owner" >&2; exit 1; }
    [ "$(stat -c '%u:%g' "$pg_dir/pg_ident.conf")" = "$want_ug" ] || { echo "FAIL [$label]: pg_ident.conf owner" >&2; exit 1; }

    # No leftover temp/backup files.
    if find "$pg_dir" -maxdepth 1 \( -name '.pg_hba.conf.*' -o -name '.pg_ident.conf.*' \) | grep -q .; then
        echo "FAIL [$label]: leftover temp/backup files in $pg_dir" >&2
        exit 1
    fi

    # No trust, host, or replication lines.
    if grep -E '\b(trust|host|replication)\b' "$pg_dir/pg_hba.conf" >/dev/null; then
        echo "FAIL [$label]: forbidden keyword in pg_hba.conf" >&2
        exit 1
    fi

    # Server view checks.
    local hba_json ident_json
    hba_json="$(docker exec -u root "$container" psql -X -q -t -A -w -v ON_ERROR_STOP=1 -h /var/run/postgresql -U studio -d studio -c "SELECT COALESCE(json_agg(json_build_object('type', type, 'database', database, 'user_name', user_name, 'address', address, 'netmask', netmask, 'auth_method', auth_method, 'options', options, 'error', error) ORDER BY rule_number), '[]'::json) FROM pg_hba_file_rules;")"
    ident_json="$(docker exec -u root "$container" psql -X -q -t -A -w -v ON_ERROR_STOP=1 -h /var/run/postgresql -U studio -d studio -c "SELECT COALESCE(json_agg(json_build_object('map_name', map_name, 'sys_name', sys_name, 'pg_username', pg_username, 'error', error) ORDER BY map_number), '[]'::json) FROM pg_ident_file_mappings;")"
    "$REAL_PYTHON" - "$hba_json" "$ident_json" "$label" <<'PY'
import json, sys
hba, ident, label = json.loads(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3]
assert all(r["error"] is None for r in hba), (label, hba)
assert all(r["error"] is None for r in ident), (label, ident)
want = [
    ("local", ["all"], ["studio"], None, None, "peer", ("map=studio_root",)),
    ("local", ["studio"], ["studio_app"], None, None, "scram-sha-256", ()),
]
got = [(r["type"], r["database"], r["user_name"], r["address"], r["netmask"], r["auth_method"], tuple(r["options"] or ())) for r in hba]
assert got == want, (label, got)
assert len(ident) == 1 and (ident[0]["map_name"], ident[0]["sys_name"], ident[0]["pg_username"]) == ("studio_root", "root", "studio"), (label, ident)
PY

    # Direct login checks from host via studio/db.py (plus container nobody check).
    PYTHONPATH="$REPO_ROOT" "$REAL_PYTHON" - "$root_dir/run" "$label" <<'PY'
import os, pwd, sys
from studio.db import PGConn, PGError
run_dir, label = sys.argv[1], sys.argv[2]

def check_role(role):
    dsn = f"postgres://{role}@/studio?host={run_dir}"
    try:
        with PGConn(dsn) as conn:
            return "OK", conn.one("SELECT 1"), ""
    except PGError as e:
        return "PGERR", e.code, e.message
    except PermissionError:
        return "ACCESS", "", ""

st, code, msg = check_role("postgres")
assert st == "PGERR" and code == "28000" and msg.startswith("no pg_hba.conf entry"), (label, "postgres", st, code, msg)

st, code, msg = check_role("studio_app")
assert st == "PGERR" and code == "28P01", (label, "studio_app", st, code, msg)

st, det, msg = check_role("studio")
assert st == "OK" and det == (1,), (label, "studio", st, det, msg)
PY
    local nobody_err="" nobody_rc=0
    set +e
    nobody_err="$(LC_ALL=C docker exec -e LC_ALL=C --user nobody "$container" psql -X -q -w -h /var/run/postgresql -U studio -d studio -c "SELECT 1" 2>&1 >/dev/null)"
    nobody_rc=$?
    set -e
    if [ "$nobody_rc" -eq 0 ]; then
        echo "FAIL [$label]: nobody login inside container succeeded" >&2
        exit 1
    fi
    if [ "$nobody_rc" -ne 2 ] || ! printf '%s\n' "$nobody_err" | grep -Fq 'Peer authentication failed for user "studio"'; then
        echo "FAIL [$label]: nobody refusal not proven (rc=$nobody_rc): $nobody_err" >&2
        exit 1
    fi
}

assert_idempotent_rerun() {
    local install_bin="$1" container="$2" root_dir="$3" label="$4"
    local pg_dir="$root_dir/pg"
    local before_id after_id before_hba before_ident before_load after_hba after_ident after_load
    before_id="$(docker inspect --format '{{.Id}}' "$container")"
    before_hba="$(stat -c '%i:%u:%g:%a:%Y' "$pg_dir/pg_hba.conf")"
    before_ident="$(stat -c '%i:%u:%g:%a:%Y' "$pg_dir/pg_ident.conf")"
    before_load="$(docker exec -u root "$container" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SELECT pg_conf_load_time()::text;")"
    PATH="$STUB_BIN:$PATH" bash "$install_bin"
    after_id="$(docker inspect --format '{{.Id}}' "$container")"
    after_hba="$(stat -c '%i:%u:%g:%a:%Y' "$pg_dir/pg_hba.conf")"
    after_ident="$(stat -c '%i:%u:%g:%a:%Y' "$pg_dir/pg_ident.conf")"
    after_load="$(docker exec -u root "$container" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SELECT pg_conf_load_time()::text;")"
    [ "$before_id" = "$after_id" ] || { echo "FAIL [$label]: container changed on rerun" >&2; exit 1; }
    [ "$before_hba" = "$after_hba" ] || { echo "FAIL [$label]: pg_hba.conf changed on rerun" >&2; exit 1; }
    [ "$before_ident" = "$after_ident" ] || { echo "FAIL [$label]: pg_ident.conf changed on rerun" >&2; exit 1; }
    [ "$before_load" != "$after_load" ] || { echo "FAIL [$label]: config did not reload on rerun" >&2; exit 1; }
}

# --- Case 1: New database ---
echo "== Case 1: new database ($C_NEW) =="
ROOT_NEW="$TMP/new"
OPT_NEW="$TMP/opt_new"
BIN_NEW="$TMP/bin_new"
INST_NEW="$TMP/install_new"
make_install_copy "$INST_NEW" "$C_NEW" "$ROOT_NEW" "$OPT_NEW" "$BIN_NEW" "$REPO_ROOT/deploy/pg"
PATH="$STUB_BIN:$PATH" bash "$INST_NEW"

docker inspect "$C_NEW" | "$REAL_PYTHON" -c '
import json, sys
c = json.load(sys.stdin)[0]
env = dict(item.split("=", 1) for item in (c["Config"].get("Env") or []) if "=" in item)
auth = env.get("POSTGRES_HOST_AUTH_METHOD")
assert auth != "trust", "POSTGRES_HOST_AUTH_METHOD is trust"
assert auth == "reject", f"unexpected POSTGRES_HOST_AUTH_METHOD: {auth}"
init_args = env.get("POSTGRES_INITDB_ARGS")
assert init_args == "--auth-host=reject", f"unexpected POSTGRES_INITDB_ARGS: {init_args}"
assert c["HostConfig"]["NetworkMode"] == "none", c["HostConfig"]["NetworkMode"]
assert c["HostConfig"]["Memory"] == 512 * 1024 * 1024, c["HostConfig"]["Memory"]
'
LISTEN_ADDR="$(docker exec -u root "$C_NEW" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SHOW listen_addresses;")"
[ -z "$LISTEN_ADDR" ] || { echo "FAIL [new]: listen_addresses is '$LISTEN_ADDR'" >&2; exit 1; }
assert_locked_state "$C_NEW" "$ROOT_NEW" "new"
assert_idempotent_rerun "$INST_NEW" "$C_NEW" "$ROOT_NEW" "new"

# --- Case 2: Existing database first started with trust ---
echo "== Case 2: existing trust database ($C_OLD) =="
ROOT_OLD="$TMP/old"
OPT_OLD="$TMP/opt_old"
BIN_OLD="$TMP/bin_old"
install -d -m 0700 "$ROOT_OLD" "$ROOT_OLD/pg" "$ROOT_OLD/run"
docker run -d \
    --name "$C_OLD" \
    --network none \
    --memory 512m \
    --shm-size 128m \
    --cpus 1 \
    --restart unless-stopped \
    -e "POSTGRES_HOST_AUTH_METHOD=trust" \
    -e "POSTGRES_USER=studio" \
    -e "POSTGRES_DB=studio" \
    -v "$ROOT_OLD/pg:/var/lib/postgresql/data" \
    -v "$ROOT_OLD/run:/var/run/postgresql" \
    "$IMAGE" >/dev/null

ready=0
for _ in $(seq 1 60); do
    if docker exec "$C_OLD" pg_isready -q -h /var/run/postgresql -U studio -d studio >/dev/null 2>&1 \
        && [ "$(docker exec "$C_OLD" head -n 1 /var/lib/postgresql/data/postmaster.pid 2>/dev/null || true)" = "1" ]; then
        ready=1
        break
    fi
    sleep 1
done
[ "$ready" -eq 1 ] || { echo "FAIL [trust-setup]: postgres not ready" >&2; exit 1; }

grep -q 'trust' "$ROOT_OLD/pg/pg_hba.conf" || { echo "FAIL [trust-setup]: expected trust in initial pg_hba.conf" >&2; exit 1; }
docker exec --user nobody "$C_OLD" psql -X -q -w -h /var/run/postgresql -U studio -d studio -c "SELECT 1" >/dev/null \
    && echo "Confirmed initial trust DB lets nobody log in as studio" \
    || { echo "FAIL [trust-setup]: expected studio login by nobody under trust" >&2; exit 1; }
OLD_ID="$(docker inspect --format '{{.Id}}' "$C_OLD")"

# Case 2a: Rollback on invalid pg_hba.conf restores exact earlier trust rules and reloads.
echo "== Case 2a: rollback on invalid pg_hba.conf =="
BAD_SRC="$TMP/bad_pg"
mkdir -p "$BAD_SRC"
printf 'local all studio bogus_auth_method\n' > "$BAD_SRC/pg_hba.conf"
cp "$REPO_ROOT/deploy/pg/pg_ident.conf" "$BAD_SRC/pg_ident.conf"
cp "$REPO_ROOT/deploy/pg/check_rules.py" "$BAD_SRC/check_rules.py"
cp -p "$ROOT_OLD/pg/pg_hba.conf" "$TMP/orig_trust_hba"
cp -p "$ROOT_OLD/pg/pg_ident.conf" "$TMP/orig_trust_ident"
INST_BAD="$TMP/install_bad"
make_install_copy "$INST_BAD" "$C_OLD" "$ROOT_OLD" "$OPT_OLD" "$BIN_OLD" "$BAD_SRC"
set +e
bad_err="$(PATH="$STUB_BIN:$PATH" bash "$INST_BAD" 2>&1 >/dev/null)"
bad_rc=$?
set -e
[ "$bad_rc" -ne 0 ] || { echo "FAIL [rollback-invalid]: installer succeeded" >&2; exit 1; }
echo "$bad_err" | grep -Fq "$MSG_RULES_REVERTED" || { echo "FAIL [rollback-invalid]: missing Korean line: $bad_err" >&2; exit 1; }
rule_chk_2a="$(python3 "$BAD_SRC/check_rules.py" '[{"type":"local","database":["all"],"user_name":["studio"],"address":null,"netmask":null,"auth_method":"peer","options":["map=studio_root"],"error":"bad"}]' '[{"map_name":"studio_root","sys_name":"root","pg_username":"studio","error":null}]' "$BAD_SRC" 2>&1 || true)"
echo "$rule_chk_2a" | grep -Fq "pg_hba_file_rules" || { echo "FAIL [rollback-invalid]: check_rules.py did not name bad rule: $rule_chk_2a" >&2; exit 1; }
echo "Case 2a refused by rule check: $rule_chk_2a"
cmp -s "$TMP/orig_trust_hba" "$ROOT_OLD/pg/pg_hba.conf" || { echo "FAIL [rollback-invalid]: pg_hba.conf not restored" >&2; exit 1; }
cmp -s "$TMP/orig_trust_ident" "$ROOT_OLD/pg/pg_ident.conf" || { echo "FAIL [rollback-invalid]: pg_ident.conf not restored" >&2; exit 1; }
docker exec --user nobody "$C_OLD" psql -X -q -w -h /var/run/postgresql -U studio -d studio -c "SELECT 1" >/dev/null \
    || { echo "FAIL [rollback-invalid]: original rules not reloaded" >&2; exit 1; }

# Case 2b: Rollback on extra valid rule (not exactly the two rules).
echo "== Case 2b: rollback on extra rule =="
EXTRA_SRC="$TMP/extra_pg"
mkdir -p "$EXTRA_SRC"
cat "$REPO_ROOT/deploy/pg/pg_hba.conf" > "$EXTRA_SRC/pg_hba.conf"
printf 'local all all trust\n' >> "$EXTRA_SRC/pg_hba.conf"
cp "$REPO_ROOT/deploy/pg/pg_ident.conf" "$EXTRA_SRC/pg_ident.conf"
cp "$REPO_ROOT/deploy/pg/check_rules.py" "$EXTRA_SRC/check_rules.py"
INST_EXTRA="$TMP/install_extra"
make_install_copy "$INST_EXTRA" "$C_OLD" "$ROOT_OLD" "$OPT_OLD" "$BIN_OLD" "$EXTRA_SRC"
set +e
extra_err="$(PATH="$STUB_BIN:$PATH" bash "$INST_EXTRA" 2>&1 >/dev/null)"
extra_rc=$?
set -e
[ "$extra_rc" -ne 0 ] || { echo "FAIL [rollback-extra]: installer succeeded" >&2; exit 1; }
echo "$extra_err" | grep -Fq "$MSG_RULES_REVERTED" || { echo "FAIL [rollback-extra]: missing Korean line: $extra_err" >&2; exit 1; }
rule_chk_2b="$(python3 "$EXTRA_SRC/check_rules.py" '[{"type":"local","database":["all"],"user_name":["studio"],"address":null,"netmask":null,"auth_method":"peer","options":["map=studio_root"],"error":null},{"type":"local","database":["studio"],"user_name":["studio_app"],"address":null,"netmask":null,"auth_method":"scram-sha-256","options":null,"error":null},{"type":"local","database":["all"],"user_name":["all"],"address":null,"netmask":null,"auth_method":"trust","options":null,"error":null}]' '[{"map_name":"studio_root","sys_name":"root","pg_username":"studio","error":null}]' "$EXTRA_SRC" 2>&1 || true)"
echo "$rule_chk_2b" | grep -Fq "pg_hba_file_rules" || { echo "FAIL [rollback-extra]: check_rules.py did not name extra rule: $rule_chk_2b" >&2; exit 1; }
echo "Case 2b refused by rule check: $rule_chk_2b"
cmp -s "$TMP/orig_trust_hba" "$ROOT_OLD/pg/pg_hba.conf" || { echo "FAIL [rollback-extra]: pg_hba.conf not restored" >&2; exit 1; }
cmp -s "$TMP/orig_trust_ident" "$ROOT_OLD/pg/pg_ident.conf" || { echo "FAIL [rollback-extra]: pg_ident.conf not restored" >&2; exit 1; }
docker exec --user nobody "$C_OLD" psql -X -q -w -h /var/run/postgresql -U studio -d studio -c "SELECT 1" >/dev/null \
    || { echo "FAIL [rollback-extra]: original rules not reloaded" >&2; exit 1; }

# Case 2c: Lock down existing trust database without recreating container.
echo "== Case 2c: lock down existing trust database =="
INST_OLD="$TMP/install_old"
make_install_copy "$INST_OLD" "$C_OLD" "$ROOT_OLD" "$OPT_OLD" "$BIN_OLD" "$REPO_ROOT/deploy/pg"
PATH="$STUB_BIN:$PATH" bash "$INST_OLD"
NEW_OLD_ID="$(docker inspect --format '{{.Id}}' "$C_OLD")"
[ "$OLD_ID" = "$NEW_OLD_ID" ] || { echo "FAIL [old]: container was recreated" >&2; exit 1; }
assert_locked_state "$C_OLD" "$ROOT_OLD" "old"
assert_idempotent_rerun "$INST_OLD" "$C_OLD" "$ROOT_OLD" "old"

# Case 2d: Stopped after the swap (new files on disk, trust still loaded in memory).
echo "== Case 2d: stopped after the swap =="
cp -pf "$TMP/orig_trust_ident" "$ROOT_OLD/pg/pg_ident.conf"
cp -pf "$TMP/orig_trust_hba" "$ROOT_OLD/pg/pg_hba.conf"
before_trust_load="$(docker exec -u root "$C_OLD" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SELECT pg_conf_load_time()::text;")"
docker exec -u postgres "$C_OLD" pg_ctl -D /var/lib/postgresql/data reload >/dev/null
reloaded_trust=0
for _ in $(seq 1 50); do
    after_trust_load="$(docker exec -u root "$C_OLD" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SELECT pg_conf_load_time()::text;" 2>/dev/null || true)"
    if [ -n "$after_trust_load" ] && [ "$after_trust_load" != "$before_trust_load" ]; then
        reloaded_trust=1
        break
    fi
    sleep 0.1
done
[ "$reloaded_trust" -eq 1 ] || { echo "FAIL [stopped-after-swap-setup]: trust reload did not complete" >&2; exit 1; }
docker exec --user nobody "$C_OLD" psql -X -q -w -h /var/run/postgresql -U studio -d studio -c "SELECT 1" >/dev/null \
    || { echo "FAIL [stopped-after-swap-setup]: expected trust login before swap" >&2; exit 1; }
want_ug="$(stat -c '%u:%g' "$ROOT_OLD/pg")"
cp "$REPO_ROOT/deploy/pg/pg_ident.conf" "$ROOT_OLD/pg/pg_ident.conf"
chown "$want_ug" "$ROOT_OLD/pg/pg_ident.conf"
chmod 0600 "$ROOT_OLD/pg/pg_ident.conf"
cp "$REPO_ROOT/deploy/pg/pg_hba.conf" "$ROOT_OLD/pg/pg_hba.conf"
chown "$want_ug" "$ROOT_OLD/pg/pg_hba.conf"
chmod 0600 "$ROOT_OLD/pg/pg_hba.conf"
docker exec --user nobody "$C_OLD" psql -X -q -w -h /var/run/postgresql -U studio -d studio -c "SELECT 1" >/dev/null \
    || { echo "FAIL [stopped-after-swap-setup]: expected trust login still active before reload" >&2; exit 1; }
before_swap_load="$(docker exec -u root "$C_OLD" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SELECT pg_conf_load_time()::text;")"
PATH="$STUB_BIN:$PATH" bash "$INST_OLD"
after_swap_load="$(docker exec -u root "$C_OLD" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SELECT pg_conf_load_time()::text;")"
[ "$before_swap_load" != "$after_swap_load" ] || { echo "FAIL [stopped-after-swap]: config did not reload" >&2; exit 1; }
[ "$OLD_ID" = "$(docker inspect --format '{{.Id}}' "$C_OLD")" ] || { echo "FAIL [stopped-after-swap]: container was recreated" >&2; exit 1; }
assert_locked_state "$C_OLD" "$ROOT_OLD" "stopped-after-swap"

# Case 2e: Restart of the container after the installation.
echo "== Case 2e: restart after installation =="
docker restart "$C_OLD" >/dev/null
ready=0
for _ in $(seq 1 60); do
    if docker exec "$C_OLD" pg_isready -q -h /var/run/postgresql -U studio -d studio >/dev/null 2>&1 \
        && [ "$(docker exec "$C_OLD" head -n 1 /var/lib/postgresql/data/postmaster.pid 2>/dev/null || true)" = "1" ]; then
        ready=1
        break
    fi
    sleep 1
done
[ "$ready" -eq 1 ] || { echo "FAIL [after-restart]: postgres not ready after restart" >&2; exit 1; }
[ "$OLD_ID" = "$(docker inspect --format '{{.Id}}' "$C_OLD")" ] || { echo "FAIL [after-restart]: container was recreated" >&2; exit 1; }
assert_locked_state "$C_OLD" "$ROOT_OLD" "after-restart"

echo "PASS: live_db_login"
