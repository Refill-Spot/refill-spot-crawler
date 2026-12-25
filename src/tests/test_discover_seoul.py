"""Offline only: mocked ego-browser subprocess and a local JS DOM-contract harness."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from scripts import discover_seoul as discovery


def entry(identity, name="Displayed business", address=None):
    return {"sourceId": identity, "sourceUrl": f"{discovery.ORIGIN}/profile.php?rid={identity}",
            "name": name, "address": address}


def completed(rows=None, status="ok"):
    result = {"status": status, "rows": rows or []}
    return subprocess.CompletedProcess([], 0, "noise\n" + discovery.MARKER + json.dumps(result) + "\n", "")


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manifest = self.root / "existing.json"
        self.checkpoint = self.root / "checkpoint.json"
        self.output = self.root / "pending.json"
        self.entries = [{"sourceId": f"known{i}", "sourceUrl": entry(f"known{i}")["sourceUrl"]}
                        for i in range(436)]
        self.manifest.write_text(json.dumps(self.entries), encoding="utf-8")

    def discover(self, **kwargs):
        return discovery.discover(self.manifest, self.checkpoint, self.output,
                                  confirm_source_permission=True, **kwargs)

    def test_exact_official_district_queries(self):
        expected = {"종로구", "중구", "용산구", "성동구", "광진구", "동대문구", "중랑구", "성북구",
                    "강북구", "도봉구", "노원구", "은평구", "서대문구", "마포구", "양천구", "강서구",
                    "구로구", "금천구", "영등포구", "동작구", "관악구", "서초구", "강남구", "송파구", "강동구"}
        self.assertEqual(set(discovery.DISTRICTS), expected)
        self.assertEqual(len(discovery.DISTRICTS), 25)
        for district in discovery.DISTRICTS:
            url = urlsplit(discovery.search_url(district))
            self.assertEqual(url.netloc, "www.diningcode.com")
            self.assertEqual(url.path, "/list.dc")
            self.assertEqual(parse_qs(url.query), {"query": [f"서울 {district} 무한리필"]})
        with self.assertRaises(ValueError):
            discovery.search_url("부산 중구")

    def test_url_restrictions(self):
        for url in ["http://www.diningcode.com/profile.php?rid=A", "https://evil.com/profile.php?rid=A",
                    "https://user@www.diningcode.com/profile.php?rid=A",
                    "https://www.diningcode.com:443/profile.php?rid=A",
                    "https://www.diningcode.com/profile.php?rid=A#x",
                    "https://www.diningcode.com/profile.php?rid=A&rid=B",
                    "https://www.diningcode.com/profile.php?rid=A&query=x",
                    "https://www.diningcode.com/profile.php?rid=bad_id",
                    "https://www.diningcode.com/list.dc?rid=A", None]:
            with self.subTest(url=url):
                self.assertIsNone(discovery.profile_id(url))
        self.assertEqual(discovery.profile_id(entry("Ab12")["sourceUrl"]), "Ab12")

    @patch.object(discovery.subprocess, "run")
    def test_permission_manifest_and_bounds_before_network(self, run):
        with self.assertRaises(ValueError):
            discovery.discover(self.manifest, self.checkpoint, self.output)
        for limit in [0, 26]:
            with self.assertRaises(ValueError):
                self.discover(limit=limit)
        with self.assertRaises(ValueError):
            discovery.discover(self.manifest, self.manifest, self.output, confirm_source_permission=True)
        for entries in [self.entries[:435], self.entries + [self.entries[0]]]:
            self.manifest.write_text(json.dumps(entries), encoding="utf-8")
            with self.assertRaises(ValueError):
                self.discover()
        run.assert_not_called()

    @patch.object(discovery.time, "sleep")
    @patch.object(discovery.subprocess, "run")
    def test_known_and_cross_district_dedup_checkpoint_resume(self, run, sleep):
        run.side_effect = [completed([entry("known1"), entry("new1"), entry("new1")]),
                           completed([entry("new1"), entry("new2", address="서울특별시 중구 실제주소")]),
                           completed([])]
        state = self.discover()
        self.assertEqual(run.call_count, 3)
        self.assertEqual(sleep.call_args_list, [unittest.mock.call(3), unittest.mock.call(3)])
        self.assertEqual([row["sourceId"] for row in state["candidates"]], ["new1", "new2"])
        self.assertIsNone(state["candidates"][0]["address"])
        self.assertEqual(state["candidates"][1]["address"], "서울특별시 중구 실제주소")
        for candidate in state["candidates"]:
            self.assertEqual(candidate["source"], "diningcode_search")
            self.assertEqual(candidate["regionStatus"], "needs_address_verification")
        self.assertFalse(state["publicationReady"])
        self.assertEqual(state["districts"]["종로구"]["knownIdsFiltered"], 1)
        self.assertEqual(state["districts"]["중구"]["duplicateIdsFiltered"], 1)
        self.assertEqual(json.loads(self.checkpoint.read_text(encoding="utf-8")), state)
        self.assertEqual(json.loads(self.output.read_text(encoding="utf-8")), state)
        self.discover()
        self.assertEqual(run.call_count, 3)
        run.side_effect = [completed([entry("new2"), entry("new3")])]
        extended = self.discover(limit=4)
        self.assertEqual(len(extended["candidates"]), 3)

    def test_separate_missing_invalid_fields(self):
        rows = [entry("new1"), entry("new2", name=""), entry("new3", name=9),
                dict(entry("new4"), sourceUrl=entry("different")["sourceUrl"]),
                entry("new5", address=42), "not a row"]
        result = discovery.classify(rows, "종로구", set(), set())
        self.assertEqual([r["sourceId"] for r in result["candidates"]], ["new1"])
        self.assertEqual(result["missingFields"], [{"row": 0, "fields": ["address"]}, {"row": 1, "fields": ["name"]}])
        self.assertEqual([r["row"] for r in result["invalidFields"]], [2, 3, 4, 5])

    @patch.object(discovery.subprocess, "run")
    def test_subprocess_protocol_timeout_and_no_retry(self, run):
        run.return_value = completed([])
        self.assertEqual(discovery.fetch_district("종로구"), {"status": "ok", "rows": []})
        self.assertEqual(run.call_args.args[0], ["ego-browser", "nodejs"])
        self.assertEqual(run.call_args.kwargs["input"], discovery.browser_script("종로구"))
        self.assertEqual(run.call_args.kwargs["timeout"], 120)
        self.assertEqual(run.call_args.kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.STDOUT)
        self.assertNotIn("shell", run.call_args.kwargs)
        for stdout in ["", discovery.MARKER + "[]", discovery.MARKER + "{", discovery.MARKER + '{"status":"ok","rows":null}',
                       completed().stdout * 2]:
            run.return_value = subprocess.CompletedProcess([], 0, stdout, "private diagnostic")
            self.assertEqual(discovery.fetch_district("종로구")["status"], "protocol_error")
        run.side_effect = subprocess.TimeoutExpired("ego-browser", 120)
        self.assertEqual(discovery.fetch_district("종로구")["status"], "timeout")
        run.side_effect = OSError("private diagnostic")
        self.assertEqual(discovery.fetch_district("종로구")["status"], "browser_error")

    @patch.object(discovery.subprocess, "run")
    def test_block_stops_and_resume_does_not_retry(self, run):
        run.return_value = completed(status="blocked")
        state = self.discover(limit=25)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(state["stopped"], "blocked")
        self.assertEqual(state["districts"]["종로구"]["status"], "blocked")
        self.discover(limit=25)
        self.assertEqual(run.call_count, 1)

    @patch.object(discovery.time, "sleep")
    @patch.object(discovery.subprocess, "run")
    def test_maximum_bound_and_output_recovery(self, run, sleep):
        run.return_value = completed([])
        state = self.discover(limit=25)
        self.assertEqual(run.call_count, 25)
        self.assertEqual(sleep.call_count, 24)
        self.assertEqual(len(state["districts"]), 25)
        self.output.unlink()
        self.discover(limit=25)
        self.assertEqual(run.call_count, 25)
        self.assertEqual(json.loads(self.output.read_text(encoding="utf-8")), state)

    @patch.object(discovery.subprocess, "run")
    def test_timeout_checkpoint_and_resume_stop(self, run):
        run.side_effect = subprocess.TimeoutExpired("ego-browser", 120)
        state = self.discover()
        self.assertEqual(state["stopped"], "timeout")
        self.assertEqual(state["districts"]["종로구"]["status"], "timeout")
        self.discover()
        self.assertEqual(run.call_count, 1)

    @patch.object(discovery.subprocess, "run")
    def test_checkpoint_exists_during_call_and_manifest_change_refused(self, run):
        def during_call(*args, **kwargs):
            state = json.loads(self.checkpoint.read_text(encoding="utf-8"))
            self.assertEqual(state["districts"]["종로구"]["status"], "interrupted")
            return completed([])
        run.side_effect = during_call
        self.discover(limit=1)
        self.entries[0] = {"sourceId": "changed", "sourceUrl": entry("changed")["sourceUrl"]}
        self.manifest.write_text(json.dumps(self.entries), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.discover()
        self.assertEqual(run.call_count, 1)

    @patch.object(discovery.subprocess, "run")
    def test_interrupted_district_is_not_retried(self, run):
        run.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.discover(limit=1)
        run.reset_mock()
        state = self.discover(limit=1)
        self.assertEqual(state["districts"]["종로구"]["status"], "interrupted")
        run.assert_not_called()

    def test_cli_requires_permission_without_launching_browser(self):
        result = subprocess.run([__import__("sys").executable, "scripts/discover_seoul.py",
                                 "--existing-manifest", str(self.manifest), "--checkpoint", str(self.checkpoint),
                                 "--output", str(self.output)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--confirm-source-permission", result.stderr)
        self.assertFalse(self.checkpoint.exists())


@unittest.skipUnless(shutil.which("node"), "Node required for offline JavaScript DOM contract")
class BrowserDOMContractTests(unittest.TestCase):
    def execute_script(self, html, *, title="Search", actual_url=None, fail_evaluate=False):
        # Parse HTML offline and expose only the DOM methods the extractor is allowed to use.
        soup = BeautifulSoup(html, "html.parser")
        anchors = []
        for anchor in soup.select("a[href]"):
            heading = anchor.select_one("h2")
            address = anchor.select_one('address, [itemprop="address"]')
            anchors.append({"href": anchor["href"], "heading": heading.get_text() if heading else None,
                            "address": address.get_text() if address else None,
                            "review": any("review" in parent.get("class", []) for parent in [anchor, *anchor.parents])})
        source = discovery.search_url("종로구")
        harness = r'''
const input = JSON.parse(process.argv[1]);
let closed = 0, evaluated = 0;
const calls = [];
const document = {
  baseURI: input.source, body: {innerText: input.body},
  querySelector: selector => { if (!selector.includes('captcha')) throw Error('bad selector'); return null; },
  querySelectorAll: selector => {
    if (selector !== 'a[href]') throw Error('bad anchors');
    return input.anchors.map(row => ({
      getAttribute: key => { if (key !== 'href') throw Error('bad attribute'); return row.href; },
      closest: selector => { if (!selector.includes('review')) throw Error('bad exclusion'); return row.review; },
      querySelector: selector => {
        const value = selector === 'h2' ? row.heading : selector === 'address, [itemprop="address"]' ? row.address : undefined;
        if (value === undefined) throw Error('unsupported selector');
        return value === null ? null : {innerText: value};
      }
    }));
  }
};
globalThis.document = document;
const owned = {
  goto: async url => { if (url !== input.source) throw Error('bad target'); calls.push('goto'); },
  url: async () => { calls.push('url'); return input.actualUrl; },
  title: async () => { calls.push('title'); return input.title; },
  snapshot: async () => { calls.push('snapshot'); return 'public search'; },
  evaluate: async fn => { evaluated++; if (input.failEvaluate) throw Error('failure'); return fn(); }
};
const task = {
  page: label => { if (label !== 'p1') throw Error('bad page label'); calls.push('page'); return owned; },
  finish: async options => { if (!options || !Array.isArray(options.keep) || options.keep.length !== 0) throw Error('bad finish'); closed++; }
};
const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
await new AsyncFunction('createTaskSpace', input.script)(
  async name => { if (!String(name).startsWith('refill-spot-discover-')) throw Error('bad space'); calls.push('createTaskSpace'); return task; }
);
console.log('HARNESS=' + JSON.stringify({closed, evaluated, calls}));
'''
        payload = {"script": discovery.browser_script("종로구"), "source": source,
                   "actualUrl": actual_url or source, "title": title,
                   "body": soup.get_text(" "), "anchors": anchors, "failEvaluate": fail_evaluate}
        result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", harness,
                                 json.dumps(payload, ensure_ascii=False)], capture_output=True, text=True,
                                encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        return (json.loads(next(line[len(discovery.MARKER):] for line in lines if line.startswith(discovery.MARKER))),
                json.loads(next(line[len("HARNESS="):] for line in lines if line.startswith("HARNESS="))))

    def test_public_heading_link_and_semantic_address_only(self):
        html = '''<a href="/profile.php?rid=A12"><h2>Displayed heading</h2><p>종로구 추측주소</p><img src="private"></a>
<a href="/profile.php?rid=B34"><h2>Second</h2><address>서울특별시 중구 실제주소</address></a>
<a href="/profile.php?rid=C56"><h2>Third</h2><span itemprop="address">경기도 실제주소</span></a>
<div class="review"><a href="/profile.php?rid=Review"><h2>Review secret</h2></a></div>
<a href="https://evil.com/profile.php?rid=E"><h2>External</h2></a>
<a href="https://user@www.diningcode.com/profile.php?rid=E"><h2>Credentials</h2></a>
<a href="/profile.php?rid=D&rid=E"><h2>Duplicate query</h2></a>
<a href="/profile.php?rid=bad_id"><h2>Invalid</h2></a>
<a href="/profile.php?rid=D#fragment"><h2>Fragment</h2></a>
<a href="/profile.php?rid=NoHeading">Other content</a>'''
        result, harness = self.execute_script(html)
        self.assertEqual(result["status"], "ok")
        self.assertEqual([r["sourceId"] for r in result["rows"]], ["A12", "B34", "C56"])
        self.assertEqual(result["rows"][0]["name"], "Displayed heading")
        self.assertIsNone(result["rows"][0]["address"])
        self.assertEqual(result["rows"][1]["address"], "서울특별시 중구 실제주소")
        self.assertEqual(result["rows"][2]["address"], "경기도 실제주소")
        self.assertNotIn("secret", json.dumps(result))
        self.assertEqual(harness, {"closed": 1, "evaluated": 1, "calls": ["createTaskSpace", "page", "goto", "url", "title", "snapshot"]})

    def test_block_redirect_exception_and_cleanup(self):
        for kwargs, status, evaluated in [({"title": "CAPTCHA"}, "blocked", 0),
                                          ({"actual_url": "https://evil.com/"}, "unexpected_url", 0),
                                          ({"fail_evaluate": True}, "browser_error", 1)]:
            with self.subTest(kwargs=kwargs):
                result, harness = self.execute_script("<body>public</body>", **kwargs)
                self.assertEqual(result["status"], status)
                self.assertEqual(harness["closed"], 1)
                self.assertEqual(harness["evaluated"], evaluated)
        result, harness = self.execute_script("<body>접근 차단</body>")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(harness["closed"], 1)


if __name__ == "__main__":
    unittest.main()
