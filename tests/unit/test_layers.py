"""How the parts of somni/memory fit together: each builds only on the ones listed before it."""

import ast
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
MEMORY = ROOT / "somni" / "memory"
LAYERS = [
    # small helpers
    "errors", "constants", "hashing", "clock", "siblings", "files", "evidence", "ranking",
    # the parts of SomniMemory, one class each
    "storage", "images", "transcript", "forgetting", "claims", "wiki", "journal", "words", "dreams", "recall", "reports",
    "memory",
    # what runs on top of a memory
    "sessions", "recent", "personal", "exact", "passes", "requests", "backend", "cli",
]


class Layers(unittest.TestCase):
    def test_every_module_has_a_place(self):
        self.assertEqual(sorted(p.stem for p in MEMORY.glob("*.py") if p.stem != "__init__"), sorted(LAYERS))

    def test_modules_import_only_from_layers_below(self):
        for place, name in enumerate(LAYERS):
            for node in ast.walk(ast.parse((MEMORY / f"{name}.py").read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom) and node.level == 1:
                    with self.subTest(name, imports=node.module):
                        self.assertIn(node.module, LAYERS[:place])

    def test_a_method_belongs_to_one_part(self):
        from somni.store import SomniMemory
        owners = {}
        for part in SomniMemory.__bases__:
            for name in vars(part):
                if not name.startswith("__") or name == "__init__":
                    self.assertNotIn(name, owners, f"{part.__name__} and {owners.get(name)} both define {name}")
                    owners[name] = part.__name__

    def test_no_test_patches_the_facade(self):
        """somni.store only passes names on: a patch there changes nothing, and the test would pass for the wrong reason."""
        for path in (ROOT / "tests").rglob("*.py"):
            with self.subTest(path.name):
                self.assertIsNone(re.search(r'patch\.object\(\s*(?:S|layered|store), "|patch\("somni\.store\.',
                                            path.read_text(encoding="utf-8")))


class SharedWithTheExtension(unittest.TestCase):
    """What somni.ts and the Python side must agree on."""
    extension = (ROOT / "extensions" / "somni.ts").read_text(encoding="utf-8")

    def test_both_dreamers_read_the_same_guides(self):
        from somni import dream
        sections = re.findall(r"(?m)^## (\w+)$", (ROOT / "somni" / "guides.md").read_text(encoding="utf-8"))
        self.assertEqual(sorted(re.findall(r'= guide\("(\w+)"', self.extension)), sorted(sections))
        for name in sections:
            text = getattr(dream, f"{name.upper()}_GUIDE")
            self.assertGreater(len(text), 400)
            self.assertNotRegex(text, r"[{}\n]")
        used = re.search(r'guide\("time", \{([\s\S]*?)\}\);', self.extension)[1]
        self.assertEqual(set(re.findall(r"\{(\w+)\}", (ROOT / "somni" / "guides.md").read_text())) - {"names"},
                         set(re.findall(r"(?m)(?:^|\s)(\w+): ['\"]", used)))

    def test_the_kinds_of_private_detail_have_the_same_names(self):
        from somni.privacy import KINDS
        table = re.search(r"const SENSITIVE: [^=]* = \{([\s\S]*?)\};", self.extension)[1]
        self.assertEqual(dict(re.findall(r'(\w+): "([^"]*)"', table)), {kind: named for kind, (_, named) in KINDS.items()})


if __name__ == "__main__":
    unittest.main()
