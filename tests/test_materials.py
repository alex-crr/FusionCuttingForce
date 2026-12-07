import os
import tempfile
import unittest
from unittest.mock import patch

import materials


class TestMaterials(unittest.TestCase):
    def test_material_db_shape(self):
        self.assertIn(materials.DEFAULT_KEY, materials.MATERIALS)
        for k, m in materials.MATERIALS.items():
            self.assertGreater(m["kc11"], 0, k)
            self.assertGreater(m["mc"], 0, k)
            self.assertLess(m["mc"], 0.5, k)
            self.assertLessEqual(m["rake_min"], m["rake_max"], k)

    def test_get_falls_back_to_default(self):
        m = materials.get("nonexistent_key")
        self.assertEqual(m, materials.MATERIALS[materials.DEFAULT_KEY])

    def test_get_returns_fallback_when_materials_empty(self):
        with patch.object(materials, "MATERIALS", {}):
            m = materials.get("al7075")
            self.assertGreater(m["kc11"], 0)

    def test_load_materials_handles_corrupt_and_missing_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = os.path.join(tmp, "bad.json")
            with open(bad, "w", encoding="utf-8") as f:
                f.write("{not valid json")
            self.assertEqual(materials.load_materials(bad), {})
            self.assertEqual(materials.load_materials(os.path.join(tmp, "missing.json")), {})


if __name__ == "__main__":
    unittest.main()
