#!/usr/bin/env bash
set -euo pipefail

# Live verification for R1/R2/R4/R5 database login rules and non-superuser isolation
# using throwaway containers and dirs. Never touches studio-pg, /var/lib/studio,
# /opt/studio, /etc/systemd/system, or host /etc/passwd.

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
chmod 0755 "$TMP"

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
REAL_GETENT="$(command -v getent)"

"$REAL_PYTHON" - "$STUB_BIN" "$REAL_PYTHON" "$REAL_GIT" "$REAL_GETENT" <<'PY'
import os, sys
stub_bin, real_py, real_git, real_getent = sys.argv[1:5]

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

# Stub getent for studio-app / 975 so throwaway test never writes to host /etc/passwd or /etc/group.
getent_stub = os.path.join(stub_bin, "getent")
with open(getent_stub, "w", encoding="utf-8") as f:
    f.write(f"""#!{real_py}
import os, sys
args = sys.argv[1:]
if args in (["group", "975"], ["group", "studio-app"]):
    print("studio-app:x:975:")
    sys.exit(0)
if args in (["passwd", "975"], ["passwd", "studio-app"]):
    print("studio-app:x:975:975:studio-app service:/nonexistent:/usr/sbin/nologin")
    sys.exit(0)
os.execv({real_getent!r}, [{real_getent!r}, *args])
""")
os.chmod(getent_stub, 0o755)

systemctl_stub = os.path.join(stub_bin, "systemctl")
with open(systemctl_stub, "w", encoding="utf-8") as f:
    f.write("#!/usr/bin/env bash\nexit 0\n")
os.chmod(systemctl_stub, 0o755)
PY

make_install_copy() {
    local dest="$1" container="$2" root_dir="$3" opt_dir="$4" bin_path="$5" pg_src="$6"
    local lock_file="${7:-$TMP/install.lock}"
    local systemd_dir="${8:-$TMP/systemd}"
    "$REAL_PYTHON" - "$REPO_ROOT/deploy/install" "$dest" "$container" "$root_dir" "$opt_dir" "$bin_path" "$pg_src" "$lock_file" "$systemd_dir" <<'PY'
import os, sys
src_p, dst_p, cont, root, opt, bin_p, pg_src, lock_p, systemd_dir = sys.argv[1:10]
txt = open(src_p, encoding="utf-8").read()
for old, new in (
    ('CONTAINER="studio-pg"', f'CONTAINER="{cont}"'),
    ('ROOT="/var/lib/studio"', f'ROOT="{root}"'),
    ('OPT="/opt/studio"', f'OPT="{opt}"'),
    ('BIN="/usr/local/bin/studio"', f'BIN="{bin_p}"'),
    ('PG_SRC="$REPO_ROOT/deploy/pg"', f'PG_SRC="{pg_src}"'),
    ('LOCK_FILE="/run/studio-install.lock"', f'LOCK_FILE="{lock_p}"'),
    ('SYSTEMD_DIR="/etc/systemd/system"', f'SYSTEMD_DIR="{systemd_dir}"'),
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

    # Directory permissions (A-03): 0750 root:975 on root, 0770 root:975 on inbox/files/export.
    [ "$(stat -c '%a:%u:%g' "$root_dir")" = "750:0:975" ] || { echo "FAIL [$label]: root dir mode/owner $(stat -c '%a:%u:%g' "$root_dir")" >&2; exit 1; }
    for sub in inbox files export; do
        [ "$(stat -c '%a:%u:%g' "$root_dir/$sub")" = "770:0:975" ] || { echo "FAIL [$label]: $sub mode/owner $(stat -c '%a:%u:%g' "$root_dir/$sub")" >&2; exit 1; }
    done

    # Container has studio-app uid:gid 975:975.
    local c_uid
    c_uid="$(docker exec "$container" sh -c 'getent passwd studio-app | cut -d: -f3,4')"
    [ "$c_uid" = "975:975" ] || { echo "FAIL [$label]: container studio-app uid:gid is '$c_uid'" >&2; exit 1; }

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

    # Server view checks via in-container postgres break-glass admin (-u postgres, NOT -u root).
    local hba_json ident_json
    hba_json="$(docker exec -u postgres "$container" psql -X -q -t -A -w -v ON_ERROR_STOP=1 -h /var/run/postgresql -U studio -d studio -c "SELECT COALESCE(json_agg(json_build_object('type', type, 'database', database, 'user_name', user_name, 'address', address, 'netmask', netmask, 'auth_method', auth_method, 'options', options, 'error', error) ORDER BY rule_number), '[]'::json) FROM pg_hba_file_rules;")"
    ident_json="$(docker exec -u postgres "$container" psql -X -q -t -A -w -v ON_ERROR_STOP=1 -h /var/run/postgresql -U studio -d studio -c "SELECT COALESCE(json_agg(json_build_object('map_name', map_name, 'sys_name', sys_name, 'pg_username', pg_username, 'error', error) ORDER BY map_number), '[]'::json) FROM pg_ident_file_mappings;")"
    "$REAL_PYTHON" "$REPO_ROOT/deploy/pg/check_rules.py" "$hba_json" "$ident_json" "$REPO_ROOT/deploy/pg"

    # Zero superuser-owned objects in schema raw.
    local super_cnt
    super_cnt="$(docker exec -u postgres "$container" psql -X -q -t -A -w -v ON_ERROR_STOP=1 -h /var/run/postgresql -U studio -d studio -c "
        SELECT count(*) FROM (
            SELECT 1 FROM pg_namespace n JOIN pg_roles r ON r.oid=n.nspowner WHERE n.nspname='raw' AND r.rolsuper
            UNION ALL
            SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_roles r ON r.oid=c.relowner
             WHERE n.nspname='raw' AND c.relkind IN ('r','p','v','m','S') AND r.rolsuper
            UNION ALL
            SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_roles r ON r.oid=p.proowner
             WHERE n.nspname='raw' AND r.rolsuper
        ) q;
    ")"
    [ "$super_cnt" = "0" ] || { echo "FAIL [$label]: found $super_cnt superuser-owned objects in raw" >&2; exit 1; }

    # Direct login & non-superuser checks from host via studio/db.py (root AND uid 975 studio-app).
    PYTHONPATH="$REPO_ROOT" "$REAL_PYTHON" - "$root_dir/run" "$label" <<'PY'
import os, sys
from studio.db import PGConn, PGError
run_dir, label = sys.argv[1], sys.argv[2]

def check_role(role):
    dsn = f"postgres://{role}@/studio?host={run_dir}"
    try:
        with PGConn(dsn) as conn:
            row = conn.one(
                "SELECT current_user, r.rolsuper, r.rolbypassrls "
                "FROM pg_roles r WHERE r.rolname = current_user"
            )
            return "OK", row, ""
    except PGError as e:
        return "PGERR", e.code, e.message
    except PermissionError as e:
        return "ACCESS", "", str(e)

# 1. Host root -> studio (superuser) MUST fail closed.
st, code, msg = check_role("studio")
assert st == "PGERR" and code == "28000" and 'Peer authentication failed for user "studio"' in msg, (label, "root->studio", st, code, msg)

# 2. Host root -> postgres MUST fail closed (rejected by pg_hba).
st, code, msg = check_role("postgres")
assert st == "PGERR" and code == "28000" and (
    msg.startswith("pg_hba.conf rejects connection") or msg.startswith("no pg_hba.conf entry")
), (label, "root->postgres", st, code, msg)

# 3. Host root -> studio_app MUST succeed as non-superuser and cannot escalate via RESET ROLE.
dsn_app = f"postgres://studio_app@/studio?host={run_dir}"
with PGConn(dsn_app) as conn:
    who = conn.one("SELECT current_user, r.rolsuper, r.rolbypassrls FROM pg_roles r WHERE r.rolname = current_user")
    assert who == ("studio_app", False, False), (label, "root->studio_app", who)
    conn.execute("RESET ROLE")
    who_after = conn.one("SELECT current_user, r.rolsuper, r.rolbypassrls FROM pg_roles r WHERE r.rolname = current_user")
    assert who_after == ("studio_app", False, False), (label, "RESET ROLE", who_after)

    # SET LOCAL ROLE studio_intake_writer + raw.analyze_import + raw.recompare_import (CREATE TEMP TABLE) pass.
    with conn.tx():
        conn.execute("SET LOCAL ROLE studio_intake_writer")
        imp_id = conn.one("SELECT raw.open_import('live_login_test', 'tester', 'r5')::text")[0]
        fid = conn.one("SELECT raw.add_file($1::uuid,'t.csv','aaaa',4,'spreadsheet','read',now(),NULL,'absent',NULL,'{}'::jsonb)", [imp_id])[0]
        sid = conn.one("SELECT raw.add_sheet($1::uuid,$2::bigint,1,'t',0,'[]'::jsonb,false,false)", [imp_id, fid])[0]
        cells = [
            {"r": 1, "c": 1, "ref": "A1", "v": "이름", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
            {"r": 2, "c": 1, "ref": "A2", "v": "별솔", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
        ]
        conn.execute("SELECT raw.add_cells($1::uuid,$2::bigint,$3::jsonb)", [imp_id, sid, cells])
        conn.execute("SELECT raw.analyze_import($1::uuid)", [imp_id])
        conn.one("SELECT raw.set_header($1::uuid,'t.csv','t',$2::jsonb,'tester')", [imp_id, [1]])
        conn.execute("SELECT raw.recompare_import($1::uuid,NULL)", [imp_id])
        conn.execute("SELECT raw.destroy_import($1::uuid)", [imp_id])

# 4. Host root -> studio_app_host MUST succeed as non-superuser.
st, row, msg = check_role("studio_app_host")
assert st == "OK" and row == ("studio_app_host", False, False), (label, "root->studio_app_host", st, row, msg)

# 5. Host uid 975 / gid 975 (studio-app) -> studio_app MUST succeed as non-superuser, and -> studio MUST fail.
r_fd, w_fd = os.pipe()
pid = os.fork()
if pid == 0:
    os.close(r_fd)
    try:
        os.setgroups([])
        os.setgid(975)
        os.setuid(975)
        st_ok, row_ok, msg_ok = check_role("studio_app")
        st_no, code_no, msg_no = check_role("studio")
        st_ho, code_ho, msg_ho = check_role("studio_app_host")
        ok = (
            st_ok == "OK" and row_ok == ("studio_app", False, False)
            and st_no == "PGERR" and code_no == "28000"
            and st_ho == "PGERR" and code_ho == "28000"
        )
        out = "PASS" if ok else f"FAIL:app={st_ok,row_ok,msg_ok}|studio={st_no,code_no,msg_no}|host={st_ho,code_ho,msg_ho}"
    except Exception as exc:
        out = f"EXC:{type(exc).__name__}:{exc}"
    os.write(w_fd, out.encode("utf-8", "replace"))
    os.close(w_fd)
    os._exit(0)
os.close(w_fd)
child_res = os.read(r_fd, 4096).decode("utf-8", "replace")
os.close(r_fd)
os.waitpid(pid, 0)
assert child_res == "PASS", (label, "uid975", child_res)
PY

    # Container nobody MUST be refused for both studio and studio_app.
    for role_chk in studio studio_app; do
        local nobody_err="" nobody_rc=0
        set +e
        nobody_err="$(LC_ALL=C docker exec -e LC_ALL=C --user nobody "$container" psql -X -q -w -h /var/run/postgresql -U "$role_chk" -d studio -c "SELECT 1" 2>&1 >/dev/null)"
        nobody_rc=$?
        set -e
        if [ "$nobody_rc" -eq 0 ]; then
            echo "FAIL [$label]: nobody login inside container succeeded for $role_chk" >&2
            exit 1
        fi
        if [ "$nobody_rc" -ne 2 ] || ! printf '%s\n' "$nobody_err" | grep -Fq "Peer authentication failed for user \"$role_chk\""; then
            echo "FAIL [$label]: nobody refusal not proven for $role_chk (rc=$nobody_rc): $nobody_err" >&2
            exit 1
        fi
    done
}

assert_idempotent_rerun() {
    local install_bin="$1" container="$2" root_dir="$3" label="$4"
    local pg_dir="$root_dir/pg"
    local before_id after_id before_hba before_ident before_load after_hba after_ident after_load
    before_id="$(docker inspect --format '{{.Id}}' "$container")"
    before_hba="$(stat -c '%i:%u:%g:%a:%Y' "$pg_dir/pg_hba.conf")"
    before_ident="$(stat -c '%i:%u:%g:%a:%Y' "$pg_dir/pg_ident.conf")"
    before_load="$(docker exec -u postgres "$container" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SELECT pg_conf_load_time()::text;")"
    PATH="$STUB_BIN:$PATH" bash "$install_bin"
    after_id="$(docker inspect --format '{{.Id}}' "$container")"
    after_hba="$(stat -c '%i:%u:%g:%a:%Y' "$pg_dir/pg_hba.conf")"
    after_ident="$(stat -c '%i:%u:%g:%a:%Y' "$pg_dir/pg_ident.conf")"
    after_load="$(docker exec -u postgres "$container" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SELECT pg_conf_load_time()::text;")"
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
assert c["HostConfig"]["MemorySwap"] == 512 * 1024 * 1024, c["HostConfig"]["MemorySwap"]
assert (c["HostConfig"].get("RestartPolicy") or {}).get("Name") in ("no", ""), c["HostConfig"].get("RestartPolicy")
'
LISTEN_ADDR="$(docker exec -u postgres "$C_NEW" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SHOW listen_addresses;")"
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
cmp -s "$TMP/orig_trust_hba" "$ROOT_OLD/pg/pg_hba.conf" || { echo "FAIL [rollback-invalid]: pg_hba.conf not restored" >&2; exit 1; }
cmp -s "$TMP/orig_trust_ident" "$ROOT_OLD/pg/pg_ident.conf" || { echo "FAIL [rollback-invalid]: pg_ident.conf not restored" >&2; exit 1; }
docker exec --user nobody "$C_OLD" psql -X -q -w -h /var/run/postgresql -U studio -d studio -c "SELECT 1" >/dev/null \
    || { echo "FAIL [rollback-invalid]: original rules not reloaded" >&2; exit 1; }

# Case 2b: Rollback on extra valid rule (not exactly the R2 rules).
echo "== Case 2b: rollback on extra rule =="
EXTRA_SRC="$TMP/extra_pg"
mkdir -p "$EXTRA_SRC"
cat "$REPO_ROOT/deploy/pg/pg_hba.conf" > "$EXTRA_SRC/pg_hba.conf"
printf 'local all all trust\n' >> "$EXTRA_SRC/pg_hba.conf"
cp "$REPO_ROOT/deploy/pg/pg_ident.conf" "$EXTRA_SRC/pg_ident.conf"
INST_EXTRA="$TMP/install_extra"
make_install_copy "$INST_EXTRA" "$C_OLD" "$ROOT_OLD" "$OPT_OLD" "$BIN_OLD" "$EXTRA_SRC"
set +e
extra_err="$(PATH="$STUB_BIN:$PATH" bash "$INST_EXTRA" 2>&1 >/dev/null)"
extra_rc=$?
set -e
[ "$extra_rc" -ne 0 ] || { echo "FAIL [rollback-extra]: installer succeeded" >&2; exit 1; }
echo "$extra_err" | grep -Fq "$MSG_RULES_REVERTED" || { echo "FAIL [rollback-extra]: missing Korean line: $extra_err" >&2; exit 1; }
cmp -s "$TMP/orig_trust_hba" "$ROOT_OLD/pg/pg_hba.conf" || { echo "FAIL [rollback-extra]: pg_hba.conf not restored" >&2; exit 1; }
cmp -s "$TMP/orig_trust_ident" "$ROOT_OLD/pg/pg_ident.conf" || { echo "FAIL [rollback-extra]: pg_ident.conf not restored" >&2; exit 1; }
docker exec --user nobody "$C_OLD" psql -X -q -w -h /var/run/postgresql -U studio -d studio -c "SELECT 1" >/dev/null \
    || { echo "FAIL [rollback-extra]: original rules not reloaded" >&2; exit 1; }

# Case 2c: Lock down existing trust database without recreating container, and clear --restart unless-stopped.
echo "== Case 2c: lock down existing trust database =="
INST_OLD="$TMP/install_old"
make_install_copy "$INST_OLD" "$C_OLD" "$ROOT_OLD" "$OPT_OLD" "$BIN_OLD" "$REPO_ROOT/deploy/pg"
PATH="$STUB_BIN:$PATH" bash "$INST_OLD"
NEW_OLD_ID="$(docker inspect --format '{{.Id}}' "$C_OLD")"
[ "$OLD_ID" = "$NEW_OLD_ID" ] || { echo "FAIL [old]: container was recreated" >&2; exit 1; }
OLD_RP="$(docker inspect --format '{{.HostConfig.RestartPolicy.Name}}' "$C_OLD")"
[ "$OLD_RP" = "no" ] || [ -z "$OLD_RP" ] || { echo "FAIL [old]: restart policy still '$OLD_RP'" >&2; exit 1; }
assert_locked_state "$C_OLD" "$ROOT_OLD" "old"
assert_idempotent_rerun "$INST_OLD" "$C_OLD" "$ROOT_OLD" "old"

# Case 2d: Stopped after the swap (new files on disk, trust still loaded in memory).
echo "== Case 2d: stopped after the swap =="
cp -pf "$TMP/orig_trust_ident" "$ROOT_OLD/pg/pg_ident.conf"
cp -pf "$TMP/orig_trust_hba" "$ROOT_OLD/pg/pg_hba.conf"
before_trust_load="$(docker exec -u postgres "$C_OLD" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SELECT pg_conf_load_time()::text;")"
docker exec -u postgres "$C_OLD" pg_ctl -D /var/lib/postgresql/data reload >/dev/null
reloaded_trust=0
for _ in $(seq 1 50); do
    after_trust_load="$(docker exec -u postgres "$C_OLD" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SELECT pg_conf_load_time()::text;" 2>/dev/null || true)"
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
before_swap_load="$(docker exec -u postgres "$C_OLD" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SELECT pg_conf_load_time()::text;")"
PATH="$STUB_BIN:$PATH" bash "$INST_OLD"
after_swap_load="$(docker exec -u postgres "$C_OLD" psql -X -q -t -A -w -h /var/run/postgresql -U studio -d studio -c "SELECT pg_conf_load_time()::text;")"
[ "$before_swap_load" != "$after_swap_load" ] || { echo "FAIL [stopped-after-swap]: config did not reload" >&2; exit 1; }
[ "$OLD_ID" = "$(docker inspect --format '{{.Id}}' "$C_OLD")" ] || { echo "FAIL [stopped-after-swap]: container was recreated" >&2; exit 1; }
assert_locked_state "$C_OLD" "$ROOT_OLD" "stopped-after-swap"

# Case 2e: Restart of the container after the installation + shared reconcile.sh --post-start.
echo "== Case 2e: restart after installation =="
docker restart "$C_OLD" >/dev/null
PATH="$STUB_BIN:$PATH" CONTAINER="$C_OLD" ROOT="$ROOT_OLD" PG_SRC="$REPO_ROOT/deploy/pg" CHECK_RULES_PY="$REPO_ROOT/deploy/pg/check_rules.py" \
    bash "$REPO_ROOT/deploy/pg/reconcile.sh" --post-start
[ "$OLD_ID" = "$(docker inspect --format '{{.Id}}' "$C_OLD")" ] || { echo "FAIL [after-restart]: container was recreated" >&2; exit 1; }
assert_locked_state "$C_OLD" "$ROOT_OLD" "after-restart"

echo "PASS: live_db_login"
