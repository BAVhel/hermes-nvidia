# Set up Windows

This page lists what a Windows PC needs before the sandbox can run: the Windows version to check,
and the two programs the plugin installs for you.

Run the commands in PowerShell as your normal user. No administrator rights are needed.

## Check the Windows version

```powershell
Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' | Select-Object DisplayVersion, CurrentBuild, UBR
```

| `CurrentBuild` | Windows 11 release | Lowest `UBR` | Update |
|---|---|---|---|
| 26100 | 24H2 | 9550 | KB5124010 (September 2026) |
| 26200 | 25H2 | 9550 | KB5124010 (September 2026) |
| 26300 | 26H2 | 9550 | KB5124010 (September 2026) |
| 28000 | 26H1 | 3086 | KB5124006 (September 2026) |

If `UBR` is lower, install every update in Settings > Windows Update and restart.
Windows 10, Windows 11 releases older than 24H2 and Windows Server are not supported.

## MXC and the sandbox's shell

On Windows the sandbox needs two more programs.
The plugin downloads, checks and installs both itself.

| Program | What it is for | Where it comes from | What is checked |
|---|---|---|---|
| `wxc-exec.exe` | MXC, which starts the sandbox | Microsoft's MXC SDK package 1.0.1 on the npm registry (`registry.npmjs.org`, about 38 MB). Only `wxc-exec.exe` for the PC's architecture is kept. | The package's pinned integrity value, the file's pinned sha256, and a valid signature by Microsoft Corporation |
| `busybox64u.exe` (on Arm64 `busybox64a.exe`) | The sandbox's shell, because Git Bash can't start inside MXC | `frippery.org/files/busybox/` (under 1 MB) | The file's pinned sha256. busybox-w32 is not code-signed. |

Both are installed by the commands you run anyway: `hermes -p <profile> sandbox runtime install`,
or the first switch-on, which installs whatever is missing. A download that cannot be made stops
the switch with its message before anything is started.
See [Install](install.md#install-openshell) for what a first switch-on downloads and shows.

If the install of one of the two programs fails, see
[Troubleshooting](troubleshooting.md#the-plugin-could-not-install-wxc-exec-or-the-shell).

## See which files are used

`hermes -p <profile> sandbox check` and `sandbox runtime status` print the same `programs` object,
with one row for `wxc-exec` and one for `busybox`.

| Field | Meaning |
|---|---|
| `file` | The file the launcher uses now, or `null` |
| `source` | `pinned install` (the plugin's own copy), a variable, `spec` or `PATH` |
| `note` | `not installed yet: ...` when the plugin's copy is missing or does not match its pin |
| `signature`, `signer` | What Windows says of the file in use |

## Use a copy of your own

`OPENSHELL_WXC_EXEC_PATH` and `OPENSHELL_BUSYBOX` are optional. Leave them unset to use the
plugin's own copies. The launcher takes the first of these that names a file:

1. The profile's saved `hermes sandbox serve --wxc-exec PATH` or `--busybox PATH`.
2. The variable, set to the full path of a file that exists.
3. The plugin's own copy.

What to know about a copy of your own:

- The file is used as it is. The installer checks neither its hash nor its signature, and the
  plugin does not install its own copy of that program.
- The launcher still checks a `wxc-exec` of your own before it uses it: it must be MXC 1.0 or
  newer and built for the PC's architecture.
- A variable that names a file that does not exist is skipped, and the plugin's own copy is used.
- A `wxc-exec` or busybox that merely sits on `PATH` is not used on a PC the plugin has a pinned
  build for.
- A changed variable takes effect in the desktop app and in a terminal after a restart, and in a
  running sandbox after it is switched off and on.

## Remove the Windows prerequisites

When you uninstall the plugin:

1. Run `sandbox gateway remove` and then `sandbox runtime remove`, as
   [Uninstall](install.md#uninstall) shows.
   `runtime remove` removes the two programs together with OpenShell.
2. Delete `C:\var\log\openshell*.log`.
