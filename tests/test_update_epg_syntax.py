"""Regression tests for embedded JavaScript in the ClickTheCity browser fallback."""
import ast
import pathlib
import unittest
import warnings


ROOT = pathlib.Path(__file__).resolve().parents[1]
UPDATE_EPG = ROOT / "scripts" / "update_epg.py"


class UpdateEpgBrowserRegexTests(unittest.TestCase):
    def test_compiles_without_invalid_escape_warnings(self):
        source = UPDATE_EPG.read_text(encoding="utf-8")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            compile(source, str(UPDATE_EPG), "exec")

        invalid_escape_warnings = [
            warning for warning in caught
            if issubclass(warning.category, (SyntaxWarning, DeprecationWarning))
        ]
        self.assertEqual(
            invalid_escape_warnings,
            [],
            msg="update_epg.py emitted invalid-escape warnings: "
            + "; ".join(str(warning.message) for warning in invalid_escape_warnings),
        )

    def test_browser_wait_regex_reaches_javascript_intact(self):
        source = UPDATE_EPG.read_text(encoding="utf-8")
        tree = ast.parse(source)
        scripts = [
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "document.body" in node.value
            and "innerText" in node.value
        ]
        expected = r"/\b\d{1,2}:\d{2}\s*[AP]M\s*[–—-]\s*\S+/gi"
        self.assertTrue(scripts, "Browser wait_for_function JavaScript was not found")
        self.assertTrue(
            any(expected in script for script in scripts),
            "JavaScript regex was not preserved as the intended expression",
        )
        self.assertTrue(
            all("\x08" not in script for script in scripts),
            "A Python backspace escape leaked into the JavaScript",
        )


if __name__ == "__main__":
    unittest.main()
