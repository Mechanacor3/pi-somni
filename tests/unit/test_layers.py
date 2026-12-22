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


if __name__ == "__main__":
    unittest.main()
