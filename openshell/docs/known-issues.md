# Known issues

This page lists the limits and open problems of the beta, with what to do about each.

## Platforms

### macOS, Arm64 and aarch64

- macOS isn't supported.
- Windows on Arm64 and Linux aarch64 have not been run on real hardware yet.

### The default profile can't be switched on

The switch refuses the default profile. Use another profile.

### Smart App Control (Windows)

The plugin is not tested with Smart App Control on.

Hermes itself has open reports of Smart App Control blocking parts of a source install:
[hermes-agent#148950](https://github.com/NousResearch/hermes-agent/issues/148950),
[hermes-agent#154847](https://github.com/NousResearch/hermes-agent/issues/154847) and
[hermes-agent#125601](https://github.com/NousResearch/hermes-agent/issues/125601).

The sandbox's shell, busybox-w32, is not code-signed.

## Switching on and off

### `sandbox on` from a terminal while the desktop shows the profile

- `hermes -p <profile> sandbox off` in a terminal is followed by the open page, which offers
  **Switch back**.
- `hermes -p <profile> sandbox on` in a terminal, while the desktop shows that profile, is not.
  The window keeps saying that the sandbox is stopping and that the backend is offline, until the
  sandbox is switched off again.

Use the page's own switch to turn the sandbox on.

### A switch-on that ended before it finished

If the command or the app that is switching a sandbox on ends before the profile is marked, the
launcher stops the sandbox and removes its login service.

- What the sandbox changed until then among the settings and files that run on this computer is
  put back without a review. The sandbox's versions are kept in
  `openshell/<profile>/handback/held`.
- If the launcher was killed in the same moment, it does this when the service manager starts it
  again: after 5 seconds on Linux, after 1 minute on Windows, or at the next login.
- If the sandbox cannot be stopped, the profile stays marked. Run
  `hermes -p <profile> sandbox off`.

### A switch-on that failed can leave the profile marked

If a switch-on fails while the launcher does not answer its stop request, the launcher can mark
the profile and be ended before it clears the mark.
Hermes then says that the profile runs elsewhere although no sandbox runs.
Run `hermes -p <profile> sandbox off`.

### A profile that is switched on and whose marker is gone

If the run-elsewhere marker of a switched-on profile is removed, the launcher stops the sandbox
and removes its login service. It puts nothing back.

- Until the review, Hermes on this computer runs the profile with what the sandbox changed.
- The next switch-on lists those changes and asks.
  `hermes -p <profile> sandbox off --revert` or `--keep` answers the list without switching on.

### A sandbox whose launcher has stopped

If the launcher stops by itself, the profile stays switched on for the sandbox, and the page
cannot turn it off.
See [Troubleshooting](troubleshooting.md#the-sandbox-isnt-answering).

### The sandbox's gateway stopped

The plugin starts the gateway and the sandbox again, once. A reply that was streaming is cut.
See [Troubleshooting](troubleshooting.md#the-sandboxs-gateway-stopped).

### The first folder restart is slower

The first restart for a folder grant in a session takes about 15 seconds longer than later ones.

## Windows: the sandbox's programs

### The first switch-on shows only "Starting sandbox…"

Unless `sandbox runtime install` ran before it, the first switch-on downloads and installs the
sandbox's programs, about 100 MB in all. Until it is done, the page and the status bar show only
"Starting sandbox…", with no word of a download.

Wait for it, or run `hermes -p <profile> sandbox runtime install` in a terminal first.
See [Install](install.md#install-openshell).

### A failed download leaves a long notice on the page

If the PC cannot reach `registry.npmjs.org` or `frippery.org` during a switch-on, the switch turns
itself off and the page shows a notice with the terminal's message. It names `wxc-exec.exe` or the
shell, says it "could not be downloaded", and carries the address, the raw error and the name of an
environment variable. The notice stays until you close it, also after a later switch-on worked.

Check the connection, turn the switch on again, and close the notice yourself.
See [Troubleshooting](troubleshooting.md#the-plugin-could-not-install-wxc-exec-or-the-shell).

### A changed program file is replaced without a message

The plugin compares `wxc-exec.exe` and the shell with their pinned sha256 before every use.
A copy that was changed or damaged is downloaded and installed again at the next switch-on.
No message says so, and no log file records it or any other install of the two programs.

To see what is installed now, run `hermes -p <profile> sandbox runtime status`.

### A changed program file is reported as "not installed yet"

`sandbox check` and `sandbox runtime status` report a `wxc-exec.exe` or shell file that no longer
matches its pinned sha256 as if it were missing: `"file": null`, `"installed": false` and the note
"not installed yet: ...". The file is still at its path.
The next switch-on or `sandbox runtime install` installs it again.

## Cards and replies

### `[Sandbox]` notes appear inside your next message

Notes from the plugin (for example that a rule change closed open connections) are shown in your
next message bubble, as if you had typed them. The agent reads them as the plugin's notes.

### "Response stopped" can flash when a paused reply goes on

While the plugin applies your answer to a card, and during a folder restart, the reply shows that
it is continuing. As it goes on, "Response stopped" can show for an instant.
A reply you stopped yourself keeps it.

### A late Allow can take up to about 35 seconds

If the agent has meanwhile hit a second refusal in the same chat (it often tries curl next), your
answer to the first card applies only when the second card's wait ends.
Answer the second card too, or wait.

### Deny on a web tool card covers the tool

After Deny on a "Web extract" card, web extract stays refused for every site in that chat.
The site itself is not denied. When the agent then tries it another way (curl, say), a
**Website access** card asks about that.

### After a Deny, the same chat is not asked again

After a Deny on a site's card, later refused calls for that site in the same chat get no second
card. Each result carries the reason you gave.

### A connection refused outside a tool call is not asked about

A connection that is refused while no tool call is open raises no card.
The next tool call that names that host is asked about the site first.

### A folder refused in a command that did not fail needs its full path

When a command does not fail although a folder was refused (`ls A; ls B`), the **Folder access**
card comes only if the command names the folder by its full path.

A relative path, `~`, a variable or a path that only a script names raises no card. Neither does
a line that says only "No such file or directory". The agent reads the refusal in the command's
output.

### A write from a script or from code is asked for in two cards

When a script, a variable or code the agent runs is refused a write, the refusal does not say that
it was a write. The first **Folder access** card asks for **Read only**. The agent's next try
fails again, and a second card asks for **Read and write**. Each Allow restarts the sandbox.

The second card comes only for a call that failed. Code that catches the error and ends normally
raises none. A file that your own account cannot read raises none either.

### A very long command or result is read in part

The plugin reads the first 32,768 characters of a command to see what it does to each path.
A path that a longer command writes after that point is asked for as **Read only** first.

A path that a call names after its first 262,144 characters, or after its first 4,096 paths, raises
no card when the call did not fail.

Of a result, the plugin reads the first 32,768 characters of the lines that say a path was refused.
A path refused after that point raises no card and has no row in the Activity log.
A single line longer than that is not read.

### Windows: a program that connects without the proxy

A program that connects directly to an address outside this computer, without the sandbox's proxy,
is refused and leaves no record. No card can come for it.

A program that connects directly to one of this computer's own addresses (`127.0.0.1`, `localhost`,
`::1`) reaches the service that listens there, and the connection leaves no record.
[Security](security.md#services-on-this-computer-windows) says what follows for the services on
this computer. A Linux sandbox has its own loopback addresses, so such a connection stays inside it.

## Folders

### A link inside a folder you added

The folder check looks at the folder you add and at the folders above it. It does not look inside
the folder.

- A junction or a symbolic link below the folder that points into a protected folder (your home
  folder, the Hermes data folder, a credential folder) is not found. That holds for a link that was
  there when you added the folder and for one made later.
- On Windows, a program in the sandbox can make a junction in a folder it has read & write access
  to.
- What the sandbox reaches through such a link is decided by OpenShell's sandbox driver.
- Before the launcher opens a path that the sandbox named, it checks that no link on the way leads
  to another computer. A link that is changed between that check and the opening is followed.

Add folders whose contents you know, and give **Read only** where that is enough.

### Windows: a folder on a network share can't be added

The sandbox takes folders on this computer's drives only. A folder on a network share is refused,
by its `\\server\share` path and by a mapped drive letter. Copy the files to a local folder first.

A folder saved under such a path keeps the sandbox from starting, and the message names the
folder. Remove it on the Sandbox page, then add the folder by its drive path.

### Two programs that save a change in the same moment

The Sandbox page and `hermes sandbox on` in a terminal each save a profile's folders and
destinations. Two programs that save within the same moment do not see each other's change: the
later one is kept, and the other program can answer with an error. The page then shows the lists
as they are saved. Make the missing change again.

When the restart for a folder you allowed from a card fails, the launcher puts the folder list back
as it was when you answered the card. A folder change made on the page in between is undone with it.

## Keys and providers

### Keys set from a terminal

A key set with `hermes config set` for a profile whose sandbox is on does not stay.
The launcher puts the profile's `.env` back as it was and keeps the changed file in
`openshell/<profile>/quarantine`. The command itself reports success.

Save keys on the Sandbox page or the desktop's Keys page, or switch the sandbox off first.

### Keys that stay on this computer

Keys for image, video, speech and browser tools, tokens of MCP servers and keys of memory
providers are not handed to the sandbox. Those tools report a missing key there.

### Providers that are not available in the sandbox

Some providers cannot work in a sandbox. The Sandbox page names each one before the switch, and
the switch stays off while the profile's model uses one.
The list is in [API keys and providers](credentials.md#providers-that-work-in-the-sandbox).

### A fallback or auxiliary model on this computer (Linux)

In a Linux sandbox only the profile's main model is pointed at this computer.
A fallback or auxiliary model at `127.0.0.1` or `localhost` does not answer there.

### A model server on another computer that takes no key

The launcher opens a model server without a key only on this computer.
For a server on another computer the Sandbox page's "Network" section says "Blocked" until its
address is among the allowed destinations.

### Nous Portal on an inference address of your own

For a Nous Portal model, Hermes inside the sandbox asks Nous's own inference address.
An address set with `NOUS_INFERENCE_BASE_URL` in the profile's `.env` is used on this computer and
is not handed in. Such a profile's Nous Portal model does not answer in the sandbox.

### A message sent as the local model server stops

The launcher looks at the local model server every 5 seconds. A message sent after the server
stopped and before that look stays without a reply while Hermes in the sandbox retries the
server's address. Stop the reply and send the message again.

### Local Models page: add, delete and choose a model with the sandbox off

While the sandbox is on, the Local Models page does not download, add or delete a model, and it
does not choose a model for the profile. Each of these controls says to turn the sandbox off first.
Hermes restarts the model server after such a change from the process that made it. Where another
Hermes process runs the server, that would start a second server.

### Local Models page: a download started before the switch is not shown

While the sandbox is on, the Local Models page lists the installs that the launcher runs. A download
or an install that Hermes started before you turned the sandbox on keeps running and is not listed.
The model appears in the list once its download is complete.

### A model server started while the sandbox is on stops at the switch-off

A server you start on the Local Models page while the sandbox is on belongs to the launcher. It
stops when you turn the sandbox off, and an engine install that still runs ends there.
Start the server or the install again on the Local Models page.

### The Local Models page cannot stop a server another Hermes process runs

While the sandbox is on, the page's switch does not stop a server that another Hermes process
started. It answers "Another Hermes process owns this server, or its ownership could not be
verified". Turn the sandbox off for this profile, then stop the server.

## Sign-ins

### Sign in with the sandbox off

Signing in or out of a provider is refused while the sandbox is on.
See [Provider sign-ins](sign-ins.md#sign-in-with-the-sandbox-off).

### A reply that is streaming when a sign-in must be renewed

The launcher renews a sign-in between replies. On Linux, if replies stream until shortly before
the token expires, the renewal cuts the reply that is streaming. Hermes asks the model again by
itself, and the chat shows no error.

See [Sign-in renewal](sign-in-renewal.md#a-reply-that-is-streaming-when-a-renewal-is-due).

### A sign-in that the provider no longer renews

The Sandbox page says "Sign-in expired", and a notice says the same once, whichever page is open.
Turn the sandbox off, sign in, turn it on.

A message sent after the sign-in ended can show Hermes's "Provider temporarily unavailable" and
retry for several minutes before it fails.
See [Sign-in renewal](sign-in-renewal.md#a-sign-in-that-the-provider-no-longer-renews).

### A provider that answers a renewal with a token that does not last

The launcher limits how often it asks a provider to renew a sign-in. A sign-in whose renewal was
tried 150 times within an hour is left alone until the sandbox is turned off and on, and the page
shows "Sign-in expired" for it.
See [Sign-in renewal](sign-in-renewal.md#how-often-the-launcher-asks-a-provider).

## Credential files

### Speech with a key of its own

The launcher hands the sandbox a key only for the addresses of the profile's models and of the
tools it knows. A speech key is not among them: `tts.openai.api_key`, `stt.openai.api_key` or
`voice.live.api_key`, once moved to `.env`. Text to speech and speech to text that need such a key
do not work inside the sandbox. Use them with the sandbox off.

### A copy of a credential file that is not found

- A copy made at the top of the profile folder while the sandbox is on is found within about a
  second, and the sandbox restarts. Until that restart is done, the sandbox can read the copy.
- `hermes update` writes such a copy when it migrates the settings: `.env.bak-` and the time.
  Switch the sandbox off before you run `hermes update`.
- Only the top of the profile folder is looked at. A copy in a folder below it is not found.
- The folders Hermes itself writes copies into are hidden as a whole from the start of the
  sandbox: `state-snapshots`, `backups` and `backend_migration`. A link or a file that appears
  under one of these names while the sandbox is on is moved to the quarantine folder within about a
  second, and a copy that Hermes writes in that second goes where the link leads.
- A copy is known by its name: the file's name with something after it (`.env.save`,
  `auth.json.bak`) or an editor's own name for it (`.env.swp`). A copy under another name, such as
  `auth - Copy.json` or `my-keys.txt`, is not found.
- In `config.yaml`, a secret under a name that does not say so and without a known shape is not
  found, for example a plain string in an MCP server's `env`.
- Under a name such as `key` or `signing_key`, a secret is found only when it looks like one. A pass
  phrase made of words is not found there.

### Linux: a credential file replaced by hand

A program that renames a new file over a credential file at the top of the profile folder puts a
plain file where the launcher's link was. Examples are an editor that saves by rename, and `mv`.
The files concerned are `.env`, `.op.env`, `auth.json` (when it is not a stand-in) and the other
credential files there.

- The sandbox can read that file until the launcher looks again, which it does four times a
  second. Then the file is moved to the quarantine folder and the link is put back.
- Hermes's own writers are not affected.

Switch the sandbox off before you edit or replace a credential file by hand.

### `auth.json` that is a link of your own

When `auth.json` at the top of the profile folder is your own symbolic link to a file elsewhere,
the launcher moves the link to the quarantine folder at switch-on and puts its own under the name.
The review at switch-off lists `auth.json` as replaced under "Always reverted", and the switch-off
puts your link back.

### Linux: a credential store that first appears while the sandbox runs

`.env`, `.op.env`, `auth.json.corrupt` and, for a profile without a sign-in the sandbox can use,
`auth.json` are hidden even when they don't exist at the start.

So are the folders `state-snapshots`, `backups` and `backend_migration`. The launcher makes each
of them that is absent, as an empty folder, and leaves it in the profile. A snapshot or a backup
that Hermes writes there while the sandbox runs is hidden and stays where it is at switch-off.

Any other credential store that does not exist when the sandbox starts and is created on this
computer while it runs can be read inside until the sandbox stops.
It is then moved to the quarantine folder.

Create such a file with the sandbox off.

### Linux: a snapshot or backup folder removed while the sandbox runs

`state-snapshots`, `backups` and `backend_migration` are hidden by a mount on the folder. A folder
that is removed on this computer loses that mount. When it is made again, by hand or by the next
`hermes backup --quick`, the sandbox can read it until the launcher finds it and restarts the
sandbox, within about a second.

The review at switch-off lists the folder that was made again under "Always reverted". The folder,
with what Hermes wrote into it, is then kept in `openshell/<profile>/handback/held`.

Remove such a folder with the sandbox off.

### Windows: a first snapshot taken while the sandbox is on

The sandbox cannot open `state-snapshots`, `backups` or `backend_migration`, whether or not the
folder exists when the sandbox starts.

A folder among them that the profile did not have at switch-on and that Hermes makes while the
sandbox is on is listed under "Always reverted" in the review at switch-off. The folder, with the
snapshot in it, is then kept in `openshell/<profile>/handback/held`.

Take the first snapshot of a profile with the sandbox off.

### Windows: names and sizes

A hidden credential file cannot be opened inside the sandbox, but its name and size can be seen
there.

## Review at switch-off

### Large files in the review

The launcher keeps a copy of each script, hook file and named program for Revert only up to 8 MB a
file and 128 MB in all. A larger file that the sandbox changed is listed as "No copy kept".
See [Review changes at switch-off](switching-off.md#limits).

### The files an MCP server runs

The review compares the folders an MCP server runs from: the folder of its program, its `cwd`, and
the folders its `env` lists in `PATH`, `PYTHONPATH` and `NODE_PATH`. Revert turns a server off
whose files changed. It keeps no copy of those files and puts none back.

A folder that an argument names is compared in two cases. One is the value of `--directory`,
`--project`, `--cwd`, `--prefix`, `--dir` or `-C`. The other is the first argument of `python`,
`py`, `node`, `bun` or `deno` that is no option, when it names a folder.

The same is compared for a shell hook: the folder of each file its command names. For a cron job
it is the job's `workdir`, and the folder of its interpreter and of its script when the job names
them by a full path. Revert takes the hook's approval out of `shell-hooks-allowlist.json` and
pauses the job.

Revert cannot turn a shell hook off while `hooks_auto_accept` is on in `config.yaml`: Hermes then
runs every hook without its approval. The hook's row is left as it is. The same holds for a
Hermes that was started with `--accept-hooks` or with `HERMES_ACCEPT_HOOKS` set.

The review does not compare:

- files a server loads from outside those folders: a `node_modules` folder further up, data
  files, a folder that any other argument names (the folders a filesystem server works in);
- a folder you add while the sandbox is on, until the next switch-on;
- files a shell hook or a cron job's script loads from a folder that no setting of the hook or
  the job names.

A folder with more than 20,000 entries, a server with more than 8 such folders, and more than
40,000 entries or 256 MB in all are not read. The server's row then says "too many files to
compare" at every switch-off. A server whose folder is reached through a link is a row at every
switch-off too.

A `.venv` or a `node_modules` folder beside the server is part of the server's folder and is
compared with it, up to 20,000 entries. A larger one is a row at every switch-off.

Bytecode that Python wrote beside a server's, a hook's or a job's files while the sandbox was on
is a row of its own, "bytecode written in the sandbox". Revert moves it out and leaves the
server, the hook or the job on. Python writes it again.

A Python MCP server that runs in the sandbox from a folder it can write to writes bytecode there:
Hermes does not hand `PYTHONDONTWRITEBYTECODE` to a server. So this row can come at a switch-off
where nothing was edited.

For a server whose program sits at the top of the profile folder, the review compares the files
at the top of the profile and nothing below. A file Hermes itself writes there in a session
then counts as a change.

`hermes mcp test <name>` starts the server it names even while that server is turned off.
Look at the files before you test it.

A session that ended without a review is reviewed at the next switch-on.
Until then Hermes on this computer runs what the profile holds.

### Windows: a link that Revert cannot make again

Revert makes a link again that the profile had at switch-on and the sandbox changed or removed.
On Windows a symbolic link needs a right that most accounts do not have. A link to a folder is then
made as a junction. A link to a file, or a link with a relative target, is not made: the message
names the link and its target, and you create it yourself.

### A setting saved in the instant Revert or a key move replaces the file

Revert reads `config.yaml` again right before it replaces the file, so a setting another Hermes
command saves while Revert runs stays. A save that lands in the instant between that look and the
replacement is lost: Hermes has no lock for `config.yaml` that both commands take.

The move of a key to `.env` reads `config.yaml` and `.env` again in the same way before it writes
each, and a setting or a variable saved in that instant is lost in the same way.

Reminders are edited under Hermes's own lock for `cron/jobs.json`. The same instant exists for them
only when another command holds that lock for more than five seconds.

### A next run that moved within one step of its schedule

The review reads the next run of a cron job against its schedule. A next run later than the recorded
one is a row only when it lies past the next time the schedule gives from now. Up to that time the
review cannot tell the sandbox's move from the scheduler's own.

On a calendar schedule the review allows two more hours, for a zone that moves its clock.
A job that Hermes holds back while a provider's usage limit is reached can be listed with
"changed (next_run_at)". Keep it, or revert it: the next run then follows the schedule again.

### Permissions that the review does not compare

On Linux the review compares the permissions of scripts, hook files, programs and the folders that
hold them. It does not compare those of `config.yaml` and `cron/jobs.json`, of env files and
credential stores, of skills, memories and `SOUL.md`, or of the files inside an MCP server install.
Hermes sets the permissions of the `hooks` folder itself whenever it starts, so those are not compared.

Revert writes `config.yaml` and `cron/jobs.json` with the permissions they had at switch-on whenever
it changes one of them. On Windows the review compares no permissions.

### A sandboxed agent can turn usage sharing on

A sandboxed agent can edit its own profile's `config.yaml` and so turn usage sharing on.
That opens `telemetry.nousresearch.com` on port 443 and nothing else.
See [Security](security.md#usage-data-shared-with-nous).

## Website rules in spec.yaml

### A rule of your own is not shown on the page

A rule that you wrote or changed in `spec.yaml`, and that the page does not list as a
destination, applies while the sandbox is on. The Sandbox page shows no row for it.
See [How it works](how-it-works.md#website-rules-in-specyaml) for the rules the page lists.

### A pattern that looks like the page's own

A rule under a name the page makes, whose programs all end in `/python-*/python.exe` or
`/python-*/bin/python3*`, counts as the page's rule whatever folder the pattern names.
Hermes binds it to its own interpreter. Give a rule for another Python a name of your own.

### A rule that OpenShell does not accept

Hermes sends a rule of your own to OpenShell as written and checks only its shape.
A rule that OpenShell does not accept keeps the sandbox from starting.
Correct the rule in `spec.yaml`, or remove it.
