"""The profiles in docs/profiles: their settings work as printed, and the check that asks them about a change is right."""
import dataclasses
import json
import re
import types
import unittest

from somni import config
from tests import profiles as P

ROOT = P.ROOT


def schema(**changes):
    """The current settings with some defaults changed, or (None) removed."""
    then = types.SimpleNamespace(**{name: getattr(config, name) for name in dir(config) if not name.startswith("__")})
    then.SETTINGS = tuple(dataclasses.replace(s, default=changes[s.key]) if changes.get(s.key) is not None else s
                          for s in config.SETTINGS if s.key not in changes or changes[s.key] is not None)
    then.BY_KEY = {s.key: s for s in then.SETTINGS}
    return then


class Pages(unittest.TestCase):
    def each(self):
        pages = P.profiles()
        self.assertGreaterEqual(len(pages), 8)
        for name, text in pages.items():
            with self.subTest(name):
                yield name, text

    def test_every_example_is_accepted_in_the_file_it_names(self):
        for name, text in self.each():
            self.assertTrue(P.configs(text))
            out = P.resolve(text)
            self.assertEqual((out["errors"], out["warnings"]), ([], []))
            read = {key for key, value in out["settings"].items() if value["source"] != "default"}
            self.assertEqual(read, P.settings_set(text), "an example went unread")

    def test_examples_change_something(self):
        # A line that repeats a default teaches nothing, unless it pins the value on purpose and says so.
        for name, text in self.each():
            for _, body in P.configs(text):
                for key, value in config.flatten(config.parse(body)).items():
                    if value == config.BY_KEY[key].default:
                        line = next(l for l in body.splitlines() if l.strip().startswith(key.split(".")[1] + ":"))
                        self.assertIn("pinned", line, f"{key} is already {value!r} by default")

    def test_every_page_has_a_week_a_way_of_working_settings_and_an_opinion(self):
        for name, text in self.each():
            heads = re.findall(r"^## (.+)$", text, re.M)
            self.assertEqual([heads[0], heads[1], heads[3]], ["Is this you?", "A normal week", "Settings"])
            self.assertRegex(heads[2], r"^How .+ uses Somni$")
            self.assertRegex(heads[4], r"would say about a change$")
            labels = [re.findall(r"^- \*\*(.+?)\*\*", text.split(f"## {head}")[1].split("\n## ")[0], re.M) for head in (heads[0], heads[4])]
            self.assertEqual(labels, [["Sounds like:", "Ask:", "Borrow:"], ["Welcomes", "Objects", "Has to update"]])

    def test_setting_names_in_the_text_exist(self):
        for name, text in self.each():
            sections = "|".join(sorted({key.split(".")[0] for key in config.BY_KEY}))
            for key in re.findall(rf"`((?:{sections})\.[a-z_]+)`", text):
                self.assertIn(key, config.BY_KEY)
            for variable in re.findall(r"\bSOMNI_[A-Z_]+\b", text):
                self.assertTrue(variable in config.BY_ENV or variable in config.ENV_ONLY, variable)

    def test_the_index_and_the_readme_list_every_page(self):
        index, readme = (P.PAGES / "README.md").read_text(), (ROOT / "README.md").read_text()
        for name, _ in self.each():
            self.assertIn(f"]({name}.md)", index)
            self.assertIn(f"](docs/profiles/{name}.md)", readme)
        self.assertIn("docs/profiles/*.md", json.loads((ROOT / "package.json").read_text())["files"])


class SetupGuide(unittest.TestCase):
    """What an agent reads when someone asks it to install Somni."""
    TEXT = (ROOT / "skills" / "somni-setup" / "SKILL.md").read_text()

    def test_it_can_send_someone_to_every_profile_and_is_easy_to_find(self):
        for name in P.profiles():
            self.assertIn(f"](../../docs/profiles/{name}.md)", self.TEXT)
        readme = (ROOT / "README.md").read_text()
        self.assertLess(readme.index("](skills/somni-setup/SKILL.md)"), readme.index("pi install"), "agents may stop reading there")

    def test_pi_accepts_it_as_a_skill(self):
        head = self.TEXT.split("---")[1]
        self.assertIn("\nname: somni-setup\n", head)
        self.assertLessEqual(len(re.search(r"^description: (.+)$", head, re.M)[1]), 1024)
        self.assertIn("\ndisable-model-invocation: true\n", head)  # it costs no room in anyone's prompt

    def test_every_setting_it_suggests_is_accepted(self):
        suggested = re.findall(r"`([a-z_]+\.[a-z_]+)(?:: ([^`]+))?`", self.TEXT)
        self.assertGreater(len(suggested), 15)
        for key, value in suggested:
            if key == "somni.conf":
                continue
            with self.subTest(key):
                self.assertIn(key, config.BY_KEY)
                if value:
                    parsed = config.flatten(config.parse(f"{key}: {value}"))[key]
                    self.assertIsNone(config.check_value(config.BY_KEY[key], parsed)[1])
                    self.assertNotEqual(parsed, config.BY_KEY[key].default)

    def test_its_example_settings_load(self):
        examples = P.configs(self.TEXT)
        self.assertEqual(len(examples), 2)  # the comment to start with, and the day trader's file
        out = P.resolve("```yaml\n" + examples[1][1] + "```\n")
        self.assertEqual((out["errors"], out["warnings"]), ([], []))
        self.assertIn("cheese", out["settings"]["privacy.never"]["value"])


class Links(unittest.TestCase):
    def test_links_between_docs_resolve(self):
        def anchors(path):
            heads = re.findall(r"^#+ (.+)$", re.sub(r"^```.*?^```", "", path.read_text(), flags=re.M | re.S), re.M)
            plain = (re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", head) for head in heads)
            return {re.sub(r"[^\w\- ]", "", head.lower()).replace(" ", "-") for head in plain}
        broken = []
        for page in [ROOT / "README.md", ROOT / "CHANGELOG.md", ROOT / "EVALUATION.md", *sorted((ROOT / "docs").rglob("*.md")),
                     *sorted((ROOT / "skills").rglob("*.md"))]:
            for target, _, anchor in (link.partition("#") for link in re.findall(r"\]\((?!\w+:)([^)\s]+)\)", re.sub(
                    r"^```.*?^```|`[^`\n]*`", "", page.read_text(), flags=re.M | re.S))):
                path = (page.parent / target).resolve() if target else page
                if not path.exists() or (anchor and path.suffix == ".md" and anchor not in anchors(path)):
                    broken.append(f"{page.relative_to(ROOT)}: {target}#{anchor}")
        self.assertEqual(broken, [])


class AskingThem(unittest.TestCase):
    PAGE = ("# One\n\n```yaml\n# .pi/somni.conf\nindex:\n  bytes: 8192\n```\n\n`memory.decay` stays as it is. "
            "See [journal](../journal.md#x).\n")

    def test_no_change_touches_nobody(self):
        self.assertEqual(P.touched(self.PAGE, config, config, set()), [])

    def test_a_default_it_counts_on_moved(self):
        self.assertEqual(P.touched(self.PAGE, schema(**{"memory.decay": 0.9}), config, set()),
                         [("default", "memory.decay: 0.9 is now 0.5")])
        self.assertEqual(P.touched(self.PAGE, schema(**{"index.bytes": 1024}), config, set()),
                         [("default", "index.bytes: 1024 is now 4096 (its own value stays)")])

    def test_a_setting_it_mentions_is_gone(self):
        self.assertEqual(P.touched(self.PAGE, config, schema(**{"memory.decay": None}), set()),
                         [("update", "memory.decay, which its page mentions, is gone")])

    def test_a_setting_it_sets_is_no_longer_valid(self):
        found = P.touched(self.PAGE.replace("bytes", "octets"), config, config, set())
        self.assertEqual([kind for kind, _ in found], ["update"])
        self.assertIn("index.octets is not a Somni setting", found[0][1])

    def test_only_docs_it_links_count(self):
        self.assertEqual(P.touched(self.PAGE, config, config, {"docs/journal.md", "docs/dreams.md"}), [("docs", "docs/journal.md")])
