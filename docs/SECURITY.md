# Studio Core Security

## Who can read what

All domain tables enforce PostgreSQL Row-Level Security (`ENABLE ROW LEVEL SECURITY`), and views (`claim_state`, `gaps`) use `security_invoker = true`. Direct writes are revoked from every non-owner role; writes happen only through `SECURITY DEFINER` actions.

| Role | `branch` | `person` / `claim` | `guardianship` / `consent` | `action_log` | `outbox` |
| --- | --- | --- | --- | --- | --- |
| `owner` | All branches | All in DB | All in DB | All in DB | All in DB |
| `manager` | Own branch | Own branch | Own branch | Own branch | Own branch |
| `desk` | Own branch | Own branch | Own branch | Own actions | Own branch |
| `teacher` | Own branch | Self only* | Self only* | Own actions | None |
| `guardian` | Own branch | Self + active wards | Self + active wards | Own actions | None |
| `agent` | Own branch | Self only | None | Own actions | None |
| Unauthenticated / forged | None (0 rows) | None | None | None | None |

*\*Domain migrations (Package B) add permissive policies for a teacher's assigned students.*
`studio_auth.*` (`runtime_secret`, `auth_token`, token minting) is unreadable and uncallable by `studio_app` and all six roles.

## Session integrity (anti-forgery)

`sign_in(token, local, application)` verifies `sha256(token)` against `studio_auth.auth_token` and sets `app.person_id`, `app.role`, `app.branch_id`, `app.token_id`, `app.application`, and `app.session_sig = sha256(runtime_secret | pg_backend_pid | token_id | person_id | role | branch_id | application)`. Every helper (`current_person_id`, `current_app_role`, `current_branch_id`) re-checks the signature, PID, active token, and unmerged person. Any forged `SET app.*` yields `NULL` (0 rows, actions raise `28000`).

## What a stolen `studio_app` password can and cannot do

- **Cannot do:** Read any row of `branch`, `person`, `guardianship`, `consent`, `claim`, `action_log`, `outbox`, or `gaps` (0 rows without a valid user token); mint or read tokens (`studio_auth` is revoked); forge `app.role` or `app.person_id`; execute any action; or directly write any table (`NOBYPASSRLS` + zero DML grants).
- **Can do:** Connect to PostgreSQL, read `needed_fact`, `ontology_meta`, and `pg_catalog`, exhaust connections/CPU (DoS), or call `sign_in(token)` if the attacker *also* steals a user's plaintext session token.
- **Mitigation:** Rotate `studio_app` password immediately, keep PostgreSQL on private networking only, and revoke compromised user tokens via `studio_auth.revoke_token`.
