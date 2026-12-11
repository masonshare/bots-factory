"""Tests of scripts/bot-audit with FAKE bot homes and a fake Orca CLI."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
AUDIT = os.path.join(HERE, "..", "bot-audit")

FAKE_ORCA = r'''
import json, os, sys, time
cfg = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "cfg.json"), encoding="utf-8"))
def reply(result=None, ok=True):
    out = {"ok": ok, "result": result} if ok else {"ok": False, "error": {"message": "FAKE"}}
    sys.stdout.buffer.write(json.dumps(out).encode("utf-8"))
    sys.exit(0 if ok else 1)
time.sleep(cfg.get("sleep", 0))
if cfg.get("broken"):
    sys.exit(3)
if sys.argv[1:3] == ["automations", "list"]:
    reply({"automations": cfg["automations"]}, ok=not cfg.get("automation_error"))
if sys.argv[1:3] == ["bot", "list"]:
    reply({"bots": cfg["bots"]})
name = sys.argv[sys.argv.index("--bot") + 1]
if name in cfg.get("slow", []):
    time.sleep(30)
if name in cfg.get("refuse", []):
    reply(ok=False)
reply({"own": [{"name": n, "detail": "https://fake.invalid/SECRET"} for n in cfg["own"][name]],
       "inherited": [{"name": n} for n in cfg["inherited"]]})
'''


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


class BotAuditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bots = os.path.join(self.tmp, "bots")
        self.orca = os.path.join(self.tmp, "fake_orca.py")
        self.ledger = os.path.join(self.tmp, "ledger.md")
        write(self.orca, FAKE_ORCA)
        self.cfg = {"bots": [], "own": {}, "inherited": ["fake-b", "fake-a"],
                    "automations": [{"id": "fake-1", "name": "FAKE routine", "enabled": True,
                                     "rrule": "0 8 * * *", "prompt": "FAKE SECRET prompt",
                                     "bot": {"botId": "id-1"}, "workspaceId": "fake-workspace",
                                     "precheck": {"command": "FAKE command"}}]}
        self.add_bot("folder-one", "id-1", "FAKE Bot Một")
        self.add_bot("folder-two", "id-2", "FAKE Bot & Hai")

    def add_bot(self, folder, bot_id, name):
        home = os.path.join(self.bots, folder)
        write(os.path.join(home, "bot.json"), json.dumps({"id": bot_id, "name": name}))
        write(os.path.join(home, "SOUL.md"), "FAKE soul SECRET-SOUL")
        write(os.path.join(home, "skills", "fake-skill", "SKILL.md"), "FAKE SECRET-SKILL")
        write(os.path.join(home, ".orca", "bot-tools.json"), json.dumps(
            {"servers": [{"name": "fake-tool", "url": "https://fake.invalid/SECRET", "credential": "SECRET"}]}))
        self.cfg["bots"].append({"id": bot_id, "name": name, "agent": "claude"})
        self.cfg["own"][name] = ["fake-tool"]
        self.save()
        return home

    def save(self):
        write(os.path.join(self.tmp, "cfg.json"), json.dumps(self.cfg))

    def run_audit(self, *args, script=None):
        done = subprocess.run(
            [sys.executable, script or os.path.join(AUDIT, "bot_audit.py"), *args,
             "--orca", self.orca, "--bots-dir", self.bots], capture_output=True, timeout=60)
        return done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8")

    def check(self, *args, **kwargs):
        code, out, _ = self.run_audit("check", "--ledger", self.ledger, *args, **kwargs)
        return code, out.strip()

    def record(self):
        code, out, err = self.run_audit("snapshot")
        self.assertEqual(code, 0, err)
        out = out.replace("\r\n", "\n")
        write(self.ledger, "# FAKE ledger\n\n" + out)
        return out

    def home(self, folder, *parts):
        return os.path.join(self.bots, folder, *parts)

    def test_unchanged_skips(self):
        self.record()
        self.assertEqual(self.check(), (1, "KHÔNG ĐỔI: 2 bot"))
        self.assertEqual(self.check("--skip-code", "10")[0], 10)

    def test_automation_changes(self):
        for field, value in (("enabled", False), ("rrule", "0 9 * * *"),
                             ("prompt", "FAKE other"), ("precheck", {"command": "FAKE new"})):
            with self.subTest(field=field):
                self.record()
                self.cfg["automations"][0][field] = value
                self.save()
                code, out = self.check("--skip-code", "10")
                self.assertEqual(code, 0)
                self.assertIn("automation FAKE routine", out)
        self.record()
        self.cfg["automations"].append({"id": "fake-2", "name": "FAKE new", "enabled": True, "prompt": "FAKE"})
        self.save()
        self.assertIn("automation FAKE new (mới)", self.check()[1])
        self.record()
        self.cfg["automations"].pop()
        self.save()
        self.assertIn("automation FAKE new (không còn)", self.check()[1])

    def test_automation_run_fields_and_error(self):
        self.record()
        self.cfg["automations"][0].update({"lastRunAt": 1, "nextRunAt": 2, "updatedAt": 3})
        self.save()
        self.assertEqual(self.check("--skip-code", "10")[0], 10)
        self.cfg["automation_error"] = True
        self.save()
        self.assertEqual(self.check("--skip-code", "10")[0], 0)
        self.assertEqual(self.run_audit("snapshot")[0], 2)

    def test_old_ledger_without_automations(self):
        out = self.record()
        start = out.index("```json\n") + len("```json\n")
        end = out.index("\n```", start)
        data = json.loads(out[start:end])
        data.pop("automations")
        write(self.ledger, out[:start] + json.dumps(data) + out[end:])
        self.assertEqual(self.check("--skip-code", "10")[0], 0)
        self.record()
        self.assertEqual(self.check("--skip-code", "10")[0], 10)

    def test_snapshot_holds_names_only(self):
        out = self.record()
        self.assertNotIn("SECRET", out)
        self.assertNotIn("https", out)
        self.assertIn("fake-tool", out)

    def test_order_does_not_matter(self):
        self.record()
        self.cfg["bots"].reverse()
        self.cfg["inherited"].reverse()
        self.save()
        self.assertEqual(self.check()[0], 1)

    def test_each_kind_of_change_runs(self):
        changes = {
            "soul": lambda: write(self.home("folder-one", "SOUL.md"), "FAKE soul 2"),
            "skills": lambda: write(self.home("folder-one", "skills", "fake-skill", "extra.md"), "FAKE"),
            "skill_overrides": lambda: write(self.home("folder-one", ".claude", "settings.local.json"),
                                             json.dumps({"skillOverrides": {"fake-skill": "off"}})),
        }
        for kind, change in changes.items():
            with self.subTest(kind):
                self.record()
                change()
                self.assertEqual(self.check(), (0, "CÓ ĐỔI: FAKE Bot Một (%s)" % kind))

    def test_tool_changes_and_new_and_removed_bot(self):
        self.record()
        self.cfg["inherited"].append("fake-c")
        self.save()
        self.assertIn("(tools)", self.check()[1])
        self.record()
        self.add_bot("folder-three", "id-3", "FAKE Bot Ba")
        self.assertEqual(self.check(), (0, "CÓ ĐỔI: FAKE Bot Ba (bot mới)"))
        self.record()
        self.cfg["bots"].pop()
        self.save()
        self.assertEqual(self.check(), (0, "CÓ ĐỔI: FAKE Bot Ba (không còn)"))

    def test_refused_tools_borrow_inherited(self):
        self.record()
        self.cfg["refuse"] = ["FAKE Bot Một"]
        self.save()
        self.assertEqual(self.check()[0], 1)
        self.cfg["refuse"].append("FAKE Bot & Hai")
        self.save()
        code, out = self.check()
        self.assertEqual(code, 0)
        self.assertIn("failed", out)

    def test_slow_tools_call_borrows_inherited(self):
        self.record()
        self.cfg["slow"] = ["FAKE Bot Một"]
        self.save()
        self.assertEqual(self.check("--timeout", "40"), (1, "KHÔNG ĐỔI: 2 bot"))

    def test_latest_block_wins_and_bom_crlf_read(self):
        old = self.record()
        write(self.home("folder-one", "SOUL.md"), "FAKE soul 2")
        new = self.run_audit("snapshot")[1]
        with open(self.ledger, "w", encoding="utf-8-sig", newline="\r\n") as handle:
            handle.write(old + "\nghi chú FAKE\n\n" + new)
        self.assertEqual(self.check()[0], 1)

    def test_no_ledger_runs(self):
        self.assertEqual(self.check(), (0, "bot-audit: no ledger yet"))

    def test_unreadable_ledger_runs(self):
        good = self.record()
        for text in ("# FAKE empty", good.split("```\n<!--")[0], good.replace('"version": 1', '"version": '),
                     good + "\n<!-- bot-snapshot:v1 -->\ntruncated"):
            write(self.ledger, text)
            code, out = self.check()
            self.assertEqual(code, 0, out)
            self.assertIn("ledger", out)

    def test_orca_failure_runs(self):
        self.record()
        self.cfg["broken"] = True
        self.save()
        self.assertEqual(self.check()[0], 0)
        code, out, err = self.run_audit("snapshot")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("failed", err)

    def test_missing_orca_and_bad_arguments_run(self):
        self.record()
        self.orca = os.path.join(self.tmp, "no-such-orca")
        self.assertEqual(self.check()[0], 0)
        self.assertEqual(self.check("--nonsense")[0], 0)

    def test_load_failure_runs(self):
        self.record()
        for broken in ("this is not python (", None):
            copy = os.path.join(self.tmp, "copy-%s" % bool(broken))
            os.makedirs(copy)
            shutil.copy(os.path.join(AUDIT, "bot_audit.py"), copy)
            if broken:
                write(os.path.join(copy, "core.py"), broken)
            code, out = self.check(script=os.path.join(copy, "bot_audit.py"))
            self.assertEqual(code, 0, out)
            self.assertIn("bot-audit error", out)

    def test_time_limit_runs(self):
        self.record()
        self.cfg["sleep"] = 20
        self.save()
        code, out = self.check("--timeout", "2")
        self.assertEqual(code, 0)
        self.assertRegex(out, "time limit|timed out")

    def test_nothing_is_written(self):
        self.record()

        def state():
            found = {}
            for root, _, names in os.walk(self.tmp):
                for name in names:
                    with open(os.path.join(root, name), "rb") as handle:
                        found[os.path.join(root, name)] = handle.read()
            return found

        before = state()
        self.check()
        self.assertEqual(state(), before)


if __name__ == "__main__":
    unittest.main()
