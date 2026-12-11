"""Read-only snapshot of the local Orca bots, and comparison with a ledger.

Writes nothing: not into a bot home, not into the ledger, not into Orca.
Bot contents and automation prompts never leave this module; automation
precheck commands are included in the snapshot. Stdlib only.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

MAX_SECONDS = 90
LIST_SECONDS = 30
TOOLS_SECONDS = 10  # a healthy `bot tools` call takes under 5 s
TOOLS_SHARE = 0.6  # stop asking Orca for tools after this share of the limit
BEGIN = "<!-- bot-snapshot:v1 -->"
END = "<!-- /bot-snapshot -->"
BLOCK = re.compile(r"\A.*?^```json[ \t]*\n(.*?)^```[ \t]*\n\s*^%s" % re.escape(END), re.M | re.S)
IGNORED_FILES = {".DS_Store", "Thumbs.db", "desktop.ini"}
OVERRIDE_MODES = {"on", "off", "name-only", "user-invocable-only"}
COMPARED = ("soul", "skills", "skill_overrides", "tools")


class AuditError(Exception):
    """An error whose message is safe to print (no contents, no secrets)."""


def default_orca():
    exe = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "orca", "resources", "bin", "orca.exe")
    if os.path.isfile(exe):
        return exe
    return shutil.which("orca") or "orca"


def orca_json(orca, seconds, *args):
    """Run `orca <args> --json`; return `result`, or None if Orca refused.

    Raises subprocess.TimeoutExpired after `seconds`.
    """
    command = [sys.executable, orca] if orca.endswith(".py") else [orca]
    label = " ".join(args[:2])
    try:
        done = subprocess.run(command + list(args) + ["--json"], capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=seconds)
        reply = json.loads(done.stdout.decode("utf-8"))
        if reply.get("ok") is not True or done.returncode != 0:
            return None
        return reply["result"]
    except (OSError, ValueError, KeyError, AttributeError):
        raise AuditError("`orca %s` failed" % label)


def read_json(path):
    with open(path, encoding="utf-8-sig") as handle:
        return json.load(handle)


def bot_homes(bots_dir):
    """Map bot id to home folder: folder names do not always match bot names."""
    homes = {}
    for entry in sorted(os.listdir(bots_dir)):
        manifest = os.path.join(bots_dir, entry, "bot.json")
        if os.path.isfile(manifest):
            homes[read_json(manifest).get("id")] = os.path.join(bots_dir, entry)
    return homes


def soul_of(home):
    path = os.path.join(home, "SOUL.md")
    if not os.path.exists(path):
        return None
    with open(path, "rb") as handle:
        data = handle.read()
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _raise(error):
    raise error


def tree_hash(folder):
    files = []
    for root, dirs, names in os.walk(folder, onerror=_raise):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
        for name in names:
            if name not in IGNORED_FILES and not name.endswith(".pyc"):
                full = os.path.join(root, name)
                files.append((os.path.relpath(full, folder).replace(os.sep, "/"), full))
    digest = hashlib.sha256()
    for relative, full in sorted(files):
        with open(full, "rb") as handle:
            content = hashlib.sha256(handle.read()).hexdigest()
        digest.update(("%s\0%s\n" % (relative, content)).encode("utf-8"))
    return digest.hexdigest()


def skills_of(home):
    folder = os.path.join(home, "skills")
    if not os.path.isdir(folder):
        return {}
    return {name: tree_hash(os.path.join(folder, name))
            for name in sorted(os.listdir(folder)) if os.path.isdir(os.path.join(folder, name))}


def overrides_of(home):
    """Claude Code's per-skill on/off switches in the bot home (local wins)."""
    merged = {}
    for name in ("settings.json", "settings.local.json"):
        path = os.path.join(home, ".claude", name)
        if os.path.isfile(path):
            for skill, mode in (read_json(path).get("skillOverrides") or {}).items():
                merged[skill] = mode if mode in OVERRIDE_MODES else "other"
    return dict(sorted(merged.items()))


def own_tools_of(home):
    """Names of the bot's own MCP servers. Only `name` is ever read out."""
    path = os.path.join(home, ".orca", "bot-tools.json")
    if not os.path.isfile(path):
        return []
    return sorted(str(server["name"]) for server in read_json(path)["servers"])


def inherited_from_orca(orca, name, cutoff):
    """The `bot tools` reply, or None if Orca refused, was slow, or time is short."""
    left = cutoff - time.monotonic()
    if left <= 0:
        return None
    try:
        return orca_json(orca, min(TOOLS_SECONDS, left), "bot", "tools", "--bot", name)
    except subprocess.TimeoutExpired:
        return None


def take_snapshot(orca, bots_dir, limit):
    cutoff = time.monotonic() + limit * TOOLS_SHARE
    try:
        reply = orca_json(orca, min(TOOLS_SECONDS, max(1, limit)), "automations", "list")
    except subprocess.TimeoutExpired:
        raise AuditError("`orca automations list` timed out")
    if reply is None or not isinstance(reply.get("automations"), list):
        raise AuditError("`orca automations list` failed")
    automations = []
    for entry in reply["automations"]:
        if not isinstance(entry.get("id"), str) or not isinstance(entry.get("name"), str) or not isinstance(entry.get("enabled"), bool):
            raise AuditError("`orca automations list` returned invalid configuration")
        automation = {key: entry.get(key) for key in
                      ("id", "name", "enabled", "rrule", "trigger", "events", "timezone", "workspaceId")}
        automation["botId"] = (entry.get("bot") or {}).get("botId")
        automation["precheck"] = (entry.get("precheck") or {}).get("command")
        automation["prompt_sha256"] = hashlib.sha256(entry["prompt"].encode("utf-8")).hexdigest()
        automations.append(automation)
    automations.sort(key=lambda a: a["id"])
    if len({a["id"] for a in automations}) != len(automations):
        raise AuditError("two automations share an id")
    try:
        listed = orca_json(orca, min(LIST_SECONDS, max(1, limit)), "bot", "list")
    except subprocess.TimeoutExpired:
        raise AuditError("`orca bot list` timed out")
    if not listed or not listed.get("bots"):
        raise AuditError("`orca bot list` returned no bots")
    homes = bot_homes(bots_dir)
    bots, donors, missing = [], {}, []
    for entry in listed["bots"]:
        name = entry["name"]
        home = homes.get(entry["id"])
        if home is None:
            raise AuditError("no home folder for bot %s" % name)
        bot = {"name": name, "soul": soul_of(home), "skills": skills_of(home),
               "skill_overrides": overrides_of(home), "tools": {"own": own_tools_of(home)}}
        reply = inherited_from_orca(orca, name, cutoff)
        agent = entry.get("agent")
        if reply is None:
            missing.append((bot, agent))
        else:
            if sorted(t["name"] for t in reply["own"]) != bot["tools"]["own"]:
                raise AuditError("own tools of %s differ between Orca and its home" % name)
            bot["tools"]["inherited"] = sorted(t["name"] for t in reply["inherited"])
            donors.setdefault(agent, []).append(bot)
        bots.append(bot)
    # `orca bot tools` can fail for one bot while checking its sign-ins. The
    # inherited tools come from the owner's agent setup, so borrow them from
    # bots on the same agent, but only when those all agree.
    for bot, agent in missing:
        lists = {tuple(donor["tools"]["inherited"]) for donor in donors.get(agent, [])}
        if len(lists) != 1:
            raise AuditError("`orca bot tools` failed for %s" % bot["name"])
        bot["tools"]["inherited"] = list(lists.pop())
        bot["inherited_borrowed"] = True  # not compared
    bots.sort(key=lambda b: b["name"])
    if len({b["name"] for b in bots}) != len(bots):
        raise AuditError("two bots share a name")
    return {"version": 1, "bots": bots, "automations": automations}


def render(snapshot):
    return "\n".join([BEGIN, "## Bản chụp hiện trạng bot (%d bot)" % len(snapshot["bots"]), "",
                      "```json", json.dumps(snapshot, ensure_ascii=False, indent=1), "```", END])


def latest_snapshot(ledger):
    """The last block in the file is the newest one."""
    if not os.path.exists(ledger):
        raise AuditError("no ledger yet")
    try:
        with open(ledger, encoding="utf-8-sig") as handle:
            text = handle.read().replace("\r\n", "\n")
        starts = [m.end() for m in re.finditer("^%s[ \t]*$" % re.escape(BEGIN), text, re.M)]
        if not starts:
            raise AuditError("ledger has no snapshot block")
        data = json.loads(BLOCK.match(text[starts[-1]:]).group(1))
        if data["version"] != 1:
            raise AuditError("ledger snapshot has another version")
        return data
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise AuditError("ledger cannot be read")


def by_name(snapshot):
    return {bot["name"]: {key: bot[key] for key in COMPARED} for bot in snapshot["bots"]}


def differences(old, new):
    old_bots, new_bots = by_name(old), by_name(new)
    parts = bot_differences(old_bots, new_bots)
    if "automations" not in old:
        parts.append("automations (chưa có trong sổ)")
        return parts
    old_auto = {a["id"]: a for a in old["automations"]}
    new_auto = {a["id"]: a for a in new["automations"]}
    for key in sorted(set(old_auto) | set(new_auto)):
        if key not in old_auto:
            parts.append("automation %s (mới)" % new_auto[key]["name"])
        elif key not in new_auto:
            parts.append("automation %s (không còn)" % old_auto[key]["name"])
        elif old_auto[key] != new_auto[key]:
            parts.append("automation %s (cấu hình)" % new_auto[key]["name"])
    return parts


def bot_differences(old, new):
    parts = ["%s (%s)" % (name, ", ".join(k for k in COMPARED if old[name][k] != new[name][k]))
             for name in sorted(set(old) & set(new)) if old[name] != new[name]]
    parts += ["%s (bot mới)" % name for name in sorted(set(new) - set(old))]
    parts += ["%s (không còn)" % name for name in sorted(set(old) - set(new))]
    return parts


def say(text, stream=None):
    stream = stream or sys.stdout
    stream.write(text + "\n")
    stream.flush()


def main(argv):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    snapshot_mode = argv[:1] == ["snapshot"]
    failure = 2 if snapshot_mode else 0
    try:
        parser = argparse.ArgumentParser(prog="bot_audit")
        parser.add_argument("command", choices=["snapshot", "check"])
        parser.add_argument("--ledger", help="Markdown ledger (check)")
        parser.add_argument("--skip-code", type=int, default=1, help="exit code for 'nothing changed'")
        parser.add_argument("--timeout", type=float, default=MAX_SECONDS, help="seconds, at most %d" % MAX_SECONDS)
        parser.add_argument("--orca", default=None, help="Orca CLI (tests)")
        parser.add_argument("--bots-dir", default=os.path.join(os.path.expanduser("~"), ".orca", "bots"))
        args = parser.parse_args(argv)
        limit = max(0.0, min(args.timeout, MAX_SECONDS))

        def expire():
            say("bot-audit error: time limit of %gs reached" % limit,
                sys.stderr if snapshot_mode else sys.stdout)
            os._exit(failure)

        watchdog = threading.Timer(limit, expire)
        watchdog.daemon = True
        watchdog.start()
        orca = args.orca or default_orca()

        if snapshot_mode:
            say(render(take_snapshot(orca, args.bots_dir, limit)))
            return 0
        if not args.ledger:
            raise AuditError("check needs --ledger")
        old = latest_snapshot(args.ledger)
        new = take_snapshot(orca, args.bots_dir, limit)
        changed = differences(old, new)
        if changed:
            say("CÓ ĐỔI: " + "; ".join(changed))
            return 0
        say("KHÔNG ĐỔI: %d bot" % len(new["bots"]))
        return args.skip_code
    except AuditError as exc:
        say("bot-audit: %s" % exc, sys.stderr if snapshot_mode else sys.stdout)
        return failure
