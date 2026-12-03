# Activity log

This page describes the Sandbox page's **Activity** tab: where its rows come from and how its
export maps to OCSF.

The tab is one live timeline of a profile's sandbox, newest first. It shows what the sandbox
allowed and refused, and has:

- filters: All, Network, Files, Decisions; Denied only; a period;
- the enforcer's policy history, with Restore. It answers for a running sandbox only, and Restore
  brings back a revision's network rules: folders are fixed at start;
- an export of the rows shown as OCSF JSON Lines (**Export OCSF JSON…**).

The log is kept on the host. Its history stays readable across stops, restarts and switch-offs,
also while the profile runs without the sandbox.

## Sources

- **Network** (connections and HTTP requests, allowed and denied, policy loads, findings):
  OpenShell's audit (OCSF).
- **Files** (refused reads and writes, and the file tools' writes): Hermes's tool results in the
  profile's `state.db`, only while the sandbox ran.
- **Decisions** (answers to the in-chat access cards, their outcome, removed grants): the
  launcher's card log.
- **Sandbox started / stopped**: the launcher.

OpenShell logs no per-file events, so file rows come from what the agent's own tools reported.
A file the agent changed through the terminal (for example `echo > f`) shows only if a refusal
was reported.

A folder refused inside a command that did not fail has no file row. The answer to its
**Folder access** card shows under Decisions.

## What the timeline leaves out

The archive keeps everything. The timeline shows allowed or denied connections and requests,
policy loads and rejections, and findings. OpenShell's relay plumbing and its startup
configuration records stay in the archive only. OpenShell logs one HTTP request once per engine:
the timeline shows one row, and the export keeps both records.

## Links to chats

- File and decision rows carry their chat.
- A network row links to a chat only when exactly one chat had a turn running at that moment.
  Otherwise it has no link.

## OCSF mapping (schema 1.8.0)

| Row | Class | Activity | Notes |
|---|---|---|---|
| Network (Linux) | OpenShell's record, verbatim | as logged | |
| Network (Windows) | NET 4001 Network Activity, HTTP 4002 HTTP Activity, SSH 4007, PROC 1007, FINDING 2004, CONFIG 5019 Device Config State Change | NET: Open 1, Close 2, Reset 3, Fail 4, Refuse 5, Traffic 6, Listen 7; HTTP: by method (Get 3, Post 6, ...); else Other 99 | Converted from the shorthand: `action`/`disposition` (Allowed 1 / Denied 2, Blocked), `status`, `status_detail` (OpenShell's reason), `firewall_rule` {name, type: engine}, `actor.process.name` (the program; pid as logged, 0 on Windows), `dst_endpoint` (domain or ip, port), `http_request` {http_method, url}. `metadata.product` OpenShell Sandbox Supervisor; `metadata.log_source` `openshell logs (shorthand)`; the original line in `unmapped.shorthand` |
| Files | 1001 File System Activity | Read 2, Update 3 | `action` Denied (refusal) or Allowed (file tool write), `file` {path, name}, `actor.app_name` Hermes Agent, `status_detail` the refusal line from the tool result, `unmapped.hermes` {profile, chat, tool, message_id, access}; product Hermes Agent |
| Decisions | 3005 User Access Management | Assign Privileges 1 (allowed until the sandbox is switched off / always), Revoke Privileges 2 (a grant removed on the Sandbox page), Other 99 "Deny" | `user` = the profile whose access changed, `actor.user` = the OS user who answered, `privileges` [`network:<host>:<port>` or `files:<access>:<path>`], `resource`, `unmapped.hermes` {chat, choice, label, card, program, reason, status, request_id, ...} |
| Sandbox started / stopped | 6002 Application Lifecycle | Start 3, Stop 4 | `app` {name: Hermes sandbox, uid: sandbox name} |

Every record has `class_uid`, `category_uid`, `activity_id`, `type_uid` (= class × 100 +
activity), `time` (ms), `severity_id` and `metadata` {version, product, uid, log_source}.
Records are oldest first.
