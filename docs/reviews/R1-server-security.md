# R1: Security review of the dashboard server

Scope: `server.ts` (939 lines), `serverAuth.ts` (97) and `serverJmapSecurity.ts` (389),
as of `main` at `12921cb` (8 December 2026). Method: read the code, then ran the server
with Node 22 against a workspace containing a real mail2mail audit log and sent requests
with `curl` and the test suite.

## Summary

| ID | Finding | Severity | Status |
| --- | --- | --- | --- |
| 1 | Audit and JMAP logs readable without authentication | High | Mitigated here (2, 3); full fix is R1a |
| 2 | Server listened on all network interfaces by default | High | Fixed here |
| 3 | No Host header check, so DNS rebinding could read the logs | High | Fixed here |
| 4 | JMAP proxy forwards any method, including writes and deletes | Medium | R1b |
| 5 | TypeScript server tests are not run in CI | Medium | R1c |

What is done well: bearer tokens are compared in constant time and refused when no
token is configured; file paths are resolved with `realpath`, confined to the
workspace, and hidden folders are blocked; the JMAP proxy only targets the configured
server's origin, refuses redirects, and times out after 15 s; configured tokens are
redacted from stored telemetry events and from proxy error responses.

## 1. Logs readable without authentication (High)

`GET /api/jmap-logs`, `/api/jmap-logs/content`, `/api/batch-queues` and
`/api/batch-queues/content` need no token (`server.ts`, routes registered in
`createApp`). The content endpoint returns any `.jsonl` or `.log` file under the
workspace. mail2mail's own `--audit-log` output is a `.jsonl` file that records each
message's subject, sender, recipients and output path.

Observed: with `MAIL2MAIL_API_TOKEN` set, a request without a token listed
`migration_audit.jsonl` and returned it in full, including a test message's subject
("Biopsy results and invoice 4471") and sender. Only the JMAP endpoints answered 401.

For mail covered by privacy rules such as PHIPA, subjects and addresses can themselves
be personal health information.

The dashboard (`src/App.tsx`) calls these endpoints without a token, so requiring one
changes how the dashboard authenticates. That is item R1a. Findings 2 and 3 limit the
exposure to the local user in the meantime.

## 2. Listening on all interfaces (High, fixed)

`app.listen(PORT, '0.0.0.0')` exposed the endpoints above to every machine on the
same network, such as shared office or café Wi-Fi.

Fix: the server listens on `HOST`, default `127.0.0.1`. Setting `HOST` to another
address still works, prints an `[INFO]` notice, and `logsAuth` automatically requires
Bearer authentication for log and batch-queue endpoints (as well as when
`MAIL2MAIL_REQUIRE_AUTH_FOR_LOGS=1` or the request `Host` header is non-loopback).
Verified by starting the real entry point: it reported
`listening on http://127.0.0.1:3998`.

## 3. DNS rebinding (High, fixed)

The server accepted any `Host` header. A web page on an attacker's domain can rebind
that domain to 127.0.0.1 and then read the unauthenticated endpoints through the
user's own browser, even when the server only listens locally.

Observed before the fix: a request with `Host: attacker.example` received the full
audit log.

Fix: requests are refused with 403 unless the Host name is `localhost`, `127.0.0.1`,
`::1`, or listed in `MAIL2MAIL_ALLOWED_HOSTS` (or the new `allowedHosts` option).
Verified: the same request now gets 403, and a local dashboard request still gets 200.
The test for bracketed IPv6 (`[::1]:3000`) caught a parsing bug during this work,
fixed before commit.

## 4. JMAP proxy forwards any method (Medium)

`validateJmapMethodCalls` (`serverJmapSecurity.ts:352`) checks the shape of each
method call but not the method name, so `Email/set` with `destroy`,
`EmailSubmission/set` and similar calls are forwarded with the server's stored JMAP
token. The endpoint requires the API token, so this is not open to anonymous users,
but the server is described as an analytics viewer and a leaked API token would allow
mail to be sent or permanently deleted. Recommendation: allow only read methods
(`*/get`, `*/query`, `*/changes`, `*/queryChanges`) unless an explicit option enables
writes. Item R1b.

## 5. Server tests not run in CI (Medium)

`tests/server.test.ts` and the `src/utils` tests run with `npm run test:ui-logic`, but
`.github/workflows/ci.yml` runs only the Python suite, so a regression in the
protections above would not be caught. Item R1c.

## Test results

- `npx tsx --test tests/server.test.ts`: 12 passed. The 3 new tests (foreign Host
  headers refused, `allowedHosts`, Host parsing) fail on the old `server.ts`.
- `npx tsx --test src/utils/*.test.ts`: 52 passed.
- `npx tsc --noEmit`: no errors.
- Python suite: unchanged.
