import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class RedesignWrapTests(unittest.TestCase):
    def test_redesign_wrap_and_scale_controls(self):
        template = (ROOT / "ui" / "template.html").read_text()
        app = (ROOT / "ui" / "app.js").read_text()
        dashboard = (ROOT / "ui" / "dashboard.html").read_text()
        self.assertIn("flex-wrap:wrap", template)
        self.assertIn("font-size:1rem", template)
        self.assertIn("data-scale", app)
        self.assertIn("A−", app)
        self.assertIn("A+", app)
        self.assertIn("data-scale", dashboard)
        self.assertIn("A+", dashboard)


if __name__ == "__main__":
    unittest.main()
