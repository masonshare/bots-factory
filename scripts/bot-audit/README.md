# bot-audit

Read-only snapshot of the local Orca bots and automations, used by a bot routine that should run only when their configuration changed. Python 3, stdlib only. It writes nothing: no bot home, no ledger, no Orca setting.

```
python scripts/bot-audit/bot_audit.py snapshot
python scripts/bot-audit/bot_audit.py check --ledger <ledger.md>
```

## snapshot

Prints one Markdown section to stdout: `<!-- bot-snapshot:v1 -->`, a `json` code block, `<!-- /bot-snapshot -->`. Append it to the ledger as is. **The last block in the file is the one compared.** On error it prints nothing to stdout, a line to stderr, and exits 2.

Per bot returned by `orca bot list`:

| Field | Source |
|---|---|
| `soul` | size and sha256 of `SOUL.md` |
| `skills` | each folder in `skills/` of the bot home, with one hash over its files |
| `skill_overrides` | `skillOverrides` in the home's `.claude/settings.json` and `settings.local.json` |
| `tools.own` | server names in the home's `.orca/bot-tools.json` |
| `tools.inherited` | names from `orca bot tools --bot <name>` |

The top-level `automations` list comes from one `orca automations list --json` call. Each entry contains its id, name, enabled state, rrule, trigger, events, timezone, bot id, workspace id, precheck command and SHA-256 of its prompt. Run history and timestamps such as `nextRunAt`, `lastRunAt` and `updatedAt` are excluded. The precheck command is stored verbatim; do not put secrets in it. The prompt itself is never stored. Entries are ordered by id.

Bot data contains names, sizes and hashes only: no URL, command argument, environment value, credential or file content. No sign-in state or listing order.

## check

| Exit | Meaning |
|---|---|
| 0 | Run the routine: something changed, there is no ledger, the ledger cannot be read, or anything failed |
| 1 | No bot or automation changed (`--skip-code N` uses N instead) |

It prints one line saying which bot or automation changed or what failed. An old ledger without `automations` causes one run; the next snapshot includes the list. If listing automations fails, check exits 0 and snapshot exits 2. It stops itself after 90 seconds (`--timeout` can only lower that) and exits 0.

## Precheck command line (Windows)

Orca runs `--precheck` through `cmd.exe`, with the bot's home as working directory and the Orca app's environment (checked in the code of Orca 1.4.299). Only exit 0 lets the run go on, and the default time limit is 60 seconds, so **set `--precheck-timeout 150`**.

```
<python.exe> <repo>\scripts\bot-audit\bot_audit.py check --ledger <ledger.md> --skip-code 10 & if errorlevel 11 (exit 0) else if errorlevel 10 (exit 1) else (exit 0)
```

Use full paths without spaces. The tail makes the skip happen only when the script itself answered "nothing changed" (10). A missing Python, a missing script or a crash, which would otherwise exit 1 or 2 and silently skip the routine for ever, runs it instead. Run now and `orca automations run` skip the precheck.

## Limits

- `orca bot tools` can fail for a bot with `Claude Code tool check is still closing` (seen on bots with a `composio` tool). That bot then takes the inherited list of bots on the same agent, only if they all agree, and is marked `inherited_borrowed` (not compared). A change to the inherited tools of that one bot alone is not seen while Orca keeps failing for it.
- Skill switches: only Claude Code's `skillOverrides` in the bot home is read. Not read: the user-wide `~/.claude/settings.json`, and the `disabledSkills` of an Orca project, which no CLI command shows.
- A bot from a paired computer has no local home, so `check` always answers "run".
- The home layout and `bot-tools.json` are Orca internals and can change in a release. If its own-tool names disagree with `orca bot tools`, `check` fails open.

Tests: `python scripts/tests/test_bot_audit.py` (FAKE bot homes, fake Orca CLI; also run by `scripts/tests/run.sh`).
