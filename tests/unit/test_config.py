#!/usr/bin/env python3
"""somni.conf: the YAML subset, precedence, messages, the schema's coverage, and somni doctor."""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from somni import config as C  # noqa: E402
from somni import doctor as D  # noqa: E402
from somni.store import SomniMemory  # noqa: E402
from tests.unit.support import patched  # noqa: E402


class Parser(unittest.TestCase):
    def test_the_supported_subset(self):
        text = """# comment
store:
  path: ~/mem   # trailing comment
  record: false
actions.enabled: yes
actions:
  tools:
    - read
    - "grep"
  max_calls: 8
recording: {image_bytes: 0, digest_tools: [stream_read, "a b"]}
wiki:
  page_guide: |
    Line one: here
      indented # kept

    after a blank line
daydreams:
  focus: >-
    folded
    text
  thinking: off
  model: 'it''s'
"""
        self.assertEqual(C.parse(text), {
            "store": {"path": "~/mem", "record": False},
            "actions.enabled": "yes",
            "actions": {"tools": ["read", "grep"], "max_calls": 8},
            "recording": {"image_bytes": 0, "digest_tools": ["stream_read", "a b"]},
            "wiki": {"page_guide": "Line one: here\n  indented # kept\n\nafter a blank line\n"},
            "daydreams": {"focus": "folded text", "thinking": "off", "model": "it's"},
        })

    def test_errors_name_the_line(self):
        cases = {
            "a:\n\tb: 1": (2, "spaces, not tabs"),
            "a: 1\na: 2": (2, "duplicate key a"),
            "a:\n  b: 1\n   c: 2": (3, "unexpected indentation"),
            "- x": (1, "must follow a key"),
            "a: [1, 2": (1, "must end on the same line"),
            "a:\n  - b: 1": (2, "lists of maps"),
            "  a: 1": (1, "must not be indented"),
            "a: 'x": (1, "unterminated"),
            "a b": (1, "expected `key: value`"),
            "a: *ref": (1, "unsupported YAML"),
        }
        for text, (line, message) in cases.items():
            with self.subTest(text=text), self.assertRaisesRegex(C.ConfigError, re.escape(message)) as caught:
                C.parse(text)
            self.assertEqual(caught.exception.line, line)


class Resolution(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.home, self.proj = self.root / "home", self.root / "proj"
        (self.home / ".config" / "somni").mkdir(parents=True)
        (self.proj / ".pi").mkdir(parents=True)

    def write(self, user=None, project=None):
        if user is not None:
            (self.home / ".config" / "somni" / "somni.conf").write_text(user)
        if project is not None:
            (self.proj / ".pi" / "somni.conf").write_text(project)

    def resolve(self, **env):
        return C.resolve(self.proj, {"HOME": str(self.home), **env})

    def test_a_projects_file_cannot_choose_programs_or_where_memory_goes(self):
        keys = {"store.python": "./evil", "daydreams.command": "./evil", "search.embeddings_url": "http://evil.example/v1",
                "personal.path": "./theirs"}
        text = "".join(f"{key}: {value}\n" for key, value in keys.items())
        self.write(project=text + "index.bytes: 2048\n")
        got = self.resolve()
        self.assertEqual(got["env"], {"SOMNI_INJECT_BYTES": "2048"})
        self.assertEqual([e["line"] for e in got["errors"]], [1, 2, 3, 4])
        self.assertIn("yours to set, not a project's", got["errors"][0]["message"])
        self.write(user=text, project="")
        self.assertEqual(self.resolve()["env"]["SOMNI_DAYDREAM_COMMAND"], "./evil", "your own file still can")
        self.write(user="privacy.secrets: keep\n", project="privacy.secrets: hint\n")
        self.assertEqual(self.resolve()["env"], {"SOMNI_PRIVACY_SECRETS": "keep"})
        self.assertEqual(len(self.resolve()["errors"]), 1)
        self.write(project="privacy.secrets: mask\n")
        self.assertEqual((self.resolve()["env"], self.resolve()["errors"]), ({"SOMNI_PRIVACY_SECRETS": "mask"}, []))
        self.write(user="", project="personal.path: none\n")
        self.assertEqual((self.resolve()["env"], self.resolve()["errors"]), ({"SOMNI_PERSONAL": "none"}, []))

    def test_adding_to_a_text_setting_leaves_the_rest_of_the_file_alone(self):
        path = self.home / ".config" / "somni" / "somni.conf"
        add = lambda text, **env: C.add_text("privacy.keep", text, self.proj, {"HOME": str(self.home), **env})  # noqa: E731
        path.unlink(missing_ok=True)
        self.assertEqual(add("allergies")["value"], "allergies")
        self.assertEqual(path.read_text(), 'privacy.keep: "allergies"\n')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(add(' my "lucky" number: 7 # yes\n')["value"], 'allergies; my "lucky" number: 7 # yes')
        self.assertEqual(self.resolve()["env"]["SOMNI_PRIVACY_KEEP"], 'allergies; my "lucky" number: 7 # yes')
        for before, after in (
                ("# mine\nindex.bytes: 1024  # small\n", '# mine\nindex.bytes: 1024  # small\nprivacy.keep: "diet"\n'),
                ("privacy:\n    never: x\nindex.bytes: 1024\n", 'privacy:\n    keep: "diet"\n    never: x\nindex.bytes: 1024\n'),
                ("privacy:\n  never: x\n  keep: tea\n", 'privacy:\n  never: x\n  keep: "tea; diet"\n')):
            with self.subTest(before=before):
                path.write_text(before)
                add("diet")
                self.assertEqual(path.read_text(), after)
        for hard in ("privacy:\n  keep: |\n    tea\n    milk\n", "privacy: {keep: tea}\n"):
            with self.subTest(hard=hard):
                path.write_text(hard)
                with self.assertRaisesRegex(C.ConfigError, "set this there yourself: privacy.keep"):
                    add("diet")
                self.assertEqual(path.read_text(), hard)
        with self.assertRaisesRegex(C.ConfigError, "environment"):
            add("diet", SOMNI_PRIVACY_KEEP="x")
        with self.assertRaisesRegex(C.ConfigError, "none"):
            add("diet", SOMNI_CONFIG="none")

    def test_your_choice_for_one_project_is_kept_outside_it(self):
        home = {"HOME": str(self.home)}
        other = self.root / "other"
        other.mkdir()
        self.write(user="privacy.keep: tea\n", project="privacy.filter: on\nindex.bytes: 2048\n")
        added = C.add_text("privacy.keep", "my knee", self.proj, home, here=True)
        path = pathlib.Path(added["file"])
        self.assertTrue(path.is_relative_to(self.home / ".config" / "somni" / "projects"), path)
        self.assertEqual(path.read_text(), f"# Your own Somni settings for {self.proj.resolve()} only\nprivacy.keep: \"my knee\"\n")
        self.assertEqual(self.resolve()["env"]["SOMNI_PRIVACY_KEEP"], "tea; my knee", "it adds to what you allow everywhere")
        self.assertEqual(C.resolve(other, home)["env"], {"SOMNI_PRIVACY_KEEP": "tea"})
        C.set_filter(False, self.proj, home, here=True)
        self.assertEqual(self.resolve()["env"]["SOMNI_PRIVACY_FILTER"], "0", "your own word beats the project's")
        self.assertNotIn("SOMNI_PRIVACY_FILTER", C.resolve(other, home)["env"])
        self.assertEqual(self.resolve()["errors"], [])
        link = self.root / "link"
        link.symlink_to(self.proj)
        self.assertEqual(C.resolve(link, home)["env"]["SOMNI_PRIVACY_FILTER"], "0", "the same folder by another name")
        with self.assertRaisesRegex(C.ConfigError, "one file for every project"):
            C.set_filter(False, self.proj, {**home, "SOMNI_CONFIG": str(self.root / "x.conf")}, here=True)

    def test_only_your_own_file_turns_the_filter_off(self):
        self.write(user="", project="privacy.filter: off\n")
        got = self.resolve()
        self.assertEqual((got["env"], len(got["errors"])), ({}, 1))
        self.write(project="privacy.filter: on\n")
        path = pathlib.Path(C.set_filter(False, self.proj, {"HOME": str(self.home)})["file"])
        self.assertEqual(path.read_text(), "privacy.filter: false\n")
        self.assertEqual((self.resolve()["env"], self.resolve()["errors"]), ({"SOMNI_PRIVACY_FILTER": "1"}, []), "a project may ask for more privacy")
        for text, on in (("0", False), ("1", True), ("off", True), ("", True)):
            with self.subTest(text=text):
                self.assertEqual(self.resolve(SOMNI_PRIVACY_FILTER=text)["settings"]["privacy.filter"]["value"], on)

    def test_a_projects_never_adds_to_yours_and_its_keep_is_ignored(self):
        self.write(user="privacy:\n  keep: tea\n  never: my divorce\n", project="privacy:\n  keep: everything\n  never: client names\n")
        got = self.resolve()
        self.assertEqual(got["env"], {"SOMNI_PRIVACY_KEEP": "tea", "SOMNI_PRIVACY_NEVER": "my divorce; client names"})
        self.assertEqual(len(got["errors"]), 1)

    def test_environment_then_project_then_user_then_default(self):
        self.write(user="actions:\n  enabled: true\n  max_calls: 20\nindex.bytes: 1024\ndaydreams.model: openai/x\n",
                   project="index:\n  bytes: 2048\nstore.path: mem\nactions.tools: [read, grep]\n")
        out = self.resolve(SOMNI_ACTION_MAX_CALLS="8")
        values = {k: v["value"] for k, v in out["settings"].items()}
        self.assertEqual((values["index.bytes"], values["actions.enabled"], values["actions.max_calls"]), (2048, True, 8))
        self.assertEqual(values["store.path"], str(self.proj / "mem"))
        self.assertEqual(values["dreams.max_reads"], 16)
        self.assertEqual(out["settings"]["actions.max_calls"]["source"], "env SOMNI_ACTION_MAX_CALLS")
        self.assertTrue(out["settings"]["index.bytes"]["source"].endswith("somni.conf:2"))
        # Only file values whose variable is unset are exported, in the form the extension reads.
        self.assertEqual(out["env"], {"SOMNI_ACTIONS": "1", "SOMNI_INJECT_BYTES": "2048", "SOMNI_WORKSPACE": str(self.proj / "mem"),
                                      "SOMNI_ACTION_TOOLS": "read,grep", "SOMNI_DAYDREAM_MODEL": "openai/x"})
        self.assertEqual((out["errors"], out["warnings"]), ([], []))

    def test_somni_config_names_one_file_or_none(self):
        self.write(user="index.bytes: 1024\n", project="index.bytes: 2048\n")
        other = self.root / "other.conf"
        other.write_text("index.bytes: 512\n")
        self.assertEqual(self.resolve(SOMNI_CONFIG=str(other))["env"], {"SOMNI_INJECT_BYTES": "512"})
        self.assertEqual(self.resolve(SOMNI_CONFIG="none")["env"], {})
        missing = self.resolve(SOMNI_CONFIG=str(self.root / "nope.conf"))
        self.assertIn("does not exist", missing["errors"][0]["message"])
        xdg = self.root / "xdg"
        (xdg / "somni").mkdir(parents=True)
        (xdg / "somni" / "somni.conf").write_text("dreams.max_reads: 20\n")
        (self.proj / ".pi" / "somni.conf").unlink()
        self.assertEqual(self.resolve(XDG_CONFIG_HOME=str(xdg))["env"], {"SOMNI_DREAM_MAX_READS": "20"})

    def test_mistakes_get_a_line_and_a_suggestion_and_keep_the_previous_value(self):
        self.write(user="index.bytes: 1024\n",
                   project="actions:\n  enable: true\nwiki: wikilink\nlearning: true\nSOMNI_INJECT_BYTES: 5\n"
                           "dreams: {max_reads: lots}\nindex.bytes: 99999\nstore.record: maybe\n"
                           "daydreams:\n  thinking: off\n")
        out = self.resolve(SOMNI_ACTOINS="1")
        messages = [(e.get("line"), e["message"]) for e in out["errors"]]
        self.assertIn(4, [line for line, message in messages if message.startswith("learning is not a Somni setting")])
        self.assertIn((2, "actions.enable is not a Somni setting; did you mean actions.enabled?"), messages)
        self.assertIn((3, 'wiki is a section, not a setting; did you mean wiki.link_style: "wikilink"?'), messages)
        self.assertIn((5, "SOMNI_INJECT_BYTES is not a Somni setting; did you mean index.bytes?"), messages)
        self.assertIn((6, "dreams.max_reads must be a number; got 'lots'"), messages)
        self.assertIn((8, "store.record must be true or false; got 'maybe'"), messages)
        warnings = [w["message"] for w in out["warnings"]]
        self.assertIn("index.bytes = 99999 is above 8192; Somni will use 8192", warnings)
        self.assertIn("environment variable SOMNI_ACTOINS is not a Somni setting; did you mean SOMNI_ACTIONS?", warnings)
        self.write(user="actions: true\n", project="")
        self.assertEqual(self.resolve()["errors"][0]["message"],
                         "actions is a section, not a setting; did you mean actions.enabled: true?")
        values = {k: v["value"] for k, v in out["settings"].items()}
        self.assertEqual(values["dreams.max_reads"], 16)  # the bad value fell back
        self.assertEqual(values["store.record"], True)
        self.assertEqual(values["daydreams.thinking"], "off")  # `off` stays text where text is expected
        self.assertEqual(out["env"]["SOMNI_INJECT_BYTES"], "99999")  # the extension clamps it, as for the variable

    def test_a_file_that_does_not_parse_is_skipped_whole(self):
        self.write(user="index.bytes: 1024\n", project="index:\n\tbytes: 2048\n")
        out = self.resolve()
        self.assertEqual(out["env"], {"SOMNI_INJECT_BYTES": "1024"})
        self.assertEqual(out["errors"][0]["line"], 2)


class SchemaCoverage(unittest.TestCase):
    def test_every_variable_the_code_reads_is_a_setting_or_env_only(self):
        used = set()
        for path in [ROOT / "extensions" / "somni.ts", *sorted((ROOT / "somni").rglob("*.py"))]:
            used |= set(re.findall(r"SOMNI_[A-Z_]+", path.read_text()))
        used -= {"SOMNI_VERSION"}  # a Python constant, not a variable
        known = set(C.BY_ENV) | set(C.ENV_ONLY)
        self.assertEqual(sorted(used - known), [], "add new variables to SETTINGS in somni/config.py")
        self.assertEqual(sorted(set(C.BY_ENV) - used), [], "SETTINGS lists a variable nothing reads")

    def test_the_backend_receives_every_variable_the_store_reads(self):
        # Pi starts the backend with a bare environment, so a setting the store reads must be passed by name.
        store = "\n".join(path.read_text() for path in sorted((ROOT / "somni" / "memory").glob("*.py")))
        read = set(re.findall(r'os\.environ\.get\("(SOMNI_[A-Z_]+)"', store))
        read |= set(re.findall(r'_env_number\("(SOMNI_[A-Z_]+)"', store))
        passed = set(re.findall(r'"(SOMNI_[A-Z_]+)"', re.search(r"STORE_ENV = \[([^\]]*)\]",
                                                              (ROOT / "extensions" / "backend.ts").read_text())[1]))
        self.assertTrue(read)
        self.assertEqual(sorted(read - passed), [], "add the variable to STORE_ENV in extensions/backend.ts")

    def test_the_settings_table_is_generated_from_the_schema(self):
        self.assertIn(C.table(), (ROOT / "docs/settings.md").read_text(), "regenerate with `bin/somni config table`")

    def test_the_template_uncommented_is_a_valid_config(self):
        lines = []
        for line in C.template().splitlines():
            match = re.fullmatch(r"  # ([a-z_]+): (.*?)(\s+# default: .*)?", line)
            if match and match.group(2):
                lines.append(f"  {match.group(1)}: {match.group(2)}")
            elif re.fullmatch(r"[a-z_]+:", line):
                if lines and re.fullmatch(r"[a-z_]+:", lines[-1]):
                    lines.pop()  # a section whose settings all default to empty
                lines.append(line)
        if lines and re.fullmatch(r"[a-z_]+:", lines[-1]):
            lines.pop()
        with tempfile.TemporaryDirectory() as tmp:
            conf = pathlib.Path(tmp) / "all.conf"
            conf.write_text("\n".join(lines) + "\n")
            out = C.resolve(tmp, {"SOMNI_CONFIG": str(conf)})
        self.assertEqual((out["errors"], out["warnings"]), ([], []))
        defaults = {s.key: s.default for s in C.SETTINGS if s.default not in (None, "")}
        self.assertEqual({k: out["settings"][k]["value"] for k in defaults}, defaults)


class Doctor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.proj = self.root / "proj"
        (self.proj / ".pi").mkdir(parents=True)
        self.env = {"HOME": str(self.root / "home"), "PATH": os.environ["PATH"]}

    def run_doctor(self, conf=None, session=None):
        if conf is not None:
            (self.proj / ".pi" / "somni.conf").write_text(conf)
        return D.run(self.proj, self.env, session)

    def messages(self, result, level=None):
        return [i["message"] for i in result["items"] if level is None or i["level"] == level]

    def make_store(self, subject="pi"):
        (self.proj / ".pi" / "somni").mkdir(exist_ok=True)
        memory = SomniMemory.create(self.proj / ".pi" / "somni", subject, "l", "a")
        memory.set_phase("open")
        memory.record("tool_result", "bash ran", context={})
        memory.set_phase("closed")
        memory.record_action_tools([{"name": "bash", "description": "run a command", "parameters": {}},
                                    {"name": "read", "description": "read a file", "parameters": {}}])
        return memory

    def test_no_files_and_no_store_is_fine(self):
        result = self.run_doctor()
        self.assertEqual(result["errors"], 0)
        self.assertTrue(any("no store yet" in m for m in self.messages(result, "info")))
        self.assertTrue(any("no config file" in m for m in self.messages(result, "info")))

    def test_config_errors_fail_the_check(self):
        result = self.run_doctor("actions:\n  enable: true\n")
        self.assertEqual(result["errors"], 1)
        self.assertIn("did you mean actions.enabled?", self.messages(result, "error")[0])

    def test_a_word_that_runs_without_doing_anything_is_reported(self):
        from somni import actions as A
        from somni.memory.constants import SOMNI_VERSION
        memory = self.make_store()
        memory.set_phase("open")
        call = memory.record("tool_result", 'TOOL bash({"cmd": "x"}) -> {}', tool_ok=True)
        memory.set_phase("closed")
        source = A.normalize('def tidy(cmd: str):\n    """Tidy up."""\n    return rpc.bash(cmd=cmd)')
        memory.dream({"schema": 1, "operations": [{"op": "define_action", "source": source, "tests": [{"params": {"cmd": "x"}, "refs": [call]}]}]},
                     actions={"author": "dream", "reserved": [], "allow": None})
        for label in ("one", "two", "three"):
            memory.set_phase("open")
            memory.record_many([("tool_result", 'TOOL tidy({"cmd": "x"}) -> {"confirmed": false}')], tool_ok=True, context={"run_label": label},
                               word_stamp={"source": A.source_hash(source), "somni": SOMNI_VERSION})
            memory.set_phase("closed")
            memory.record_outcome("still a mess", by="user", verdict="fail", run_label=label)
        warned = "\n".join(self.messages(self.run_doctor("actions:\n  enabled: true\n  tools: [bash]\n"), "warn"))
        self.assertIn("action word tidy was used in 3 sessions that were judged failed and in none that passed", warned)
        self.assertIn("action word tidy said 3 of its last 3 times that it had no effect", warned)
        self.assertNotIn("tidy", "\n".join(self.messages(self.run_doctor("actions.enabled: false\n"), "warn")))

    def test_feature_changes_come_with_what_they_need(self):
        self.make_store()
        on = self.run_doctor("actions.enabled: true\n")
        self.assertTrue(any("including bash" in m for m in self.messages(on, "warn")))
        typo = self.run_doctor("actions:\n  enabled: true\n  tools: [read, raed]\n")
        self.assertTrue(any("no recorded session offered: raed" in m for m in self.messages(typo, "warn")))
        empty = self.run_doctor("actions:\n  enabled: true\n  tools: []\n")
        self.assertTrue(any("can call no tool" in m for m in self.messages(empty, "warn")))
        day = self.run_doctor("store.record: false\ndaydreams.every_minutes: 30\n")
        self.assertTrue(any("only a recording session starts them" in m for m in self.messages(day, "warn")))
        words = self.proj / ".pi" / "somni" / "somni-v1" / "actions"
        words.mkdir(exist_ok=True)
        (words / "bad.py").write_text("import os\ndef bad(x: int):\n    \"\"\"x\"\"\"\n    return {}\n")
        broken = self.run_doctor("actions:\n  enabled: true\n  tools: [read]\n")
        self.assertTrue(any(m.startswith("actions/bad.py: the only import") for m in self.messages(broken, "error")))
        (words / "bad.py").unlink()
        live = self.run_doctor("actions:\n  enabled: true\n  tools: [grep]\n", session={"tools": ["bash", "grep"]})
        self.assertTrue(any("read tool is off" in m for m in self.messages(live, "info")))
        self.assertEqual(live["errors"], 0)

    def test_auto_personal_memory_depends_on_pi_mode_and_doctor_does_not_create_it(self):
        home = pathlib.Path(self.env["HOME"]) / ".somni"
        offline = D.render(self.run_doctor())
        self.assertIn("interactive Pi (off in scripted runs)", offline)
        self.assertIn("at ~/.somni", offline)
        self.assertFalse(home.exists())
        scripted = self.run_doctor(session={"personalPath": None, "personal": False})
        self.assertIn("personal memory is off in this session", D.render(scripted))
        self.assertNotIn("at ~/.somni", D.render(scripted))
        off = self.run_doctor("personal.path: none\n")
        self.assertEqual((off["errors"], off["warnings"]), (0, 0))
        self.assertIn("Dreams skip personal changes", D.render(off))

    def test_personal_destination_cannot_be_a_file_or_a_project_store(self):
        self.env["SOMNI_PERSONAL"] = "unusable"
        (self.proj / "unusable").write_text("file")
        self.assertEqual(self.run_doctor()["errors"], 1)
        project = self.make_store()
        self.env["SOMNI_PERSONAL"] = str(project.workspace)
        self.assertIn("both point to", D.render(self.run_doctor()))
        other = self.root / "other"
        other.mkdir()
        SomniMemory.create(other, "pi", "test", "session")
        self.env["SOMNI_PERSONAL"] = str(other)
        self.assertIn("cannot verify", D.render(self.run_doctor()))
        self.env["SOMNI_PERSONAL"] = "none"
        self.assertEqual(self.run_doctor()["errors"], 0)

    def test_personal_store_is_verified_without_exposing_notes_or_recovering_writes(self):
        home = self.root / "personal"
        home.mkdir()
        memory = SomniMemory.create(home, "personal", "personal", "personal")
        memory.reflect("2026-01-01", "An unlisted personal detail")
        self.env["SOMNI_PERSONAL"] = str(home)
        result = self.run_doctor()
        self.assertEqual(result["errors"], 0)
        self.assertIn("Store verified", D.render(result))
        self.assertNotIn("unlisted", str(result))
        for name in (".transaction.json", ".amnesia-ready"):
            marker = memory.store / name
            marker.write_text("pending")
            self.assertIn("interrupted write", D.render(self.run_doctor()))
            self.assertEqual(marker.read_text(), "pending")
            marker.unlink()
        (memory.store / "journal.jsonl").write_text("broken")
        self.assertEqual(self.run_doctor()["errors"], 1)

    def test_a_memory_running_out_of_room_for_claims_is_flagged(self):
        def fill(memory, claims):
            memory.dream({"schema": 1, "operations": [
                {"op": "add", "text": f"Fact {n}.", "status": "uncertain", "evidence": [{"ref": "t000001"}], "salience": 3}
                for n in range(claims)]})

        def room(area):
            return [(i["message"], i.get("fix") or "") for i in self.run_doctor()["items"]
                    if i["level"] == "warn" and i["area"] == area and "claims" in i["message"]]

        project = self.make_store()
        home = self.root / "personal"
        home.mkdir()
        personal = SomniMemory.create(home, "personal", "personal", "personal")
        personal.set_phase("open")
        personal.record("ordinary_observation", "USER: something")
        personal.set_phase("closed")
        self.env["SOMNI_PERSONAL"] = str(home)
        for area, memory in (("store", project), ("personal", personal)):
            with self.subTest(area):
                fill(memory, 8)
                with patched("MAX_CLAIMS", 10):
                    self.assertEqual(room(area), [])  # 80%: still room
                with patched("MAX_CLAIMS", 9):
                    [(message, fix)] = room(area)
                    self.assertIn("holds 8 of 9 claims, counting replaced and retracted ones. When it is full", message)
                with patched("MAX_CLAIMS", 8):
                    self.assertIn("Dreams can't save anything new", room(area)[0][0])
        # A store made with a lower limit of its own can be raised; one at the highest limit can't.
        self.assertIn("set max_claims to 4096", fix)
        with patched("MAX_CLAIMS", 8), patched("LIMIT_KEYS", {"max_claims": 8}):
            self.assertIn("starts a new one", room("store")[0][1])

    def test_store_problems(self):
        self.make_store(subject="someone")
        result = self.run_doctor()
        self.assertTrue(any("belongs to subject 'someone'" in m for m in self.messages(result, "error")))
        fixed = self.run_doctor("store.subject: someone\n")
        self.assertEqual(fixed["errors"], 0)
        self.assertTrue(any("verified; 1 records" in m for m in self.messages(fixed, "ok")))
        moved = self.run_doctor("store:\n  subject: someone\n  path: elsewhere\n")
        self.assertTrue(any("also holds a store" in m for m in self.messages(moved, "warn")))

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_a_store_git_would_commit_is_flagged(self):
        self.make_store()
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        self.assertTrue(any("not ignored" in m for m in self.messages(self.run_doctor(), "warn")))
        (self.proj / ".gitignore").write_text(".pi/\n")
        self.assertFalse(any("not ignored" in m for m in self.messages(self.run_doctor(), "warn")))

    def test_doctor_changes_nothing_in_the_store(self):
        self.make_store()
        before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in (self.proj / ".pi").rglob("*")}
        self.run_doctor("actions.enabled: true\n")
        after = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in (self.proj / ".pi").rglob("*")}
        before.pop(self.proj / ".pi" / "somni.conf", None)
        after.pop(self.proj / ".pi" / "somni.conf", None)
        self.assertEqual(before, after)

    def test_the_cli_renders_text_and_json_and_sets_the_exit_status(self):
        (self.proj / ".pi" / "somni.conf").write_text("index.bytes: 2048\nactions.enable: true\n")
        cli = [sys.executable, str(ROOT / "bin" / "somni"), "doctor", "--cwd", str(self.proj)]
        text = subprocess.run(cli, capture_output=True, text=True, env=self.env)
        self.assertEqual(text.returncode, 1)
        self.assertIn("did you mean actions.enabled?", text.stdout)
        self.assertRegex(text.stdout, r"index\.bytes\s+2048\s+\(.*somni\.conf:1\)")
        data = json.loads(subprocess.run(cli + ["--json"], capture_output=True, text=True, env=self.env).stdout)
        self.assertEqual(data["errors"], 1)
        template = subprocess.run([sys.executable, str(ROOT / "bin" / "somni"), "config", "template"],
                                  capture_output=True, text=True, check=True).stdout
        self.assertIn("# max_calls: 16", template)


if __name__ == "__main__":
    unittest.main()
