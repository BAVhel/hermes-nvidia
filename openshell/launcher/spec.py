"""The sandbox spec and outer token, both host-only (under the launcher's state dir).

spec.yaml::

    port: 47811            # fixed outer loopback port the desktop connects to
    driver: openshell      # the only driver (OpenShell on every OS)
    wxc_exec: C:/...       # Windows, optional: your own wxc-exec (MXC 1.0 or newer); else OPENSHELL_WXC_EXEC_PATH,
                           # else the one the plugin installs (windows_programs.py)
    busybox: C:/...        # Windows, optional: your own busybox-w32 for the sandbox's shell; else
                           # OPENSHELL_BUSYBOX, else the one the plugin installs
    openshell:             # openshell driver only; every key optional (see openshell_driver.config_from_spec)
      gateway: hermes-gw   # registered gateway (mTLS required); else OPENSHELL_GATEWAY, else the active one
      config_home: ~/.config   # XDG_CONFIG_HOME holding openshell/gateways/<gateway>
      cli: /usr/local/bin/openshell
      image: hermes-agent:openshell
    egress: deny           # deny | allow (all internet: no OpenShell engine has it, so the drivers refuse it)
    policy:                # the stored sandbox configuration: an OpenShell sandbox policy, every OS
      version: 1
      filesystem_policy:   # the user's folders; the launcher adds the profile home, the Hermes runtime
        read_write: [C:/Users/me/Hermes]   # and the credential deny list per launch
        read_only: []
        # deny: [...]      # optional extra paths to hide. Windows hides them with the launcher's own
                           # through driver_config.mxc.denied_paths and never sends this key to OpenShell.
      network_policies:    # websites and addresses. The page writes one rule per destination, under the name
        hermes_site_api_example_com_443_<hash>:   # hermes_<kind>_<target>_<port>_<hash> (openshell_driver.rule_name),
          name: hermes_site_api_example_com_443_<hash>   # with an endpoint that holds the address alone and
          endpoints: [{host: api.example.com, port: 443}]   # the programs ``hermes_binaries`` gives: each driver
          binaries: [{path: <Hermes's interpreter>}]   # binds such a rule to the interpreter it runs.
                           # Under such a name, one other program makes the rule a destination for that program,
                           # and settings a person wrote on an endpoint reach the sandbox beside the interpreter
                           # the driver binds. A rule with any other text, and a rule under another name (an
                           # approved request), is kept and reaches the sandbox as written.

In memory, ``load_spec`` also gives the page's view of the policy (``folders`` and ``network``:
``{egress, allow: [{host|cidr, port[, binary]}], approved: {name: rule}}``); ``save_spec`` writes the
view back into the policy, keeping what the view does not model (other sections, deny paths, the full
text of every rule still listed). A spec saved before the policy format (``folders``/``network`` keys)
is read once and rewritten on the next save.
"""
from __future__ import annotations

import copy
import ipaddress
import os
import re
import secrets
import socket
import threading
from pathlib import Path

from .layout import LayoutError, ProfileLayout, validate_folder

_ACCESS = ("ro", "rw")
_EGRESS = ("deny", "allow")
# The refusal of "all internet" for a driver that has no such rule, wherever the setting is made.
NO_ALL_INTERNET = "This sandbox has no rule for all internet access; add the websites it needs."
MAX_FOLDERS = 32
MAX_ALLOWS = 64
MAX_HOST = 253  # the longest host name there is; a destination's host or address block is never longer
_LABEL_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")


def default_driver() -> str:
    # OpenShell on every OS: keys reach the sandbox only as provider placeholders.
    return "openshell"


# Launcher settings stored beside the policy (not sandbox configuration).
_SETTINGS = ("port", "driver", "wxc_exec", "busybox", "openshell")


def default_spec() -> dict:
    return {"port": None, "driver": default_driver(), "wxc_exec": None, "busybox": None, "openshell": {},
            "folders": [], "network": {"egress": "deny", "allow": []}, "policy": None}


def load_spec(layout: ProfileLayout) -> dict:
    import hermes_yaml

    spec = default_spec()
    if layout.spec_path.is_file():
        data = hermes_yaml.safe_load(layout.spec_path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise LayoutError(f"{layout.spec_path} is not a mapping")
        spec.update({k: v for k, v in data.items() if k in _SETTINGS})
        if data.get("policy") is not None:
            try:
                folders, network = view_from_policy(data["policy"])
            except LayoutError as exc:
                raise LayoutError(f"{layout.spec_path}: {exc}") from None
            network["egress"] = str(data.get("egress") or "deny").lower()
            spec.update(folders=folders, network=network, policy=data["policy"])
        else:  # saved before the policy format: read once, rewritten as a policy on the next save
            spec.update({k: data[k] for k in ("folders", "network") if data.get(k) is not None})
    return spec


def save_spec(layout: ProfileLayout, spec: dict) -> None:
    """Write the launcher settings and the policy (the view folded back into the stored document)."""
    import hermes_yaml

    doc = policy_document(spec)
    check_policy_document(doc)
    out = {k: spec.get(k) for k in _SETTINGS}
    out["egress"] = network_policy(spec)["egress"]
    out["policy"] = doc
    layout.state_dir.mkdir(parents=True, exist_ok=True)
    tmp = layout.spec_path.with_suffix(".tmp")
    tmp.write_text(hermes_yaml.safe_dump(out, sort_keys=False, width=YAML_WIDTH), encoding="utf-8")
    os.replace(tmp, layout.spec_path)
    spec["policy"] = doc


def parse_folder_arg(raw: str, layout: ProfileLayout) -> dict:
    """``PATH`` or ``PATH:ro`` / ``PATH:rw`` (default rw); a drive-letter colon is part of the path.
    A relative PATH is taken from the current directory (the CLI's; the HTTP routes demand full paths)."""
    path, access = raw, "rw"
    head, sep, tail = raw.rpartition(":")
    if sep and tail.lower() in _ACCESS and head:
        path, access = head, tail.lower()
    return {"path": str(validate_folder(str(Path(path).expanduser().absolute()), layout)), "access": access}


def checked_folders(spec: dict, layout: ProfileLayout) -> list[dict]:
    out = []
    for entry in spec.get("folders") or []:
        access = str(entry.get("access", "rw")).lower()
        if access not in _ACCESS:
            raise LayoutError(f"folder access must be ro or rw: {entry}")
        out.append({"path": str(validate_folder(str(entry["path"]), layout)), "access": access})
    return out


def ensure_token(layout: ProfileLayout, *, rotate: bool = False) -> str:
    """The outer token: minted once and kept so a client's stored copy survives restarts. Lives only
    in the host state dir, which no sandbox is granted."""
    layout.state_dir.mkdir(parents=True, exist_ok=True)
    if not rotate and layout.token_path.is_file():
        token = layout.token_path.read_text(encoding="utf-8").strip()
        if len(token) >= 32:
            return token
    token = secrets.token_urlsafe(32)
    fd = os.open(layout.token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token + "\n")
    return token


def free_loopback_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def network_policy(spec: dict) -> dict:
    net = spec.get("network") or {}
    egress = str(net.get("egress", "deny")).lower()
    if egress not in _EGRESS:
        raise LayoutError(f"network.egress must be deny or allow, not {egress!r}")
    allow = [_saved_rule(r) for r in net.get("allow") or []]
    out = {"egress": egress, "allow": allow}
    approved = net.get("approved") or {}
    if not isinstance(approved, dict):
        raise LayoutError("network.approved must be a mapping of rule name to rule")
    if approved:
        out["approved"] = {str(k): v for k, v in approved.items()}
    return out


def _saved_rule(rule: dict) -> dict:
    if rule.get("host"):
        out = {"host": str(rule["host"]).strip().lower(), "port": int(rule["port"])}
        if rule.get("binary"):
            out["binary"] = str(rule["binary"])
        return out
    return {"cidr": str(rule["cidr"]), "port": int(rule["port"])}


# -- edits from the settings page (validated here, on the host, whatever the client checked) ---------

# One writer at a time in this process reads the saved spec, changes it and saves it, so an edit is applied to
# the lists the file holds at that moment and never to a copy read before another edit was saved.
_SPEC_WRITES = threading.RLock()
_CHANGES = ("add", "remove", "set")
ONE_FOLDER_CHANGE = ('Expected one change: {"add": {"path": ..., "access": ...}}, {"remove": {"path": ...}} or '
                     '{"set": {"path": ..., "access": ...}}.')
ONE_NETWORK_CHANGE = 'Expected one change: {"add": {...}}, {"remove": {...}} or {"set": {"egress": ...}}.'
SHOWN_CHARS = 80  # the most of a client's own text a refusal repeats
MAX_PROGRAM = 4096  # the longest path a destination's program has (as a folder path, layout.PATH_CHARS)


def _shown(text: str) -> str:
    """A client's text as a refusal repeats it: cut after ``SHOWN_CHARS``, so the sentence stays one."""
    return text if len(text) <= SHOWN_CHARS else text[:SHOWN_CHARS] + "..."


def folders_from_body(body, layout: ProfileLayout) -> list[dict]:
    """``{"folders": [{"path", "access"}, ...]}`` -> the validated, normalized folder list."""
    entries = body.get("folders") if isinstance(body, dict) else None
    if not isinstance(entries, list):
        raise LayoutError("Expected {\"folders\": [...]}.")
    if len(entries) > MAX_FOLDERS:
        raise LayoutError(f"At most {MAX_FOLDERS} folders.")
    out, seen = [], set()
    for entry in entries:
        folder = folder_from_entry(entry, layout)
        key = os.path.normcase(folder["path"])
        if key in seen:
            raise LayoutError(f"Listed twice: {folder['path']}")
        seen.add(key)
        out.append(folder)
    return out


def folder_from_entry(entry, layout: ProfileLayout) -> dict:
    if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
        raise LayoutError("Each folder needs a path.")
    access = str(entry.get("access", "")).lower()
    if access not in _ACCESS:
        raise LayoutError("Access must be ro or rw.")
    return {"path": str(validate_folder(entry["path"], layout)), "access": access}


def allow_entry(entry, *, host_loopback: str = "unknown", rules=("cidr",)) -> dict:
    """One allowed destination: an IP address or CIDR block, or (where the driver filters by
    hostname, ``"host" in rules``) a website's hostname, and a TCP port.

    Where the driver leaves every host loopback port reachable (``host_loopback == "open"``), a
    loopback rule would show a limit the sandbox does not enforce, so it is refused; where loopback
    is never reachable (``"closed"``), the rule could never work, so it is refused too.
    """
    if not isinstance(entry, dict):
        raise LayoutError("Each destination needs an address and a port.")
    port = _port(entry)
    if str(entry.get("host") or "").strip():
        if "host" not in rules:
            raise LayoutError("This sandbox filters by IP address only; enter an address or CIDR block.")
        _loopback_name(str(entry["host"]), host_loopback)
        rule = {"host": _hostname(str(entry["host"])), "port": port}
        binary = str(entry.get("binary") or "").strip()
        if binary:
            if len(binary) > MAX_PROGRAM:
                raise LayoutError("The program's path is too long.")
            if not binary.startswith("/") or any(c.isspace() for c in binary):
                raise LayoutError(f"A program must be a full path inside the sandbox: {_shown(binary)}")
            rule["binary"] = binary
        return rule
    raw = str(entry.get("cidr") or "").strip()
    try:
        network = ipaddress.ip_network(raw, strict=False)
    except ValueError:
        raise LayoutError(f"Not an IP address or CIDR block: {_shown(raw) or '(empty)'}") from None
    if host_loopback == "open" and network.is_loopback:
        raise LayoutError("Loopback is always reachable from this sandbox, on every port.")
    if host_loopback == "closed" and (network.is_loopback or network.is_link_local):
        raise LayoutError("Loopback and link-local addresses are never reachable from this sandbox; "
                          "reach host services as host.openshell.internal.")
    return {"cidr": str(network), "port": port}


def _loopback_name(raw: str, host_loopback: str) -> None:
    """``localhost`` (or a name under it) entered as a website gets the answer a loopback address gets, where the
    driver says how it treats loopback; otherwise ``_hostname`` answers as before."""
    host = raw.strip().lower().rstrip(".")
    if host != "localhost" and not host.endswith(".localhost"):
        return
    if host_loopback == "open":
        raise LayoutError("Loopback is always reachable from this sandbox, on every port.")
    if host_loopback == "closed":
        raise LayoutError("Loopback is never reachable from this sandbox; reach host services as "
                          "host.openshell.internal.")


def _port_number(port):
    """A port given as text, as a number: at most five ASCII digits. Anything else is returned as it is."""
    if isinstance(port, str) and len(port.strip()) <= 5 and port.strip().isascii() and port.strip().isdigit():
        return int(port.strip())
    return port


def _port(entry: dict) -> int:
    port = _port_number(entry.get("port"))
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise LayoutError(f"Port must be a number from 1 to 65535, not {_shown(repr(entry.get('port')))}.")
    return port


def _hostname(raw: str) -> str:
    """A website's hostname as OpenShell accepts it: DNS labels, optionally a whole-label ``*`` or
    ``**`` first label with at least two labels after it. IP literals belong in a CIDR rule."""
    host = raw.strip().lower().rstrip(".")
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        raise LayoutError(f"Enter an IP address as an address rule, not a website: {host}")
    labels = host.split(".")
    if not host or len(host) > MAX_HOST or len(labels) < 2:
        raise LayoutError(f"Not a website hostname: {_shown(raw.strip()) or '(empty)'}")
    first, rest = labels[0], labels[1:]
    if first in ("*", "**"):
        if len(rest) < 2:
            raise LayoutError(f"A wildcard needs at least two labels after it: {host}")
    elif not _LABEL_RE.fullmatch(first):
        raise LayoutError(f"Not a website hostname: {host}")
    if not all(_LABEL_RE.fullmatch(label) for label in rest) or rest[-1].isdigit():
        raise LayoutError(f"Not a website hostname: {host}")
    if host == "localhost" or host.endswith(".localhost"):
        raise LayoutError("Loopback is never reachable from this sandbox; reach host services as "
                          "host.openshell.internal.")
    return host


def network_from_body(body, *, host_loopback: str = "unknown", rules=("cidr",), allow_all: bool = True,
                      approved: dict | None = None) -> dict:
    """``{"egress": "deny"|"allow", "allow": [{"cidr"|"host", "port"}, ...]}`` -> the normalized
    policy. Rules the enforcer added on approval (*approved*, from the saved spec) are kept unless
    the body names the ones to keep (``"approved": [names]``), which removes the others. A body that hands
    ``approved`` back as the config answer gave it (a mapping of rules by name) names them by its keys: a
    rule's content always comes from the saved spec, never from the body."""
    if not isinstance(body, dict):
        raise LayoutError("Expected {\"egress\": ..., \"allow\": [...]}.")
    egress = str(body.get("egress", "")).lower()
    if egress not in _EGRESS:
        raise LayoutError("Internet access must be deny or allow.")
    if egress == "allow" and not allow_all:
        raise LayoutError(NO_ALL_INTERNET)
    entries = body.get("allow", [])
    if not isinstance(entries, list):
        raise LayoutError("allow must be a list.")
    if len(entries) > MAX_ALLOWS:
        raise LayoutError(f"At most {MAX_ALLOWS} destinations.")
    allow = []
    for entry in entries:
        rule = allow_entry(entry, host_loopback=host_loopback, rules=rules)
        if rule not in allow:
            allow.append(rule)
    out = {"egress": egress, "allow": allow}
    kept = dict(approved or {})
    if "approved" in body:
        names = body["approved"]
        if isinstance(names, dict):
            names = list(names)
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise LayoutError("approved must be a list of rule names to keep.")
        unknown = [n for n in names if n not in kept]
        if unknown:
            raise LayoutError(f"No approved rule named {unknown[0]!r}.")
        kept = {n: kept[n] for n in names}
    if kept:
        out["approved"] = kept
    return out


def _one_change(body, expected: str) -> tuple[str, dict]:
    """``{"add" | "remove" | "set": {...}}`` -> ``(kind, entry)``: a request names the one change it makes."""
    if not isinstance(body, dict) or len(body) != 1:
        raise LayoutError(expected)
    (kind, entry), = body.items()
    if kind not in _CHANGES or not isinstance(entry, dict):
        raise LayoutError(expected)
    return kind, entry


def _path_key(path: str) -> str:
    """What tells one listed folder from another: its path as text, folded as this system folds names."""
    return os.path.normcase(os.path.normpath(path))


def changed_folders(folders: list[dict], body, layout: ProfileLayout) -> list[dict]:
    """The folder list *folders* with the one change *body* names: ``{"add": {"path", "access"}}``,
    ``{"remove": {"path"}}`` or ``{"set": {"path", "access"}}``. A body that holds the whole list names no
    single change and is refused.

    Only the folder the body names is checked and changed; every other entry stays as it is saved. Adding a
    folder that is listed sets its access and adds no second entry. Removing names the path as the list shows it
    and checks nothing, so a folder that is gone from the disk can be taken out; one that is not listed is
    already out. Setting the access of a folder that is not listed is refused."""
    from .layout import PATH_CHARS

    kind, entry = _one_change(body, ONE_FOLDER_CHANGE)
    out = [dict(folder) for folder in folders]
    if kind == "remove":
        path = entry.get("path")
        if not isinstance(path, str) or not path.strip():
            raise LayoutError("Each folder needs a path.")
        if len(path) > PATH_CHARS:
            raise LayoutError("The path is too long.")
        gone = _path_key(path.strip())
        return [folder for folder in out if _path_key(str(folder["path"])) != gone]
    folder = folder_from_entry(entry, layout)
    keys = {_path_key(folder["path"]), _path_key(entry["path"].strip())}
    listed = [n for n, known in enumerate(out) if _path_key(str(known["path"])) in keys]
    if not listed:
        if kind == "set":
            raise LayoutError(f"Not in the folder list: {folder['path']}")
        if len(out) >= MAX_FOLDERS:
            raise LayoutError(f"At most {MAX_FOLDERS} folders.")
        return out + [folder]
    for n in listed:
        out[n] = {**out[n], "access": folder["access"]}
    return out


def _destination_key(entry: dict) -> tuple:
    """What tells one allowed destination from another: its host or address block, its port and, when it is for
    one program, that program. Only a port that is no number is refused, so a destination saved by hand that
    ``allow_entry`` refuses can still be named and removed."""
    port = _port_number(entry.get("port"))
    if isinstance(port, bool) or not isinstance(port, int):
        raise LayoutError("Each destination needs an address and a port.")
    host = str(entry.get("host") or "").strip().lower().rstrip(".")
    if host:
        return "host", host, port, str(entry.get("binary") or "").strip()
    raw = str(entry.get("cidr") or "").strip()
    try:
        raw = str(ipaddress.ip_network(raw, strict=False))
    except ValueError:
        pass
    return "cidr", raw, port, ""


def _endpoint_blocks(endpoint: dict) -> frozenset:
    """The address blocks a stored endpoint is limited to, as OpenShell compares them: trimmed, in lower case."""
    blocks = endpoint.get("allowed_ips")
    return frozenset(str(block).strip().lower() for block in blocks) if isinstance(blocks, list) else frozenset()


def _endpoint_uses(endpoint: dict, port: int) -> bool:
    """Whether a stored endpoint names *port*: in its ``ports`` when that list holds any, else as its ``port``."""
    ports = endpoint.get("ports")
    ports = ports if isinstance(ports, list) and ports else [endpoint.get("port")]
    return any(not isinstance(named, bool) and _port_number(named) == port for named in ports)


def _port_to_itself(rule: dict, network: dict) -> None:
    """Refuse the destination *rule* to add where the saved policy *network* shows a pair that OpenShell
    refuses: an IP address or range shares no port with an endpoint that is limited to other address blocks.
    An address is refused on a port that a listed website, another listed address or an endpoint of a rule
    saved under ``approved`` uses, and a website on a port that an address uses. Only the destination to add
    is checked, in one pass over the saved endpoints: a pair the saved policy holds already stays as it is."""
    port = rule["port"]
    own = frozenset() if rule.get("host") else frozenset([str(rule["cidr"]).lower()])
    users = [(known.get("host") or known.get("cidr"), not known.get("host"),
              frozenset() if known.get("host") else frozenset([str(known.get("cidr")).lower()]), known)
             for known in network.get("allow") or []]
    for name, stored in (network.get("approved") or {}).items():
        endpoints = stored.get("endpoints") if isinstance(stored, dict) else None
        for endpoint in endpoints if isinstance(endpoints, list) else []:
            if isinstance(endpoint, dict):
                blocks = _endpoint_blocks(endpoint)
                host = endpoint.get("host")
                users.append((host or next(iter(sorted(blocks)), name), not host, blocks, endpoint))
    for user, hostless, blocks, endpoint in users:
        if (hostless or not rule.get("host")) and blocks != own and _endpoint_uses(endpoint, port):
            raise LayoutError(f"Port {port} is in use by {_shown(str(user))}, and an IP address or range needs a "
                              "port to itself.")


def changed_network(network: dict, body, *, host_loopback: str = "unknown", rules=("cidr",),
                    allow_all: bool = True) -> dict:
    """The saved network policy *network* with the one change *body* names: ``{"add": {destination}}``,
    ``{"remove": {destination}}`` or ``{"set": {"egress": "deny" | "allow"}}``. A body that holds the internet
    setting and the whole list names no single change and is refused.

    Only what the body names changes: the other destinations, the internet setting and the rules saved from chat
    cards (``approved``) stay as they are saved. A destination to add is checked as ``allow_entry`` checks it and
    is not added a second time; an IP address or range is added only on a port to itself (``_port_to_itself``).
    One to remove is named by its host or address block, its port and its program; one that is not listed is
    already out."""
    kind, entry = _one_change(body, ONE_NETWORK_CHANGE)
    allow = [dict(rule) for rule in network.get("allow") or []]
    out = {**network, "allow": allow}
    if kind == "set":
        egress = entry.get("egress")
        egress = egress.lower() if isinstance(egress, str) else ""
        if egress not in _EGRESS:
            raise LayoutError("Internet access must be deny or allow.")
        if egress == "allow" and not allow_all:
            raise LayoutError(NO_ALL_INTERNET)
        out["egress"] = egress
    elif kind == "add":
        rule = allow_entry(entry, host_loopback=host_loopback, rules=rules)
        if rule not in allow:
            if len(allow) >= MAX_ALLOWS:
                raise LayoutError(f"At most {MAX_ALLOWS} destinations.")
            _port_to_itself(rule, network)
            allow.append(rule)
    else:
        gone = _destination_key(entry)
        out["allow"] = [rule for rule in allow if _destination_key(rule) != gone]
    return out


def edit_spec(layout: ProfileLayout, change) -> dict:
    """Re-read the saved spec, replace the keys ``change(spec)`` returns and save it atomically, one writer at a
    time in this process; returns the new spec as the file holds it, read back: what a route answers with and
    what a launcher keeps in memory is what the next start reads."""
    with _SPEC_WRITES:
        spec = load_spec(layout)
        spec.update(change(spec))
        network_policy(spec)
        save_spec(layout, spec)
        return load_spec(layout)


def update_spec(layout: ProfileLayout, **changes) -> dict:
    """``edit_spec`` with the new values in hand: *changes* replace what the saved spec holds under their keys."""
    return edit_spec(layout, lambda spec: changes)


def load_to_change(layout: ProfileLayout) -> tuple[dict, dict]:
    """The saved spec twice: one for a command to change, and one kept as it was read, for ``save_changes``."""
    spec = load_spec(layout)
    return spec, copy.deepcopy(spec)


def save_changes(layout: ProfileLayout, read: dict, spec: dict) -> dict:
    """Save what a command changed in *spec* since it read the spec as *read*, into the spec the file holds at
    this moment; returns the new spec, read back.

    A command that checks this computer between its read and its save holds its copy for seconds. Only the keys
    the command set are written, so what another writer saved meanwhile stays. A changed internet setting is set
    in the saved network, whose destinations and rules stay as the file holds them."""
    def changes(saved: dict) -> dict:
        out = {key: value for key, value in spec.items()
               if key not in ("network", "policy") and value != read.get(key)}
        egress = network_policy(spec)["egress"]
        if egress != network_policy(read)["egress"]:
            out["network"] = {**network_policy(saved), "egress": egress}
        return out

    return edit_spec(layout, changes)


def edit_folders(layout: ProfileLayout, body) -> dict:
    """One folder change from the settings page, applied to the folder list the saved spec holds at this moment
    (``changed_folders``). Both routers answer a ``PUT folders`` with this."""
    return edit_spec(layout, lambda spec: {"folders": changed_folders(spec.get("folders") or [], body, layout)})


def edit_network(layout: ProfileLayout, body, *, host_loopback: str = "unknown", rules=("cidr",),
                 allow_all: bool = True, done: dict | None = None) -> dict:
    """One network change from the settings page, applied to the policy the saved spec holds at this moment
    (``changed_network``). Both routers answer a ``PUT network`` with this. A caller that hands in a mapping as
    *done* finds in it what the edit did: ``add``, whether the body adds a destination, and ``added``, the
    destinations it put on the saved list (none when the one it names was listed already)."""
    def change(spec: dict) -> dict:
        saved = network_policy(spec)
        network = changed_network(saved, body, host_loopback=host_loopback, rules=rules, allow_all=allow_all)
        if done is not None:
            done["add"] = isinstance(body, dict) and "add" in body
            done["added"] = network["allow"][len(saved.get("allow") or []):]
        return {"network": network}

    return edit_spec(layout, change)


# -- the stored sandbox configuration: an OpenShell sandbox policy -------------------------------------

POLICY_VERSION = 1
# No line folding: OpenShell's YAML parser refuses a long plain scalar (a Windows path with a space)
# continued on the next line ("inconsistent indentation"), which the default width of 80 produces.
YAML_WIDTH = 1 << 16
# OpenShell rejects a policy with unknown fields or a version other than 1; the stored document is
# checked the same way, so whatever is saved is a policy `openshell policy set` would take. One exception:
# ``filesystem_policy.deny`` is accepted as a list of extra paths to hide; the Windows driver moves it into
# ``driver_config.mxc.denied_paths`` at launch and no driver sends it in a policy.
_POLICY_KEYS = ("version", "filesystem_policy", "landlock", "process", "ui", "network_policies",
                "network_middlewares")
_FS_KEYS = ("include_workdir", "read_only", "read_write", "deny")
_RULE_KEYS = ("name", "endpoints", "binaries")
_PROVIDER_RULE_PREFIX = "_provider_"  # OpenShell reserves it for rules attached providers contribute


def hermes_binaries() -> list[str]:
    """The programs the page writes into a destination's rule when it applies to Hermes and everything Hermes
    starts: the interpreters of the Hermes runtime store, as a pattern.

    A rule under a destination's name (``openshell_driver.rule_name`` of the destination without a program)
    whose programs all have this form (``own_program``) is the page's own, and each driver binds it to the
    interpreter it really runs (the image's on Linux; on Windows the host runtime's leaf ``python.exe``, which
    is the process that opens the connection). Programs of another form are a person's own text and stay."""
    if os.name == "nt":
        store = os.environ.get("HERMES_RUNTIME_DIR") or os.path.join(os.environ.get("LOCALAPPDATA", ""), "hermes", "tools")
        return [Path(store).as_posix() + "/python-*/python.exe"]
    from .openshell_driver import DEFAULT_BINARIES

    if DEFAULT_BINARIES:
        return list(DEFAULT_BINARIES)
    store = os.environ.get("HERMES_RUNTIME_DIR") or os.path.join(os.path.expanduser("~"), ".hermes", "tools")
    return [Path(store).as_posix() + "/python-*/bin/python3*"]


# The two endings ``hermes_binaries`` gives the interpreters of a store, on Windows and on Linux. The store folder
# in front of them follows the computer and its environment, so the ending is what tells the page's text.
_OWN_PROGRAM_ENDS = ("/python-*/python.exe", "/python-*/bin/python3*")


def own_program(path) -> bool:
    """Whether *path* is a program ``hermes_binaries`` writes, on any computer: one of its two forms whatever
    store folder it names, or a program this build names itself (``openshell_driver.DEFAULT_BINARIES``)."""
    from .openshell_driver import DEFAULT_BINARIES, MAX_PROGRAM

    return (isinstance(path, str) and len(path) <= MAX_PROGRAM
            and (path.endswith(_OWN_PROGRAM_ENDS) or path in DEFAULT_BINARIES))


def _listed_program(path: str) -> bool:
    """Whether the page can list *path* as the one program of a destination: a full path inside the sandbox
    without white space, which is what ``allow_entry`` accepts for a program."""
    return path.startswith("/") and not any(c.isspace() for c in path)


def _rule_name(kind: str, target: str, port: int, binary: str | None = None) -> str:
    from .openshell_driver import rule_name

    return rule_name(kind, target, port, binary)


def _rule_names(kind: str, target: str, port: int, binary: str | None = None) -> tuple[str, str]:
    """The names a stored rule for one destination can have: its name, and the short form a saved policy can
    hold (``openshell_driver.folded_rule_name``)."""
    from .openshell_driver import folded_rule_name

    return _rule_name(kind, target, port, binary), folded_rule_name(kind, target, port, binary)


def _stored_rule(stored_rules: dict, name: str, entry: dict) -> dict | None:
    """The stored text of the rule for the destination *entry* (its endpoint with its L7 settings, its
    binaries), under *name*. A stored rule counts only when it describes this very destination, whichever of
    the destination's names it is stored under: a short name can belong to another destination. None when no
    stored rule is this destination's."""
    kind, target = ("site", entry["host"]) if entry.get("host") else ("addr", entry["cidr"])
    for stored_name in _rule_names(kind, target, int(entry["port"]), entry.get("binary")):
        rule = stored_rules.get(stored_name)
        if isinstance(rule, dict) and _destinations(stored_name, rule) == [entry]:
            return {**copy.deepcopy(rule), "name": name}
    return None


def _entry_name(entry: dict) -> str:
    """The name a save stores the rule of the destination *entry* under."""
    if entry.get("host"):
        return _rule_name("site", entry["host"], int(entry["port"]), entry.get("binary"))
    return _rule_name("addr", entry["cidr"], int(entry["port"]))


def site_rule(entry: dict) -> tuple[str, dict]:
    """One allowed destination, as the page edits it, -> ``(name, OpenShell network rule)``."""
    binary = entry.get("binary")
    name = _entry_name(entry)
    if entry.get("host"):
        endpoint = {"host": entry["host"], "port": int(entry["port"])}
    else:
        endpoint = {"port": int(entry["port"]), "allowed_ips": [entry["cidr"]]}
    binaries = [binary] if binary else hermes_binaries()
    return name, {"name": name, "endpoints": [endpoint], "binaries": [{"path": b} for b in binaries]}


def policy_document(spec: dict) -> dict:
    """The spec's folders and network as the OpenShell sandbox policy ``spec.yaml`` stores.

    The stored document (``spec["policy"]``) supplies what the page does not edit: other sections,
    deny paths, and the full text of every rule still listed, so a rule's L7 settings survive. Every
    destination is written under its own name (``openshell_driver.rule_name``), also one the stored document
    holds under the short form. A rule that the launcher sends in another form than the file holds it in keeps
    the file's text (``_file_text``)."""
    base = copy.deepcopy(spec.get("policy") or {})
    network = network_policy(spec)
    folders = spec.get("folders") or []
    doc: dict = {"version": POLICY_VERSION}
    fs = dict(base.get("filesystem_policy") or {})
    # The launcher grants the sandbox's working folders itself; a stored workdir grant means nothing.
    fs["include_workdir"] = False
    fs["read_write"] = [str(f["path"]) for f in folders if str(f.get("access", "rw")).lower() == "rw"]
    fs["read_only"] = [str(f["path"]) for f in folders if str(f.get("access", "rw")).lower() == "ro"]
    if not fs.get("deny"):
        fs.pop("deny", None)
    stored_rules = base.get("network_policies") or {}
    rules: dict = {}
    listed: dict = {}
    for entry in network["allow"]:
        name, rule = site_rule(entry)
        if name in listed:
            if listed[name] == entry:
                continue  # the same destination listed twice is one rule
            raise LayoutError(f"These two destinations cannot be saved together: {_target_text(listed[name])} "
                              f"and {_target_text(entry)}.")
        listed[name] = entry
        if name in (network.get("approved") or {}):
            # One name holds one rule, and the rule under this name is a person's own text.
            raise LayoutError(f"spec.yaml has its own rule for {_target_text(entry)}; edit it there.")
        kept = _stored_rule(stored_rules, name, entry)
        held = stored_rules.get(name)
        if kept is None and isinstance(held, dict) and _destinations(name, held) is None:
            # The file's rule under this name is a person's own text, and the destination comes from the reader
            # of the running policy: a rule that names exactly the driver's programs reads as the page's there.
            kept = copy.deepcopy(held)
        rules[name] = kept or rule
    for name, rule in (network.get("approved") or {}).items():
        rules.setdefault(name, copy.deepcopy(_file_text(name, rule, stored_rules.get(name))))
    for key in _POLICY_KEYS[1:]:
        if key == "filesystem_policy":
            doc[key] = fs
        elif key == "network_policies":
            if rules:
                doc[key] = rules
        elif key in base:
            doc[key] = base[key]
    return doc


def _file_text(name: str, rule: dict, held) -> dict:
    """The text a save stores for the rule *name* that the network names as *rule*, while the file holds *held*
    under that name. The launcher sends some rules in another form than the file's: a rule under the page's
    prefix that is kept as written gets the interpreter bound (``page_rule``) or the programs
    ``openshell_driver.rule_as_read`` leaves, in the spelling of the driver, and the reader of the running
    policy hands back what was sent. The file is the only writer of such a rule, so its text stands. Under any
    other name the file's text stands when the launcher read its programs in part and *rule* names none but
    those."""
    from .openshell_driver import RULE_PREFIX, rule_as_read

    if not isinstance(held, dict):
        return rule
    if name.startswith(RULE_PREFIX):
        return held if _destinations(name, held) is None else rule
    read = rule_as_read(held)
    if read is None or read is held:
        return rule
    sent = {_slashed(b.get("path")) for b in read.get("binaries") or [] if isinstance(b, dict)}
    back = [b.get("path") if isinstance(b, dict) else None for b in rule.get("binaries") or []]
    return held if all(_slashed(path) in sent for path in back) else rule


def _slashed(path) -> str:
    """A program's path with one kind of slash: the Windows driver sends a drive path with backslashes."""
    return str(path).replace("\\", "/")


def _target_text(entry: dict) -> str:
    return f"{entry.get('host') or entry.get('cidr')}:{entry['port']}"


def policy_yaml(spec: dict) -> str:
    """The stored policy as YAML, the way ``openshell policy set --policy FILE`` reads it."""
    import hermes_yaml

    return hermes_yaml.safe_dump(policy_document(spec), sort_keys=False, width=YAML_WIDTH)


def check_policy_document(doc) -> None:
    """Refuse a document OpenShell would refuse (shape only; the gateway validates the rest)."""
    if not isinstance(doc, dict):
        raise LayoutError("The sandbox policy must be a mapping.")
    unknown = sorted(set(doc) - set(_POLICY_KEYS))
    if unknown:
        raise LayoutError(f"Unknown sandbox policy field: {unknown[0]}")
    if doc.get("version") != POLICY_VERSION:
        raise LayoutError(f"Sandbox policy version must be {POLICY_VERSION}, not {doc.get('version')!r}.")
    fs = doc.get("filesystem_policy")
    if fs is not None:
        if not isinstance(fs, dict):
            raise LayoutError("filesystem_policy must be a mapping.")
        unknown = sorted(set(fs) - set(_FS_KEYS))
        if unknown:
            raise LayoutError(f"Unknown filesystem_policy field: {unknown[0]}")
        for key in ("read_only", "read_write", "deny"):
            paths = fs.get(key) or []
            if not isinstance(paths, list) or not all(isinstance(p, str) and p.strip() for p in paths):
                raise LayoutError(f"filesystem_policy.{key} must be a list of paths.")
    rules = doc.get("network_policies")
    if rules is None:
        return
    if not isinstance(rules, dict):
        raise LayoutError("network_policies must be a mapping of rule name to rule.")
    for name, rule in rules.items():
        if not isinstance(name, str) or not name or name.startswith(_PROVIDER_RULE_PREFIX):
            raise LayoutError(f"Not a usable rule name: {name!r} (OpenShell reserves {_PROVIDER_RULE_PREFIX}).")
        if not isinstance(rule, dict) or set(rule) - set(_RULE_KEYS):
            raise LayoutError(f"Rule {name} must have only name, endpoints and binaries.")
        endpoints, binaries = rule.get("endpoints") or [], rule.get("binaries") or []
        if not isinstance(endpoints, list) or not all(isinstance(e, dict) for e in endpoints):
            raise LayoutError(f"Rule {name}: endpoints must be a list of mappings.")
        if not isinstance(binaries, list) or not all(isinstance(b, dict) and isinstance(b.get("path"), str)
                                                     for b in binaries):
            raise LayoutError(f"Rule {name}: binaries must be a list of {{path: ...}}.")


def view_from_policy(doc) -> tuple[list[dict], dict]:
    """A stored OpenShell policy -> ``(folders, network)`` as the settings page edits them.

    A ``hermes_`` rule becomes a destination only when regenerating it from that destination gives the
    same name, or the short form of it that a saved policy can hold, and its text is a destination's
    (``_destinations``); anything else (approved requests, hand-written rules, a rule of the page that a
    person gave other programs or endpoint settings) passes through as ``approved``, as written.

    One name holds one rule. A destination whose rule a save stores under the name of a rule that is kept as
    written is not listed: the kept rule stands alone, and the file is saved as it loads."""
    from .openshell_driver import RULE_PREFIX

    check_policy_document(doc)
    fs = doc.get("filesystem_policy") or {}
    folders = ([{"path": str(p), "access": "rw"} for p in fs.get("read_write") or []]
               + [{"path": str(p), "access": "ro"} for p in fs.get("read_only") or []])
    allow, approved = [], {}
    for name, rule in (doc.get("network_policies") or {}).items():
        entries = _destinations(name, rule)
        if entries is None:
            approved[name] = rule
            continue
        allow += [e for e in entries if e not in allow]
    kept = {name for name in approved if name.startswith(RULE_PREFIX)}
    if kept:
        allow = [e for e in allow if _entry_name(e) not in kept]
    network = {"egress": "deny", "allow": allow}
    if approved:
        network["approved"] = approved
    return folders, network


def _destinations(name: str, rule: dict) -> list[dict] | None:
    """The destinations the stored rule *name* stands for on the page, or None for a rule that is kept as
    written. A destination's rule is under a name the page makes for it, each endpoint holds the address
    alone, and its programs are the page's own (``own_program``; none counts too) or exactly one other program
    the page can list: the destination is then one for that program. The programs are a file's text: a list
    longer than ``MAX_RULE_PROGRAMS`` and a path longer than ``MAX_PROGRAM`` are no destination's."""
    from .openshell_driver import RULE_PREFIX

    if not name.startswith(RULE_PREFIX):
        return None
    paths = _program_paths(rule)
    if paths is None:
        return None
    own = all(own_program(p) for p in paths)
    out = []
    for ep in rule.get("endpoints") or []:
        try:
            port = int(ep.get("port") or 0)
        except (TypeError, ValueError):
            return None
        target = ep.get("host") or (ep.get("allowed_ips") or [""])[0]
        if not isinstance(target, str) or len(target) > MAX_HOST:
            return None  # no destination the page can have saved
        if ep.get("host") and not ep.get("allowed_ips"):
            if set(ep) - {"host", "port"}:
                return None  # settings the page does not write: the endpoint is kept and sent as written
            entry = {"host": str(ep["host"]).lower(), "port": port}
            if len(paths) == 1 and name in _rule_names("site", entry["host"], port, paths[0]):
                entry["binary"] = paths[0]
            elif name not in _rule_names("site", entry["host"], port):
                return None
            elif not own:
                if len(paths) != 1 or not _listed_program(paths[0]):
                    return None
                entry["binary"] = paths[0]
        elif not ep.get("host") and len(ep.get("allowed_ips") or []) == 1:
            if set(ep) - {"port", "allowed_ips"} or not own:
                return None  # the page lists an address for Hermes alone
            entry = {"cidr": str(ep["allowed_ips"][0]), "port": port}
            if name not in _rule_names("addr", entry["cidr"], port):
                return None
        else:
            return None
        out.append(entry)
    return out or None


def _program_paths(rule: dict) -> list | None:
    """The paths of a stored rule's programs when the list is one the page lists or the drivers bind: at most
    ``MAX_RULE_PROGRAMS`` entries, each a path alone, none longer than ``MAX_PROGRAM``. None for any other
    list: the programs are a file's text, and a longer list or path is not scanned."""
    from .openshell_driver import MAX_PROGRAM, MAX_RULE_PROGRAMS

    binaries = rule.get("binaries") or []
    if not isinstance(binaries, list) or len(binaries) > MAX_RULE_PROGRAMS:
        return None
    if any(not isinstance(b, dict) or set(b) != {"path"} for b in binaries):
        return None
    paths = [b["path"] for b in binaries]
    return None if any(not isinstance(p, str) or len(p) > MAX_PROGRAM for p in paths) else paths


def page_rule(name: str, rule: dict) -> bool:
    """Whether the stored rule *name* is the page's own by its name and its programs: each endpoint names an
    address whose rule the page stores under *name* (``openshell_driver.rule_name`` without a program, or its
    short form), and the programs are the page's own (``own_program``) or there is none. The drivers bind such
    a rule to the interpreter they run, whatever else its endpoints hold (``openshell_driver.network_rules``):
    settings a person wrote on an endpoint reach the sandbox as written, and the file keeps them beside the
    page's programs."""
    from .openshell_driver import RULE_PREFIX, folded_rule_name, rule_name

    if not name.startswith(RULE_PREFIX):
        return False
    paths = _program_paths(rule)
    if paths is None or not all(own_program(p) for p in paths):
        return False
    endpoints = rule.get("endpoints")
    if not isinstance(endpoints, list) or not endpoints:
        return False
    named: set = set()  # the addresses found under *name*: the endpoints are a file's text, each is read once
    for ep in endpoints:
        address = _address(ep)
        if address is None:
            return False
        if address not in named:
            if name != folded_rule_name(*address) and name != rule_name(*address):
                return False
            named.add(address)
    return True


def _address(ep) -> tuple[str, str, int] | None:
    """``(kind, target, port)`` of the address a stored endpoint names, as the page names its rule: a host, or
    the first address block of an endpoint without one. None when it names no address a destination has."""
    if not isinstance(ep, dict):
        return None
    try:
        port = int(ep.get("port") or 0)
    except (TypeError, ValueError):
        return None
    host, blocks = ep.get("host"), ep.get("allowed_ips")
    target = host if host else (blocks[0] if isinstance(blocks, list) and blocks else None)
    if not isinstance(target, str) or not target or len(target) > MAX_HOST:
        return None
    return ("site", target.lower(), port) if host else ("addr", target, port)


def set_policy(layout: ProfileLayout, doc) -> dict:
    """Replace the stored policy with *doc* (an OpenShell sandbox policy), through the same host
    checks as the page's own edits; returns the new spec."""
    check_policy_document(doc)
    folders, network = view_from_policy(doc)
    spec = load_spec(layout)
    network["egress"] = network_policy(spec)["egress"]
    folders = folders_from_body({"folders": folders}, layout)
    spec.update(folders=folders, network=network, policy=copy.deepcopy(doc))
    network_policy(spec)
    save_spec(layout, spec)
    return spec
