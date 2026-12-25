"""Synthetic transport tests: never launch ego-browser or connect to a database."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from src.core.collection import CollectionError, atomic_json, browser_script, collect, fetch_rendered, validate_manifest


def entry(identity):
    return {"sourceId": identity, "sourceUrl": f"https://www.diningcode.com/profile.php?rid={identity}",
            "name": "Synthetic " + identity, "address": "Synthetic address"}


def html(name="삼겹살 무한리필"):
    return f'''<div class="menu-info-wrapper"><div class="first-line">
    <p class="restaurant-menu-item"><span class="restaurant-menu">{name}</span></p>
    <p class="restaurant-price">19,000원</p></div></div>
    <li class="hour"><div class="hour-main-grid"><span id="today-main-hours"
    class="today-main-hours">11:00-22:00</span></div></li>
    <div class="review">PRIVATE REVIEW 고기 무한리필</div><p>ACCOUNT SECRET</p>'''


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fixtures = self.root / "fixtures"
        self.fixtures.mkdir()
        self.cp, self.out, self.report = [self.root / name for name in ("checkpoint.json", "export.json", "report.json")]
        self.sleep = patch("src.core.collection.time.sleep").start()
        self.addCleanup(patch.stopall)
        self.browser = patch("src.core.collection.fetch_rendered", side_effect=AssertionError("Network forbidden")).start()

    def fixture(self, identity, content):
        (self.fixtures / f"{identity}.html").write_text(content, encoding="utf-8")

    def run_collection(self, entries, **kwargs):
        return collect(entries, self.cp, self.out, self.report, offline_html_dir=self.fixtures, **kwargs)

    def test_full_pipeline_main_ordinary_missing_resume(self):
        self.fixture("main", html())
        self.fixture("ordinary", html("냉면"))
        self.fixture("missing", "<h1>No menu</h1>")
        entries = [entry(i) for i in ("main", "ordinary", "missing")]
        result = self.run_collection(entries)
        self.assertEqual((result["succeeded"], result["errors"], result["exported"]), (2, 1, 2))
        self.assertEqual(result["records"][-1]["status"], "missing_menu")
        self.assertEqual(result["mode"], "synthetic/offline")
        data = json.loads(self.out.read_text(encoding="utf-8"))
        main, ordinary = data["stores"]
        self.assertEqual(main["eligibility"]["scope"], "main_meal")
        self.assertEqual(main["eligibility"]["currentness"], "unverified")
        self.assertIn("11:00-22:00", main["openHours"])
        self.assertEqual(ordinary["eligibility"]["offerings"], [])
        self.assertNotIn("PRIVATE REVIEW", self.cp.read_text(encoding="utf-8"))
        self.assertNotIn("ACCOUNT SECRET", self.out.read_text(encoding="utf-8"))
        before = main["eligibility"]["observedAt"]
        result = self.run_collection(entries)
        self.assertEqual((result["resumed"], result["attempted"]), (2, 1))
        self.assertEqual(json.loads(self.out.read_text(encoding="utf-8"))["stores"][0]["eligibility"]["observedAt"], before)
        self.browser.assert_not_called()

    def test_failed_refresh_retains_success_and_changes_invalidate(self):
        self.fixture("a", html())
        self.run_collection([entry("a")])
        previous = self.out.read_bytes()
        self.fixture("a", "<h1>missing</h1>")
        result = self.run_collection([entry("a")])
        self.assertEqual(result["retainedPriorSuccess"], ["a"])
        self.assertEqual(self.out.read_bytes(), previous)
        self.fixture("a", html("냉면"))
        result = self.run_collection([entry("a")])
        self.assertEqual(result["succeeded"], 1)
        changed = dict(entry("a"), name="Known corrected identity")
        result = self.run_collection([changed])
        self.assertEqual(result["attempted"], 1)
        self.assertEqual(json.loads(self.out.read_text(encoding="utf-8"))["stores"][0]["name"], changed["name"])
        result = self.run_collection([changed], gap=3)
        self.assertEqual(result["attempted"], 1)

    def test_three_errors_break_and_retry_once_next_run(self):
        entries = [entry(str(i)) for i in range(5)]
        result = self.run_collection(entries)
        self.assertEqual((result["attempted"], result["errors"], result["unattempted"]), (3, 3, 2))
        self.assertEqual(result["stopped"], "circuit_breaker")
        self.assertEqual(self.run_collection(entries)["attempted"], 3)
        self.assertEqual(len(json.loads(self.cp.read_text())["records"]), 3)

    def test_unavailable_source_retains_success_without_body_logs(self):
        self.fixture("a", html())
        self.run_collection([entry("a")])
        previous = self.out.read_bytes()
        message = "요청하신 페이지는 없는 페이지이거나 삭제되어 찾을 수 없습니다."
        self.fixture("a", f"<p>{message}</p><div class='menu-info-wrapper'></div>")
        result = self.run_collection([entry("a")])
        self.assertEqual((result["errors"], result["reviewRequired"]), (1, 1))
        self.assertIsNone(result["stopped"])
        self.assertEqual(result["retainedPriorSuccess"], ["a"])
        self.assertEqual(self.out.read_bytes(), previous)
        record = result["records"][0]
        self.assertEqual(record["status"], "source_unavailable")
        self.assertTrue(record["reviewRequired"])
        self.assertEqual(record["evidenceCode"], "explicit_source_unavailable_message")
        saved = json.loads(self.cp.read_text(encoding="utf-8"))["records"]["a"]
        self.assertEqual(saved["evidenceCode"], record["evidenceCode"])
        for path in (self.cp, self.out, self.report):
            self.assertNotIn(message, path.read_text(encoding="utf-8"))
        self.browser.assert_not_called()

    def test_unavailable_message_in_script_is_not_source_evidence(self):
        self.fixture("a", "<script>요청하신 페이지는 없는 페이지이거나 삭제되어 찾을 수 없습니다.</script>" + html())
        result = self.run_collection([entry("a")])
        self.assertEqual((result["succeeded"], result["reviewRequired"]), (1, 0))

    def test_twenty_records_with_review_outcomes_complete(self):
        for i in range(20):
            content = html()
            if i in (6, 7, 8):
                content = "<p>요청하신 페이지는 없는 페이지이거나 삭제되어 찾을 수 없습니다.</p>"
            elif i in (10, 11, 12):
                content = "<h1>No menu</h1>"
            self.fixture(str(i), content)
        result = self.run_collection([entry(str(i)) for i in range(20)], limit=20)
        self.assertEqual((result["attempted"], result["succeeded"], result["errors"]), (20, 14, 6))
        self.assertEqual((result["reviewRequired"], result["exported"], result["unattempted"]), (6, 14, 0))
        self.assertIsNone(result["stopped"])
        self.assertEqual(len(json.loads(self.cp.read_text(encoding="utf-8"))["records"]), 20)
        self.assertEqual(result["records"][10]["evidenceCode"], "no_supported_menu_rows")
        self.browser.assert_not_called()

    def test_success_and_review_outcomes_reset_failure_streak(self):
        for separator in (html(), "<h1>No menu</h1>",
                          "<p>요청하신 페이지는 없는 페이지이거나 삭제되어 찾을 수 없습니다.</p>"):
            with self.subTest(separator=separator):
                # Missing fixtures are genuine parse failures in offline mode.
                self.fixture("separator", separator)
                identities = ("fail1", "fail2", "separator", "fail3", "fail4")
                result = self.run_collection([entry(i) for i in identities])
                self.assertEqual(result["attempted"], 5)
                self.assertIsNone(result["stopped"])
                self.assertGreaterEqual(result["errors"], 4)

    def test_mixed_timeout_parse_failures_stop_after_three_consecutive(self):
        for i in range(5):
            self.fixture(str(i), html())
        with patch("src.core.collection.parse_listing",
                   side_effect=[CollectionError("timeout"), CollectionError("parse_failure"),
                                CollectionError("timeout")]) as parser:
            result = self.run_collection([entry(str(i)) for i in range(5)])
        self.assertEqual(parser.call_count, 3)
        self.assertEqual((result["attempted"], result["errors"], result["reviewRequired"]), (3, 3, 0))
        self.assertEqual(result["stopped"], "circuit_breaker")

    def test_blocked_stops_immediately(self):
        self.fixture("a", "<title>Access Denied</title>")
        self.fixture("b", html())
        result = self.run_collection([entry("a"), entry("b")])
        self.assertEqual((result["stopped"], result["attempted"]), ("blocked", 1))

    def test_limit_gap_and_checkpoint_each_record(self):
        for i in ("a", "b", "c"):
            self.fixture(i, html())
        result = self.run_collection([entry(i) for i in ("a", "b", "c")], limit=2)
        self.assertEqual((result["attempted"], result["unattempted"]), (2, 1))
        self.assertEqual(len(json.loads(self.cp.read_text(encoding="utf-8"))["records"]), 2)
        self.sleep.assert_called_once()
        self.assertGreater(self.sleep.call_args.args[0], 1)

    def test_missing_identity_and_malformed_menu_fail(self):
        self.fixture("a", html())
        self.fixture("b", '<div class="menu-info-wrapper"></div>')
        no_name = entry("a")
        del no_name["name"]
        result = self.run_collection([no_name, entry("b")])
        self.assertEqual([r["status"] for r in result["records"]], ["parse_failure", "parse_failure"])
        self.assertEqual(result["exported"], 0)

    def test_source_policy_and_dry_run(self):
        with self.assertRaises(ValueError):
            collect([entry("a")], self.cp, self.out, self.report)
        with self.assertRaises(ValueError):
            self.run_collection([], confirm_source_permission=True)
        for kwargs in ({"limit": 0}, {"limit": 31}, {"gap": 1}, {"gap": float("nan")}):
            with self.assertRaises(ValueError):
                self.run_collection([], **kwargs)
        result = collect([entry("a")], self.cp, self.out, self.report, dry_run=True)
        self.assertTrue(result["dryRun"])
        self.assertFalse(self.cp.exists())
        self.browser.assert_not_called()

    def test_invalid_sources_rejected(self):
        for url in ("http://www.diningcode.com/profile.php?rid=a", "https://evil.example/profile.php?rid=a",
                    "https://www.diningcode.com/profile.php?rid=b", "https://www.diningcode.com/profile.php?rid=a&extra=1",
                    "https://user@www.diningcode.com/profile.php?rid=a"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_manifest([dict(entry("a"), sourceUrl=url)])
        with self.assertRaises(ValueError):
            validate_manifest([entry("a"), entry("a")])

    def test_interrupted_export_recovers_from_checkpoint(self):
        self.fixture("a", html())
        with patch("src.core.collection.atomic_json") as write:
            def interrupt(path, value):
                if path == self.out:
                    raise OSError("Synthetic interruption")
                atomic_json(path, value)

            write.side_effect = interrupt
            with self.assertRaises(OSError):
                self.run_collection([entry("a")])
        self.assertTrue(self.cp.exists())
        self.assertFalse(self.out.exists())
        result = self.run_collection([entry("a")])
        self.assertEqual((result["resumed"], result["exported"]), (1, 1))

    def test_timeout_refresh_retains_previous_success(self):
        self.fixture("a", html())
        self.run_collection([entry("a")])
        previous = self.out.read_bytes()
        self.fixture("a", html("냉면"))
        with patch("src.core.collection.parse_listing", side_effect=CollectionError("timeout")):
            result = self.run_collection([entry("a")])
        self.assertEqual(result["records"][0]["status"], "timeout")
        self.assertEqual(self.out.read_bytes(), previous)

    def test_existing_output_without_checkpoint_is_protected(self):
        self.out.write_text("existing business output", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.run_collection([entry("a")])
        self.assertEqual(self.out.read_text(), "existing business output")

    def test_cli_offline_and_dry_run(self):
        self.fixture("a", html())
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps([entry("a")]), encoding="utf-8")
        command = [sys.executable, "scripts/collect_staging.py", "--manifest", str(manifest),
                   "--checkpoint", str(self.cp), "--output", str(self.out), "--report", str(self.report)]
        dry = subprocess.run(command + ["--dry-run"], capture_output=True, text=True)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        result = subprocess.run(command + ["--offline-html-dir", str(self.fixtures)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["succeeded"], 1)


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.sleep = patch("src.core.collection.time.sleep").start()
        self.addCleanup(patch.stopall)

    @patch("src.core.collection.subprocess.run")
    def test_timeout_and_protocol(self, run):
        run.side_effect = subprocess.TimeoutExpired("ego-browser", 120)
        with self.assertRaises(CollectionError) as error:
            fetch_rendered(entry("a"))
        self.assertEqual(error.exception.status, "timeout")
        self.assertEqual(error.exception.reasonCode, "browser_timeout")
        self.assertEqual(run.call_count, 2)
        self.sleep.assert_called_once_with(3)
        run.side_effect = None
        run.return_value = subprocess.CompletedProcess([], 0, 'COLLECTION_RESULT={"status":"ok","html":"safe"}\n', "")
        self.assertEqual(fetch_rendered(entry("a")), "safe")
        self.assertEqual(run.call_args.kwargs["timeout"], 120)
        self.assertEqual(run.call_args.args[0], ["ego-browser", "nodejs"])
        self.assertEqual(run.call_args.kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.STDOUT)
        script = run.call_args.kwargs["input"]
        self.assertEqual(script, browser_script(entry("a")["sourceUrl"]))
        for required in ("createTaskSpace(", 'task.page("p1")', "owned.goto(", "owned.url()", "owned.title()", "owned.snapshot()", "finally", "task.finish({keep: []})"):
            self.assertIn(required, script)
        run.return_value = subprocess.CompletedProcess([], 0, "unrecognized output", "secret")
        with self.assertRaises(CollectionError) as error:
            fetch_rendered(entry("a"))
        self.assertEqual(str(error.exception), "parse_failure")
        self.assertEqual(error.exception.reasonCode, "protocol_missing_result")

    @patch("src.core.collection.subprocess.run")
    def test_transient_startup_failure_retries_once_then_succeeds(self, run):
        for code in (0, 1):
            with self.subTest(code=code):
                run.reset_mock()
                self.sleep.reset_mock()
                run.side_effect = [
                    subprocess.CompletedProcess([], code, "unrecognized output", "unknown private stderr"),
                    subprocess.CompletedProcess([], 0, 'COLLECTION_RESULT={"status":"ok","html":"safe"}', ""),
                ]
                self.assertEqual(fetch_rendered(entry("a")), "safe")
                self.assertEqual(run.call_count, 2)
                self.sleep.assert_called_once_with(3)

    @patch("src.core.collection.subprocess.run")
    def test_timeout_retries_exactly_once(self, run):
        def result(status, code=0, **extra):
            return subprocess.CompletedProcess(
                [], code, "COLLECTION_RESULT=" + json.dumps({"status": status, **extra}), "")

        expired = subprocess.TimeoutExpired("ego-browser", 120)
        for first in (expired, result("timeout"), result("timeout", 1)):
            for second, expected in ((result("ok", html="safe"), None),
                                     (result("timeout"), ("timeout", "browser_timeout")),
                                     (expired, ("timeout", "browser_timeout")),
                                     (result("blocked"), ("blocked", "blocked")),
                                     (subprocess.CompletedProcess([], 0, "", ""),
                                      ("parse_failure", "protocol_missing_result"))):
                with self.subTest(first=first, second=second):
                    run.reset_mock()
                    self.sleep.reset_mock()
                    run.side_effect = [first, second]
                    if expected is None:
                        self.assertEqual(fetch_rendered(entry("a")), "safe")
                    else:
                        with self.assertRaises(CollectionError) as error:
                            fetch_rendered(entry("a"))
                        self.assertEqual((error.exception.status, error.exception.reasonCode), expected)
                    self.assertEqual(run.call_count, 2)
                    self.sleep.assert_called_once_with(3)

    @patch("src.core.collection.subprocess.run")
    def test_repeated_startup_failure_is_bounded_and_sanitized(self, run):
        for code, reason in ((1, "cli_exit_nonzero"), (0, "protocol_missing_result")):
            with self.subTest(code=code):
                run.reset_mock()
                self.sleep.reset_mock()
                run.return_value = subprocess.CompletedProcess([], code, "PRIVATE STDOUT", "UNKNOWN SECRET STDERR")
                with self.assertRaises(CollectionError) as error:
                    fetch_rendered(entry("a"))
                self.assertEqual(error.exception.status, "parse_failure")
                self.assertEqual(error.exception.reasonCode, reason)
                self.assertEqual(str(error.exception), "parse_failure")
                self.assertNotIn("PRIVATE", repr(vars(error.exception)))
                self.assertNotIn("SECRET", repr(vars(error.exception)))
                self.assertEqual(run.call_count, 2)
                self.sleep.assert_called_once_with(3)

    @patch("src.core.collection.subprocess.run")
    def test_other_rendered_results_never_retry_even_with_nonzero_exit(self, run):
        for code in (0, 1):
            for status, reason in (("blocked", "blocked"),
                                   ("parse_failure", "rendered_parse_failure")):
                with self.subTest(code=code, status=status):
                    run.reset_mock()
                    self.sleep.reset_mock()
                    run.return_value = subprocess.CompletedProcess(
                        [], code, "COLLECTION_RESULT=" + json.dumps({"status": status}), "secret")
                    with self.assertRaises(CollectionError) as error:
                        fetch_rendered(entry("a"))
                    self.assertEqual((error.exception.status, error.exception.reasonCode), (status, reason))
                    run.assert_called_once()
                    self.sleep.assert_not_called()
        run.reset_mock()
        run.return_value = subprocess.CompletedProcess(
            [], 1, 'COLLECTION_RESULT={"status":"ok","html":"already obtained"}', "secret")
        with self.assertRaises(CollectionError) as error:
            fetch_rendered(entry("a"))
        self.assertEqual(error.exception.reasonCode, "cli_exit_nonzero")
        run.assert_called_once()
        self.sleep.assert_not_called()

    @patch("src.core.collection.subprocess.run")
    def test_malformed_protocol_never_retries(self, run):
        for code in (0, 1):
            for payload in ("{", "[]", "null", "{}", '{"status":"PRIVATE"}',
                            '{"status":"ok"}', '{"status":"ok","html":null}'):
                with self.subTest(code=code, payload=payload):
                    run.reset_mock()
                    run.return_value = subprocess.CompletedProcess([], code, "COLLECTION_RESULT=" + payload, "secret")
                    with self.assertRaises(CollectionError) as error:
                        fetch_rendered(entry("a"))
                    self.assertEqual(error.exception.status, "parse_failure")
                    self.assertEqual(error.exception.reasonCode, "protocol_invalid_result")
                    run.assert_called_once()
                    self.sleep.assert_not_called()

    @patch("src.core.collection.subprocess.run", side_effect=OSError("private executable path"))
    def test_unavailable_cli_is_sanitized_without_retry(self, run):
        with self.assertRaises(CollectionError) as error:
            fetch_rendered(entry("a"))
        self.assertEqual(error.exception.reasonCode, "cli_unavailable")
        self.assertEqual(str(error.exception), "parse_failure")
        run.assert_called_once()
        self.sleep.assert_not_called()

    def test_reason_code_rejects_arbitrary_diagnostics(self):
        error = CollectionError("parse_failure", "UNKNOWN SECRET STDERR")
        self.assertEqual(error.reasonCode, "rendered_parse_failure")
        self.assertNotIn("SECRET", repr(vars(error)))

    def test_generated_script_execution(self):
        harness = r'''
const assert = require("node:assert/strict");
const {script, source, scenario} = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const events = [];
const output = [];
async function step(name) {
  await new Promise(resolve => setImmediate(resolve));
  events.push(name);
  if (scenario.fail === name) throw new Error(scenario.error || "Synthetic error");
}
const owned = {
  async goto(url) { assert.equal(this, owned); assert.equal(url, source); await step("goto"); },
  async url() { assert.equal(this, owned); await step("url"); return scenario.url || source; },
  async title() { assert.equal(this, owned); await step("title"); return scenario.title || "Listing"; },
  async snapshot() { assert.equal(this, owned); await step("snapshot"); return scenario.view || "Listing text"; },
  async evaluate(callback) {
    assert.equal(this, owned);
    await step("evaluate");
    return new Function("document", "return (" + callback.toString() + ")()")({
      documentElement: {outerHTML: "<html>synthetic</html>"}
    });
  },
};
const task = {
  page(label) { assert.equal(this, task); assert.equal(label, "p1"); events.push("page"); return owned; },
  async finish(options) { assert.equal(this, task); assert.deepEqual(options, {keep: []}); await step("finish"); }
};
const forbidden = new Proxy({}, {get() { throw new Error("Global page accessed"); }});
async function main() {
  // ego-browser runs parseable input as a plain script, where a leading
  // "await (...)" is a call to an undefined function. Keep this wrapper non-async.
  await new Function("createTaskSpace", "console", "page", "closeTab", "return " + script)(
    async name => { assert.match(String(name), /^refill-spot-collect-/); await step("createTaskSpace"); return task; },
    {log(line) { events.push("print"); output.push(line); }},
    forbidden,
    () => { throw new Error("Global closeTab called"); }
  );
  // Check immediately upon script completion, before delayed work can finish.
  assert.equal(output.length, 1, "Invocation must await task completion and print its result");
  assert.equal(events[0], "createTaskSpace");
  assert.equal(events.at(-1), "print");
  const result = JSON.parse(output[0].replace(/^COLLECTION_RESULT=/, ""));
  assert.equal(result.status, scenario.status);
  const acquired = events.includes("createTaskSpace") && scenario.fail !== "createTaskSpace";
  assert.equal(events.includes("finish"), acquired);
  if (acquired) assert.equal(events.at(-2), "finish");
  if (scenario.status === "ok") {
    assert.equal(result.html, "<html>synthetic</html>");
    assert.deepEqual(events, ["createTaskSpace", "page", "goto", "url", "title", "snapshot", "evaluate", "finish", "print"]);
  } else {
    assert.equal(result.html, undefined);
    if (!scenario.fail) assert.equal(events.includes("evaluate"), false);
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
'''
        scenarios = [
            {"status": "ok"},
            {"status": "ok", "fail": "finish"},
            {"status": "blocked", "view": "Verify you are human"},
            {"status": "blocked", "title": "Access Denied"},
            {"status": "blocked", "url": "https://example.invalid/"},
        ]
        for stage in ("createTaskSpace", "goto", "url", "title", "snapshot", "evaluate"):
            for message, status in (("Synthetic error", "parse_failure"), ("Timeout expired", "timeout")):
                scenarios.append({"fail": stage, "error": message, "status": status})
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                source = entry("a")["sourceUrl"]
                completed = subprocess.run(
                    ["node", "-e", harness],
                    input=json.dumps({"script": browser_script(source), "source": source, "scenario": scenario}),
                    capture_output=True, text=True, encoding="utf-8", timeout=15,
                )
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


if __name__ == "__main__":
    unittest.main()
