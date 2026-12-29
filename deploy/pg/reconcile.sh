#!/usr/bin/env bash
# Shared PostgreSQL lifecycle, OS user, directory permission, and pg_hba/pg_ident
# reconciliation helper used by both deploy/install and studio-pg.service ExecStartPost.
set -euo pipefail

STUDIO_IMAGE="postgres@sha256:1b1eb5b6a5814539681da4115da7c68dba070af277f94e0a771b05d3b2ff4b3a"
STUDIO_APP_USER="studio-app"
STUDIO_APP_UID="975"
STUDIO_APP_GID="975"
STUDIO_APP_GECOS="studio-app service"
STUDIO_APP_HOME="/nonexistent"
STUDIO_APP_SHELL="/usr/sbin/nologin"
STUDIO_ROOT_MODE="0750"
STUDIO_SHARED_MODE="0770"
STUDIO_SHARED_SUBDIRS=(inbox files export)

MSG_RULES_REVERTED="데이터베이스 로그인 규칙을 바꾸지 못해 이전 규칙으로 되돌렸습니다"
MSG_RULES_REVERT_FAILED="이전 데이터베이스 로그인 규칙으로 되돌리지 못했습니다"
MSG_RULES_UNCHANGED="데이터베이스 로그인 규칙을 확인하지 못했으며 아무것도 바꾸지 않았습니다"

studio_ensure_host_app_user() {
    local g_by_id g_by_name u_by_id u_by_name
    g_by_id="$(getent group "$STUDIO_APP_GID" | cut -d: -f1 || true)"
    g_by_name="$(getent group "$STUDIO_APP_USER" | cut -d: -f3 || true)"
    if [ -n "$g_by_id" ] && [ "$g_by_id" != "$STUDIO_APP_USER" ]; then
        echo "gid $STUDIO_APP_GID collision: owned by $g_by_id" >&2
        return 1
    fi
    if [ -n "$g_by_name" ] && [ "$g_by_name" != "$STUDIO_APP_GID" ]; then
        echo "group $STUDIO_APP_USER has gid $g_by_name, want $STUDIO_APP_GID" >&2
        return 1
    fi
    if [ -z "$g_by_id" ]; then
        groupadd --system --gid "$STUDIO_APP_GID" "$STUDIO_APP_USER"
    fi

    u_by_id="$(getent passwd "$STUDIO_APP_UID" | cut -d: -f1 || true)"
    u_by_name="$(getent passwd "$STUDIO_APP_USER" | cut -d: -f3,4 || true)"
    if [ -n "$u_by_id" ] && [ "$u_by_id" != "$STUDIO_APP_USER" ]; then
        echo "uid $STUDIO_APP_UID collision: owned by $u_by_id" >&2
        return 1
    fi
    if [ -n "$u_by_name" ] && [ "$u_by_name" != "${STUDIO_APP_UID}:${STUDIO_APP_GID}" ]; then
        echo "user $STUDIO_APP_USER has uid:gid $u_by_name, want ${STUDIO_APP_UID}:${STUDIO_APP_GID}" >&2
        return 1
    fi
    if [ -z "$u_by_id" ]; then
        useradd --system \
            --uid "$STUDIO_APP_UID" \
            --gid "$STUDIO_APP_GID" \
            --no-create-home \
            -d "$STUDIO_APP_HOME" \
            -s "$STUDIO_APP_SHELL" \
            -c "$STUDIO_APP_GECOS" \
            "$STUDIO_APP_USER"
    fi
}

studio_ensure_dirs() {
    local root="$1"
    local sub
    if [ ! -d "$root" ]; then
        install -d -m "$STUDIO_ROOT_MODE" "$root"
    fi
    chown "0:${STUDIO_APP_GID}" "$root"
    chmod "$STUDIO_ROOT_MODE" "$root"

    for sub in "${STUDIO_SHARED_SUBDIRS[@]}"; do
        if [ ! -d "$root/$sub" ]; then
            install -d -m "$STUDIO_SHARED_MODE" "$root/$sub"
        fi
        chown "0:${STUDIO_APP_GID}" "$root/$sub"
        chmod "$STUDIO_SHARED_MODE" "$root/$sub"
    done

    # Do not reset ownership/mode of existing pg/run so postgres:17 stays intact on re-run.
    if [ ! -d "$root/pg" ]; then
        install -d -m 0700 "$root/pg"
    fi
    if [ ! -d "$root/run" ]; then
        install -d -m "$STUDIO_ROOT_MODE" "$root/run"
        chown "0:${STUDIO_APP_GID}" "$root/run"
    fi
}

studio_wait_pg_ready() {
    local container="$1" pg_user="$2" pg_db="$3"
    local ready=0
    for _ in $(seq 1 60); do
        if docker exec "$container" pg_isready -q -h /var/run/postgresql -U "$pg_user" -d "$pg_db" >/dev/null 2>&1 \
            && [ "$(docker exec "$container" head -n 1 /var/lib/postgresql/data/postmaster.pid 2>/dev/null || true)" = "1" ]; then
            ready=1
            break
        fi
        sleep 1
    done
    if [ "$ready" -ne 1 ]; then
        echo "PostgreSQL이 60초 안에 소켓으로 응답하지 않았습니다" >&2
        return 1
    fi
}

studio_ensure_container_app_user() {
    local container="$1"
    local script
    script="$(cat <<EOF
set -eu
g_by_id=\$(getent group ${STUDIO_APP_GID} | cut -d: -f1 || true)
g_by_name=\$(getent group ${STUDIO_APP_USER} | cut -d: -f3 || true)
if [ -n "\$g_by_id" ] && [ "\$g_by_id" != "${STUDIO_APP_USER}" ]; then
    echo "container gid ${STUDIO_APP_GID} owned by \$g_by_id" >&2
    exit 1
fi
if [ -n "\$g_by_name" ] && [ "\$g_by_name" != "${STUDIO_APP_GID}" ]; then
    echo "container group ${STUDIO_APP_USER} has gid \$g_by_name, want ${STUDIO_APP_GID}" >&2
    exit 1
fi
if [ -z "\$g_by_id" ]; then
    groupadd --system --gid ${STUDIO_APP_GID} ${STUDIO_APP_USER}
fi
u_by_id=\$(getent passwd ${STUDIO_APP_UID} | cut -d: -f1 || true)
u_by_name=\$(getent passwd ${STUDIO_APP_USER} | cut -d: -f3,4 || true)
if [ -n "\$u_by_id" ] && [ "\$u_by_id" != "${STUDIO_APP_USER}" ]; then
    echo "container uid ${STUDIO_APP_UID} owned by \$u_by_id" >&2
    exit 1
fi
if [ -n "\$u_by_name" ] && [ "\$u_by_name" != "${STUDIO_APP_UID}:${STUDIO_APP_GID}" ]; then
    echo "container user ${STUDIO_APP_USER} has uid:gid \$u_by_name, want ${STUDIO_APP_UID}:${STUDIO_APP_GID}" >&2
    exit 1
fi
if [ -z "\$u_by_id" ]; then
    useradd --system --uid ${STUDIO_APP_UID} --gid ${STUDIO_APP_GID} --no-create-home -d ${STUDIO_APP_HOME} -s ${STUDIO_APP_SHELL} -c "${STUDIO_APP_GECOS}" ${STUDIO_APP_USER}
fi
EOF
)"
    docker exec -u root "$container" sh -c "$script"
}

studio_pg_query() {
    local container="$1" pg_user="$2" pg_db="$3" sql="$4"
    docker exec -u postgres "$container" psql -X -q -t -A -w -v ON_ERROR_STOP=1 -h /var/run/postgresql -U "$pg_user" -d "$pg_db" -c "$sql"
}

studio_pg_query_any() {
    local container="$1" pg_user="$2" pg_db="$3" sql="$4"
    studio_pg_query "$container" "$pg_user" "$pg_db" "$sql" 2>/dev/null \
        || docker exec -u root "$container" psql -X -q -t -A -w -v ON_ERROR_STOP=1 -h /var/run/postgresql -U "$pg_user" -d "$pg_db" -c "$sql" 2>/dev/null
}

studio_pg_reload() {
    local container="$1"
    docker exec -u postgres "$container" pg_ctl -D /var/lib/postgresql/data reload >/dev/null 2>&1
}

studio_wait_pg_reload() {
    local container="$1" pg_user="$2" pg_db="$3" before_load="$4"
    local after_load=""
    if [ -z "$before_load" ]; then
        return 0
    fi
    for _ in $(seq 1 50); do
        after_load="$(studio_pg_query_any "$container" "$pg_user" "$pg_db" "SELECT pg_conf_load_time()::text;" || true)"
        if [ -n "$after_load" ] && [ "$after_load" != "$before_load" ]; then
            return 0
        fi
        sleep 0.1
    done
    return 1
}

studio_verify_pg_rules() {
    local container="$1" pg_user="$2" pg_db="$3" check_rules_py="$4" pg_src="$5"
    local hba_json ident_json
    hba_json="$(studio_pg_query "$container" "$pg_user" "$pg_db" "SELECT COALESCE(json_agg(json_build_object('type', type, 'database', database, 'user_name', user_name, 'address', address, 'netmask', netmask, 'auth_method', auth_method, 'options', options, 'error', error) ORDER BY rule_number), '[]'::json) FROM pg_hba_file_rules;")" || return 1
    ident_json="$(studio_pg_query "$container" "$pg_user" "$pg_db" "SELECT COALESCE(json_agg(json_build_object('map_name', map_name, 'sys_name', sys_name, 'pg_username', pg_username, 'error', error) ORDER BY map_number), '[]'::json) FROM pg_ident_file_mappings;")" || return 1
    python3 "$check_rules_py" "$hba_json" "$ident_json" "$pg_src" >/dev/null 2>&1
}

studio_apply_migrations() {
    local container="$1" pg_user="$2" pg_db="$3" mig_dir="$4"
    local mig
    for mig in "$mig_dir"/*.sql; do
        [ -f "$mig" ] || continue
        docker exec -i -u postgres "$container" \
            psql -X -q -w -v ON_ERROR_STOP=1 -h /var/run/postgresql -U "$pg_user" -d "$pg_db" \
            < "$mig" >/dev/null
    done
}

# Reconcile pg_hba.conf / pg_ident.conf with atomic swap, reload, rule check,
# optional post-verify callback (running inside the rollback protection window),
# and full rollback on any error or signal.
studio_reconcile_pg_auth() {
    local container="$1" pg_dir="$2" pg_src="$3" pg_user="$4" pg_db="$5" check_rules_py="$6"
    local post_hook="${7:-}"

    local src_hba="$pg_src/pg_hba.conf"
    local src_ident="$pg_src/pg_ident.conf"
    local dst_hba="$pg_dir/pg_hba.conf"
    local dst_ident="$pg_dir/pg_ident.conf"

    if [ ! -f "$src_hba" ] || [ ! -f "$src_ident" ]; then
        echo "$MSG_RULES_UNCHANGED" >&2
        return 1
    fi

    local pg_uid pg_gid need_pg_auth=1
    pg_uid="$(stat -c '%u' "$pg_dir")"
    pg_gid="$(stat -c '%g' "$pg_dir")"
    if [ -f "$dst_hba" ] && [ -f "$dst_ident" ] \
        && cmp -s "$src_hba" "$dst_hba" \
        && cmp -s "$src_ident" "$dst_ident" \
        && [ "$(stat -c '%a' "$dst_hba")" = "600" ] \
        && [ "$(stat -c '%a' "$dst_ident")" = "600" ] \
        && [ "$(stat -c '%u:%g' "$dst_hba")" = "${pg_uid}:${pg_gid}" ] \
        && [ "$(stat -c '%u:%g' "$dst_ident")" = "${pg_uid}:${pg_gid}" ]; then
        need_pg_auth=0
    fi

    _STUDIO_PG_DIR="$pg_dir"
    _STUDIO_CONTAINER="$container"
    _STUDIO_PG_USER="$pg_user"
    _STUDIO_PG_DB="$pg_db"
    _STUDIO_DST_HBA="$dst_hba"
    _STUDIO_DST_IDENT="$dst_ident"
    _STUDIO_NEW_HBA=""
    _STUDIO_NEW_IDENT=""
    _STUDIO_BAK_HBA=""
    _STUDIO_BAK_IDENT=""
    _STUDIO_HAD_HBA=0
    _STUDIO_HAD_IDENT=0
    _STUDIO_SWAPPED=0

    _studio_restore_one() {
        local bak="$1" dst="$2"
        local tmp_rb=""
        tmp_rb="$(mktemp "$_STUDIO_PG_DIR/.restore.XXXXXX")" || return 1
        if cp -pf "$bak" "$tmp_rb" && mv -f "$tmp_rb" "$dst"; then
            return 0
        fi
        rm -f "$tmp_rb"
        return 1
    }

    _studio_pg_auth_cleanup() {
        rm -f "${_STUDIO_NEW_HBA:-}" "${_STUDIO_NEW_IDENT:-}" "${_STUDIO_BAK_HBA:-}" "${_STUDIO_BAK_IDENT:-}"
    }

    _studio_rollback_pg_auth() {
        local exit_code="${1:-1}"
        trap - EXIT INT TERM HUP
        set +e
        if [ -e /dev/fd/8 ]; then
            exec 2>&8
        fi
        if [ "$_STUDIO_SWAPPED" -eq 1 ]; then
            local restore_ok=1
            local reload_ok=1
            if [ "$_STUDIO_HAD_IDENT" -eq 1 ]; then
                if [ -z "$_STUDIO_BAK_IDENT" ] || [ ! -f "$_STUDIO_BAK_IDENT" ] || ! _studio_restore_one "$_STUDIO_BAK_IDENT" "$_STUDIO_DST_IDENT"; then
                    restore_ok=0
                fi
            else
                rm -f "$_STUDIO_DST_IDENT" || restore_ok=0
            fi
            if [ "$_STUDIO_HAD_HBA" -eq 1 ]; then
                if [ -z "$_STUDIO_BAK_HBA" ] || [ ! -f "$_STUDIO_BAK_HBA" ] || ! _studio_restore_one "$_STUDIO_BAK_HBA" "$_STUDIO_DST_HBA"; then
                    restore_ok=0
                fi
            else
                rm -f "$_STUDIO_DST_HBA" || restore_ok=0
            fi
            if [ "$restore_ok" -eq 1 ]; then
                local rb_before_load=""
                rb_before_load="$(studio_pg_query_any "$_STUDIO_CONTAINER" "$_STUDIO_PG_USER" "$_STUDIO_PG_DB" "SELECT pg_conf_load_time()::text;" || true)"
                if ! studio_pg_reload "$_STUDIO_CONTAINER"; then
                    reload_ok=0
                elif ! studio_wait_pg_reload "$_STUDIO_CONTAINER" "$_STUDIO_PG_USER" "$_STUDIO_PG_DB" "$rb_before_load"; then
                    reload_ok=0
                fi
            else
                reload_ok=0
            fi
            rm -f "${_STUDIO_NEW_HBA:-}" "${_STUDIO_NEW_IDENT:-}"
            if [ "$restore_ok" -eq 1 ] && [ "$reload_ok" -eq 1 ]; then
                rm -f "${_STUDIO_BAK_HBA:-}" "${_STUDIO_BAK_IDENT:-}"
                echo "$MSG_RULES_REVERTED" >&2
            else
                local restore_cmd=""
                if [ "$_STUDIO_HAD_IDENT" -eq 1 ] && [ -n "$_STUDIO_BAK_IDENT" ]; then
                    restore_cmd="cp -pf \"$_STUDIO_BAK_IDENT\" \"$_STUDIO_DST_IDENT\""
                else
                    restore_cmd="rm -f \"$_STUDIO_DST_IDENT\""
                fi
                if [ "$_STUDIO_HAD_HBA" -eq 1 ] && [ -n "$_STUDIO_BAK_HBA" ]; then
                    restore_cmd="${restore_cmd} && cp -pf \"$_STUDIO_BAK_HBA\" \"$_STUDIO_DST_HBA\""
                else
                    restore_cmd="${restore_cmd} && rm -f \"$_STUDIO_DST_HBA\""
                fi
                echo "$MSG_RULES_REVERT_FAILED" >&2
                if [ "$_STUDIO_HAD_HBA" -eq 1 ] && [ -n "$_STUDIO_BAK_HBA" ]; then
                    echo "백업 파일(pg_hba.conf): $_STUDIO_BAK_HBA" >&2
                fi
                if [ "$_STUDIO_HAD_IDENT" -eq 1 ] && [ -n "$_STUDIO_BAK_IDENT" ]; then
                    echo "백업 파일(pg_ident.conf): $_STUDIO_BAK_IDENT" >&2
                fi
                echo "수동 복구 명령:" >&2
                echo "  $restore_cmd" >&2
                echo "  docker exec -u postgres \"$_STUDIO_CONTAINER\" pg_ctl -D /var/lib/postgresql/data reload" >&2
            fi
        else
            rm -f "${_STUDIO_NEW_HBA:-}" "${_STUDIO_NEW_IDENT:-}" "${_STUDIO_BAK_HBA:-}" "${_STUDIO_BAK_IDENT:-}"
            echo "$MSG_RULES_UNCHANGED" >&2
        fi
        exit "$exit_code"
    }

    studio_fail_pg_auth() {
        local detail="${1:-}"
        if [ -n "$detail" ]; then
            echo "$detail" >&2
        fi
        if [ "$_STUDIO_SWAPPED" -eq 1 ]; then
            _studio_rollback_pg_auth 1
        fi
        echo "$MSG_RULES_UNCHANGED" >&2
        exit 1
    }

    local before_load=""
    if [ "$need_pg_auth" -eq 1 ]; then
        exec 8>&2
        trap _studio_pg_auth_cleanup EXIT
        trap '_studio_rollback_pg_auth 130' INT
        trap '_studio_rollback_pg_auth 143' TERM
        trap '_studio_rollback_pg_auth 129' HUP

        if [ -f "$dst_hba" ]; then
            _STUDIO_BAK_HBA="$(mktemp "$pg_dir/.pg_hba.conf.bak.XXXXXX")"
            if ! cp -p "$dst_hba" "$_STUDIO_BAK_HBA"; then
                _studio_rollback_pg_auth 1
            fi
            _STUDIO_HAD_HBA=1
        fi
        if [ -f "$dst_ident" ]; then
            _STUDIO_BAK_IDENT="$(mktemp "$pg_dir/.pg_ident.conf.bak.XXXXXX")"
            if ! cp -p "$dst_ident" "$_STUDIO_BAK_IDENT"; then
                _studio_rollback_pg_auth 1
            fi
            _STUDIO_HAD_IDENT=1
        fi

        _STUDIO_NEW_HBA="$(mktemp "$pg_dir/.pg_hba.conf.new.XXXXXX")"
        _STUDIO_NEW_IDENT="$(mktemp "$pg_dir/.pg_ident.conf.new.XXXXXX")"
        if ! (
            cp "$src_hba" "$_STUDIO_NEW_HBA" &&
            chown "${pg_uid}:${pg_gid}" "$_STUDIO_NEW_HBA" &&
            chmod 0600 "$_STUDIO_NEW_HBA" &&
            cp "$src_ident" "$_STUDIO_NEW_IDENT" &&
            chown "${pg_uid}:${pg_gid}" "$_STUDIO_NEW_IDENT" &&
            chmod 0600 "$_STUDIO_NEW_IDENT"
        ); then
            _studio_rollback_pg_auth 1
        fi

        before_load="$(studio_pg_query_any "$container" "$pg_user" "$pg_db" "SELECT pg_conf_load_time()::text;" || true)"
        # Move pg_ident.conf first so map names exist before pg_hba.conf refers to them.
        _STUDIO_SWAPPED=1
        if ! mv -f "$_STUDIO_NEW_IDENT" "$dst_ident"; then
            _studio_rollback_pg_auth 1
        fi
        if ! mv -f "$_STUDIO_NEW_HBA" "$dst_hba"; then
            _studio_rollback_pg_auth 1
        fi
        if ! studio_pg_reload "$container"; then
            _studio_rollback_pg_auth 1
        fi
        if ! studio_wait_pg_reload "$container" "$pg_user" "$pg_db" "$before_load"; then
            _studio_rollback_pg_auth 1
        fi
        if ! studio_verify_pg_rules "$container" "$pg_user" "$pg_db" "$check_rules_py" "$pg_src"; then
            _studio_rollback_pg_auth 1
        fi
    else
        before_load="$(studio_pg_query_any "$container" "$pg_user" "$pg_db" "SELECT pg_conf_load_time()::text;" || true)"
        if ! studio_pg_reload "$container"; then
            echo "$MSG_RULES_UNCHANGED" >&2
            exit 1
        fi
        if ! studio_wait_pg_reload "$container" "$pg_user" "$pg_db" "$before_load"; then
            echo "$MSG_RULES_UNCHANGED" >&2
            exit 1
        fi
        if ! studio_verify_pg_rules "$container" "$pg_user" "$pg_db" "$check_rules_py" "$pg_src"; then
            echo "$MSG_RULES_UNCHANGED" >&2
            exit 1
        fi
    fi

    if [ -n "$post_hook" ]; then
        "$post_hook"
    fi

    if [ "$need_pg_auth" -eq 1 ]; then
        trap - EXIT INT TERM HUP
        exec 8>&-
        _studio_pg_auth_cleanup
    fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    CONTAINER="${CONTAINER:-studio-pg}"
    ROOT="${ROOT:-/var/lib/studio}"
    PG_USER="${PG_USER:-studio}"
    PG_DB="${PG_DB:-studio}"
    PG_SRC="${PG_SRC:-$SCRIPT_DIR}"
    CHECK_RULES_PY="${CHECK_RULES_PY:-$SCRIPT_DIR/check_rules.py}"

    studio_ensure_host_app_user
    studio_ensure_dirs "$ROOT"
    studio_wait_pg_ready "$CONTAINER" "$PG_USER" "$PG_DB"
    studio_ensure_container_app_user "$CONTAINER"
    studio_reconcile_pg_auth "$CONTAINER" "$ROOT/pg" "$PG_SRC" "$PG_USER" "$PG_DB" "$CHECK_RULES_PY"
fi
