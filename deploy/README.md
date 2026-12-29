# studio first installation (in order, no trial)
Run as `root` from the repository checkout. Never run Mon-Fri 12:00-20:00 KST.

1. **DB, login rules, and quiet log settings** (run `deploy/install` of this version first, before `app-install`): `sudo deploy/install` (`studio-pg`, network `none`, `pg_hba.conf`/`pg_ident.conf`, quiet log settings, `studio init`).
2. **Prepare `/etc/studio-copies/`** (`0700` root; kept by `app-remove`): `sudo deploy/app-install --prepare`.
3. **Write `/etc/studio-copies/copies.json` (`0600` root)** (never copy `/root/.config/rclone/rclone.conf`; `studio-copies.service` loads it via `LoadCredential`):
   ```json
   {
     "data_dir": "/var/lib/studio", "container": "studio-pg",
     "copy_place": "gdrive-lifecycle:vps-studio-backup-enc",
     "recipients": ["/etc/agent-platform/backup-recipient.asc"],
     "rclone_config": "credential:rclone.conf", "rclone_config_source": "/root/.config/rclone/rclone.conf",
     "work_dir": "/var/lib/studio-copies-work", "must_not_undo_path": "/var/lib/studio-app/must-not-undo.jsonl"
   }
   ```
   Recipient keys under `/etc/agent-platform/` are allowed; `/root/` and `/etc/studio-app/` stay refused.
4. **Dry run** (checks everything `--do` refuses):
   ```bash
   sudo deploy/app-install --no-address-yet --web-dir <web-dir> --copy-settings /etc/studio-copies/copies.json
   ```
   Prints `DRY RUN`, `login rules: ok`, `log settings: ok`, `page: <hash>`, `install id: <ver>-<hash>`, `rclone credential:`.
5. **Install the app on the empty DB (no `--trial`)**:
   ```bash
   sudo deploy/app-install --do --no-address-yet --web-dir <web-dir> --copy-settings /etc/studio-copies/copies.json
   ```
   Checks `403` + `denied.html` and `/api/health` page fingerprint; waits up to 20 min for first copy.
6. **Check and load the first real rows**:
   ```bash
   sudo python3 -m studio.first_load check <academy.json>
   sudo python3 -m studio.first_load load --do <academy.json> --dsn "postgres://studio_app_host@/studio?host=/var/lib/studio/run"
   ```
   Record `"copy_after"` from `load` JSON output.
7. **Make and check a fresh copy after `load`**:
   ```bash
   sudo python3 -m studio.copies make --settings /etc/studio-copies/copies.json --kind db
   sudo python3 -m studio.copies check --settings /etc/studio-copies/copies.json
   ```
   Expect `"ok": true`, `"newest_whole": true`, `"newest_whole_at"` >= `"copy_after"`, `"newest_whole_generation": "real"`, `"newest_whole_children"` = loaded count.

8. **Restore rehearsal** into an empty container cut off from the app:
   `export PG_SOCK=/var/run/postgresql PG_USER=postgres PG_DB=postgres RESTORE_CT=studio-restore-test COPY_PLACE=gdrive-lifecycle:vps-studio-backup-enc ARCHIVE=<archive> SESSION_KEY=/dev/shm/studio-skey`
   and `docker run -d --rm --name "$RESTORE_CT" --network none -e POSTGRES_HOST_AUTH_METHOD=trust postgres@sha256:1b1eb5b6a5814539681da4115da7c68dba070af277f94e0a771b05d3b2ff4b3a`.
   Session key from private key on stdin (fresh `/dev/shm` `GNUPGHOME` removed on exit, prints nothing of it, mode `0600`):
   ```bash
   (set -euo pipefail; umask 077; G=$(mktemp -d /dev/shm/studio-gpg.XXXXXX); trap 'GNUPGHOME="$G" gpgconf --kill all >/dev/null 2>&1 || true; rm -rf "$G"' EXIT INT TERM
   case "$COPY_PLACE" in *:*) rclone --config "${RCLONE_CONF:-/root/.config/rclone/rclone.conf}" copyto "$COPY_PLACE/$ARCHIVE" "$G/a.gpg" 2>/dev/null;; *) cp "$COPY_PLACE/$ARCHIVE" "$G/a.gpg";; esac
   GNUPGHOME="$G" gpg --batch --no-tty --quiet --import >/dev/null 2>&1
   rm -f "$SESSION_KEY"; install -m 600 /dev/null "$SESSION_KEY"
   GNUPGHOME="$G" gpg --batch --no-tty --show-session-key --output /dev/null --decrypt "$G/a.gpg" 2>&1 | sed -n "s/.*session key: '\([^']*\)'.*/\1/p" | head -n1 > "$SESSION_KEY"
   [ -s "$SESSION_KEY" ])
   ```
   Fetch from Drive (or local), verify, restore, print counts `children guardians rides presses` (expected / actual), and clean up:
   ```bash
   set -euo pipefail; umask 077; WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
   case "$COPY_PLACE" in *:*) RC=(rclone --config "${RCLONE_CONF:-/root/.config/rclone/rclone.conf}"); "${RC[@]}" copyto "$COPY_PLACE/$ARCHIVE" "$WORK/$ARCHIVE" 2>/dev/null; "${RC[@]}" copyto "$COPY_PLACE/$ARCHIVE.sha256" "$WORK/$ARCHIVE.sha256" 2>/dev/null;; *) cp "$COPY_PLACE/$ARCHIVE" "$COPY_PLACE/$ARCHIVE.sha256" "$WORK/";; esac
   (cd "$WORK" && sha256sum --status -c "$ARCHIVE.sha256")
   mkdir -p "$WORK/u" "$WORK/g"; chmod 700 "$WORK/g"
   case "$ARCHIVE" in *.zst.gpg) DEC="zstd -q -d -c";; *) DEC="gzip -d -c";; esac
   GNUPGHOME="$WORK/g" gpg --batch --no-tty --no-default-keyring --override-session-key-fd 3 --decrypt "$WORK/$ARCHIVE" 3<"$SESSION_KEY" | $DEC | tar -xf - -C "$WORK/u"
   for f in db.dump roles.sql; do [ -f "$WORK/u/$f" ] && cp "$WORK/u/$f" "$WORK/$f" || cat "$WORK/u/$f.parts/"* > "$WORK/$f"; done
   docker exec -i "$RESTORE_CT" psql -X -q -w -v ON_ERROR_STOP=1 -h "$PG_SOCK" -U "$PG_USER" -d "$PG_DB" < "$WORK/roles.sql"
   docker exec -i "$RESTORE_CT" pg_restore -h "$PG_SOCK" -U "$PG_USER" -d "$PG_DB" --no-owner --exit-on-error < "$WORK/db.dump"
   python3 -c 'import json,os,subprocess,sys; m=json.load(open(sys.argv[1]))["counts"]["tables"]; ks=("app.child","app.guardian","app.usual_ride","app.press"); e=[m.get(k,0) for k in ks]; q="SELECT json_build_array("+",".join(f"(SELECT count(*) FROM {k})" for k in ks)+");"; g=json.loads(subprocess.check_output(["docker","exec","-i",os.environ["RESTORE_CT"],"psql","-X","-t","-A","-w","-v","ON_ERROR_STOP=1","-h",os.environ["PG_SOCK"],"-U",os.environ["PG_USER"],"-d",os.environ["PG_DB"],"-c",q],text=True)); print(*e,"/",*g); sys.exit(0 if e==g else 1)' "$WORK/u/manifest.json"
   ```
   Afterwards: `rm -f "$SESSION_KEY" && docker stop "$RESTORE_CT"`.

9. **Start dedicated Tailscale, freeze schema, set HTTPS origin, expose address, add login, approve device**:
   The host's own Tailscale is never used for `studio`; always pass `--socket=/run/studio-tailscale/tailscaled.sock`.
   `tailscale --socket=/run/studio-tailscale/tailscaled.sock up --hostname=<name>` prints a sign-in address that the owner opens in his browser.
   ```bash
   sudo systemctl enable --now studio-tailscale.service
   sudo tailscale --socket=/run/studio-tailscale/tailscaled.sock up --hostname=<name>
   HOST=$(sudo tailscale --socket=/run/studio-tailscale/tailscaled.sock status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')
   DB_ENV=(env DATABASE_URL="postgres://studio_app_host@/studio?host=/var/lib/studio/run" STUDIO_MUST_NOT_UNDO=/var/lib/studio-app/must-not-undo.jsonl)
   sudo "${DB_ENV[@]}" python3 -m studio app freeze-schema
   sudo deploy/app-install --do --origin "https://$HOST" --web-dir <web-dir> --copy-settings /etc/studio-copies/copies.json
   sudo "${DB_ENV[@]}" python3 -m studio app address-on
   sudo "${DB_ENV[@]}" python3 -m studio app login-add <login> <person> head
   sudo "${DB_ENV[@]}" python3 -m studio app devices
   sudo "${DB_ENV[@]}" python3 -m studio app device-approve <number>
   ```

## Trial run (optional, instead of step 5)
To try the app before real rows, add `--trial` to step 5; before step 6 run `sudo deploy/app-trial-end` then `sudo deploy/app-trial-end --do --children <N>` (add `--presses <M>` if `app.press` has rows), then run `copies make --kind db` and `copies check` expecting `"newest_whole_generation": "real"`, `"newest_whole_children": 0`.
Notes (남는 것): `destroy` does not remove `rm -rf /var/lib/studio/inbox/` or `rm -rf /var/lib/studio/export/`; shell history and 에이전트 세션 기록과 Docker image `postgres:17` remain.
Intake, phone view, `destroy`, `remove-all`, and `orphans`: see [deploy/README-intake.md](README-intake.md).
