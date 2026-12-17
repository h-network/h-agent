# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Guards for the demo's rules: SDK only, no storage, no raw HTML from model text."""
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = (HERE / "app.js").read_text()
PAGE = (HERE / "index.html").read_text()


class DemoRules(unittest.TestCase):
    def test_only_the_sdk_talks_to_the_service(self):
        for banned in (r"\bfetch\s*\(", r"XMLHttpRequest", r"EventSource", r"WebSocket",
                       r"sendBeacon", r"/api/"):
            self.assertIsNone(re.search(banned, APP), banned)
        self.assertEqual(re.findall(r'^import .* from "(.*)";', APP, re.M), ["/sdk/index.js"])

    def test_no_storage_or_unsafe_rendering(self):
        for banned in (r"localStorage", r"sessionStorage", r"indexedDB", r"document\.cookie",
                       r"innerHTML", r"outerHTML", r"insertAdjacentHTML", r"document\.write",
                       r"\beval\s*\(", r"new Function", r"console\.", r"location\.(search|hash)"):
            self.assertIsNone(re.search(banned, APP), banned)

    def test_token_is_cleared_after_use_and_never_shown(self):
        self.assertIn('type="password"', PAGE)
        self.assertIn('$("token").value = ""', APP)
        self.assertNotRegex(APP, r"token\s*[:=]\s*[^$]*\.value[^;]*;\s*\n[^\n]*(textContent|log)")

    def test_page_has_no_inline_script_style_or_remote_resources(self):
        self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)", PAGE))
        self.assertIsNone(re.search(r"\sstyle=|\son\w+=", PAGE))
        self.assertIsNone(re.search(r'(src|href)="(https?:)?//', PAGE))

    def test_every_element_id_used_by_the_script_exists(self):
        used = set(re.findall(r'\$\("([a-z-]+)"\)', APP))
        have = set(re.findall(r'\bid="([a-z-]+)"', PAGE))
        self.assertEqual(used - have, set())


if __name__ == "__main__":
    unittest.main()
