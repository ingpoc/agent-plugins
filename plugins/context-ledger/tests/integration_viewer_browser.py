"""Rendered CL-3 acceptance. Set LEDGER_TEST_BROWSER to a Chromium executable."""

import json
import os
import sqlite3
import threading
from http.server import ThreadingHTTPServer

from test_viewer import ROOT, ViewerBase, _u
from context_ledger.viewer_local import make_handler

INTEGRATION_REQUIRES = "LEDGER_TEST_BROWSER pointing to a Chromium executable and Python Playwright"


class ViewerBrowserTests(ViewerBase):
    @classmethod
    def setUpClass(cls):
        browser = os.environ.get("LEDGER_TEST_BROWSER")
        if not browser or not os.path.isfile(browser) or not os.access(browser, os.X_OK):
            raise AssertionError(f"integration suite needs {INTEGRATION_REQUIRES}")
        try:
            import playwright.sync_api
        except ImportError as error:
            raise AssertionError(f"integration suite needs {INTEGRATION_REQUIRES}") from error
        super().setUpClass()

    def test_project_lookup_and_text_controls_render(self):
        from playwright.sync_api import sync_playwright

        ids = []
        for project in ("alpha", "beta", "gamma"):
            ids.append(self.store.save({"request_id": _u(), "type": "user_decision", "actor": "tester",
                                        "decision": f"Use the {project} checklist", "why": "Fixture",
                                        "entities": ["release"], "scope": f"project:{project}"}, mcp=True)["decision_id"])
        conn = sqlite3.connect(self.store.db_path)
        for did, project in zip(ids[:2], ("alpha", "other")):
            conn.execute("insert into access_log(ts,tool,caller,n,bytes,ids,ms,project) "
                         "values ('2026-11-26T00:00:00Z','find','tester',1,0,?,0,?)", (json.dumps([did]), project))
        conn.commit()
        conn.close()

        probe = ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **k: None)
        port = probe.server_address[1]
        probe.server_close()
        page_bytes = (ROOT / "ui/ledger-v2.html").read_bytes()
        server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(self.view, port, page_bytes))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, executable_path=os.environ["LEDGER_TEST_BROWSER"])
                try:
                    page = browser.new_page(viewport={"width": 1440, "height": 900})
                    page.set_default_timeout(5000)
                    page.goto(f"http://127.0.0.1:{port}/")
                    for did, project, lookup in zip(ids, ("alpha", "beta", "gamma"),
                            ("last lookup matched alpha", "last lookup from other · not this project", "no lookup yet")):
                        row = page.locator(f'button.row[data-id="{did}"]')
                        row.wait_for(state="visible")
                        self.assertEqual(row.locator(".proj").inner_text(), f"project {project}")
                        self.assertEqual(row.locator(".lk").inner_text(), lookup)
                        row.click()
                        self.assertEqual(page.locator(".trace dt", has_text="Project").locator("+ dd").inner_text(), f"project {project}")
                        self.assertIn(lookup, page.locator(".trace dt", has_text="Last lookup").locator("+ dd").inner_text())
                    label = page.locator("#sizeLabel")
                    self.assertEqual(label.inner_text(), "100%")
                    before = page.locator(f'button.row[data-id="{ids[0]}"] .proj').evaluate("e => parseFloat(getComputedStyle(e).fontSize)")
                    self.assertGreaterEqual(before, 16)
                    page.locator("#sizeUp").click()
                    self.assertNotEqual(label.inner_text(), "100%")
                    after = page.locator(f'button.row[data-id="{ids[0]}"] .proj').evaluate("e => parseFloat(getComputedStyle(e).fontSize)")
                    self.assertGreater(after, before)
                    page.reload()
                    self.assertGreater(page.locator(f'button.row[data-id="{ids[0]}"] .proj').evaluate("e => parseFloat(getComputedStyle(e).fontSize)"), before)
                    page.locator("#sizeDown").click()
                    self.assertEqual(label.inner_text(), "100%")
                finally:
                    browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


    def test_activity_failure_keeps_decisions_searchable_and_retries_only_activity(self):
        from playwright.sync_api import expect, sync_playwright

        probe = ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **k: None)
        port = probe.server_address[1]
        probe.server_close()
        page_bytes = (ROOT / "ui/ledger-v2.html").read_bytes()
        server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(self.view, port, page_bytes))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, executable_path=os.environ["LEDGER_TEST_BROWSER"])
                try:
                    page = browser.new_page(viewport={"width": 390, "height": 660})
                    page.set_default_timeout(5000)
                    query_calls = []
                    page.on("request", lambda r: query_calls.append(r.url) if "/api/query?" in r.url else None)
                    def outage(route):
                        route.fulfill(status=503, content_type="application/json",
                                      body='{"ok":false,"error":{"code":"fixture_unavailable"}}')
                    page.route("**/api/activity?*", outage)
                    page.goto(f"http://127.0.0.1:{port}/")
                    row = page.locator(f'button.row[data-id="{self.kite}"]')
                    row.wait_for(state="visible")
                    notice = page.locator("#activity-status")
                    notice.get_by_text("Activity couldn’t load.", exact=False).wait_for()
                    page.locator("#filterToggle").click()
                    self.assertTrue(page.locator("#f-outcome").is_disabled())
                    page.locator("#q").fill(self.kite)
                    expect(page.locator("button.row[data-id]")).to_have_count(1)
                    row.click()
                    page.locator("#dbody").get_by_text("Activity couldn’t load.", exact=False).wait_for()
                    page.keyboard.press("Escape")
                    page.locator("#t-outcomes").click()
                    page.locator("#outcomes").get_by_text("Activity couldn’t load.", exact=False).wait_for()
                    self.assertEqual(page.locator("#outcomes .kpis").count(), 0)
                    n_queries = len(query_calls)
                    page.unroute("**/api/activity?*", outage)
                    page.locator("#outcomes").get_by_role("button", name="Retry activity").click()
                    page.locator("#outcomes .kpis").wait_for()
                    self.assertTrue(page.locator("#p-decisions").is_hidden())
                    self.assertLessEqual(page.locator("html").evaluate("e => e.scrollWidth"), 391)
                    self.assertEqual(len(query_calls), n_queries)
                    page.locator("#t-decisions").click()
                    self.assertEqual(page.locator("button.row[data-id]").count(), 1)
                    self.assertFalse(page.locator("#f-outcome").is_disabled())
                    self.assertEqual(page.locator("#q").input_value(), self.kite)

                    page.route("**/api/query?*", outage)
                    page.reload()
                    page.get_by_text("Couldn't read the ledger.", exact=True).wait_for()
                    self.assertEqual(page.locator("button.row[data-id]").count(), 0)
                finally:
                    browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
