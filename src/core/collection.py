"""Bounded, local-only rendered-listing staging. No database imports or writes."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from src.core.refill import extract_evidence, extract_menu_items, in_review, parse_menu_rows
from src.core.rendered import extract_hours_info
from src.utils.data_migration import build_export

VERSION = 1
BLOCKED = re.compile(r"captcha|access\s*denied|verify you are human|접근\s*(?:차단|제한)|자동\s*입력\s*방지", re.I)
SOURCE_UNAVAILABLE = "요청하신 페이지는 없는 페이지이거나 삭제되어 찾을 수 없습니다."
REVIEW_EVIDENCE = {
    "source_unavailable": "explicit_source_unavailable_message",
    "missing_menu": "no_supported_menu_rows",
}


class CollectionError(Exception):
    def __init__(self, status, reasonCode=None):
        self.status = status
        default_reason = {
            "timeout": "browser_timeout",
            "blocked": "blocked",
            "source_unavailable": "source_unavailable",
            "missing_menu": "missing_menu",
        }.get(status, "rendered_parse_failure")
        self.reasonCode = reasonCode if reasonCode in (
            "cli_exit_nonzero", "protocol_missing_result", "protocol_invalid_result",
            "cli_unavailable", "browser_timeout", "rendered_parse_failure",
            "blocked", "source_unavailable", "missing_menu", "browser_failure",
        ) else default_reason
        super().__init__(status)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def validate_manifest(entries):
    if not isinstance(entries, list):
        raise ValueError("Manifest must be an array")
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - {"sourceId", "sourceUrl", "name", "address"}:
            raise ValueError("Unsupported manifest fields")
        identity, source = entry.get("sourceId"), entry.get("sourceUrl")
        if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", identity):
            raise ValueError("Invalid sourceId")
        if not isinstance(source, str):
            raise ValueError("Missing sourceUrl")
        url = urlsplit(source)
        if (url.scheme != "https" or url.netloc != "www.diningcode.com"
                or url.path != "/profile.php" or url.fragment
                or parse_qs(url.query, keep_blank_values=True) != {"rid": [identity]}):
            raise ValueError("Only matching DiningCode HTTPS profile URLs are permitted")
        if identity in seen:
            raise ValueError("Duplicate sourceId")
        seen.add(identity)
        for key in ("name", "address"):
            if key in entry and (not isinstance(entry[key], str) or not entry[key].strip()):
                raise ValueError("Known identity fields must be nonempty strings")
    return entries


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def parse_listing(html, entry, observed_at):
    soup = BeautifulSoup(html, "html.parser")
    # Check visible text and challenge elements, not arbitrary script contents.
    for node in soup.select("script, style"):
        node.decompose()
    visible_text = " ".join(soup.get_text(" ", strip=True).split())
    if BLOCKED.search(visible_text) or soup.select('[id*="captcha"], iframe[src*="captcha"]'):
        raise CollectionError("blocked")
    if SOURCE_UNAVAILABLE in visible_text:
        raise CollectionError("source_unavailable")
    # Keep only explicitly supported business sections. Never export reviews,
    # page-wide mentions, account information, images, or arbitrary page text.
    business = BeautifulSoup("", "html.parser")
    rows, status = parse_menu_rows(soup)
    if status == "parse_error":
        raise CollectionError("parse_failure")
    if not rows:
        raise CollectionError("missing_menu")
    for node in soup.select('div.menu-info-wrapper, li.hour, .hour-info, a.btxt[class*="category-"]'):
        if not in_review(node):
            business.append(BeautifulSoup(str(node), "html.parser"))
    for heading in soup.find_all("p"):
        if heading.get_text(strip=True) == "메뉴정보" and not in_review(heading):
            listing = heading.find_next_sibling("ul")
            if listing is not None:
                business.append(BeautifulSoup(str(heading) + str(listing), "html.parser"))
    for node in list(business.find_all(True)):
        if node.parent is not None and (in_review(node) or node.name in ("img", "iframe", "input")):
            node.decompose()
    # The export contract requires a name. No inferred title/address fallback.
    if not entry.get("name"):
        raise CollectionError("parse_failure")
    evidence = extract_evidence(business, entry["sourceId"], entry["sourceUrl"], observed_at)
    if evidence["parseStatus"] != "parsed":
        raise CollectionError("parse_failure")
    row = {"name": entry["name"], "address": entry.get("address"),
           "diningcode_place_id": entry["sourceId"], "source_url": entry["sourceUrl"],
           "observed_at": observed_at, "menu_items": extract_menu_items(business),
           "refill_evidence": evidence, **extract_hours_info(business)}
    build_export([row])
    return row


def browser_script(source_url):
    # All scope is local to this invocation. Never attach to or close user tabs.
    # No leading await: "await (...)" also parses as a plain call, so ego-browser
    # would run it as a sync script and fail. The CLI waits for the pending promise.
    return r'''(async () => {
      let task;
      let owned;
      let result = {status: "parse_failure"};
      try {
        task = await createTaskSpace("refill-spot-collect-" + Date.now() + "-" + Math.random().toString(36).slice(2, 8));
        owned = task.page("p1");
        await owned.goto(SOURCE);
        const url = await owned.url();
        const title = await owned.title();
        const view = await owned.snapshot();
        const blocked = /captcha|access\s*denied|verify you are human|접근\s*(차단|제한)/i;
        if (blocked.test(title + " " + String(view))) result = {status: "blocked"};
        else if (url !== SOURCE) result = {status: "blocked"};
        else result = {status: "ok", html: await owned.evaluate(() => document.documentElement.outerHTML)};
      } catch (error) {
        result = {status: /timeout/i.test(String(error)) ? "timeout" : "parse_failure"};
      } finally {
        if (task) {
          try { await task.finish({keep: []}); } catch (error) {}
        }
      }
      console.log("COLLECTION_RESULT=" + JSON.stringify(result));
    })()'''.replace("SOURCE", json.dumps(source_url))


def protocol_html(completed):
    """Return the rendered HTML, or None when the CLI printed no protocol line."""
    # Inspect the protocol before the exit code: a rendered failure keeps its own
    # status even if the CLI also exits nonzero. Never log CLI diagnostics.
    for line in completed.stdout.splitlines():
        if not line.startswith("COLLECTION_RESULT="):
            continue
        try:
            result = json.loads(line.partition("=")[2])
        except ValueError:
            raise CollectionError("parse_failure", "protocol_invalid_result") from None
        if not isinstance(result, dict) or result.get("status") not in (
                "ok", "blocked", "timeout", "parse_failure"):
            raise CollectionError("parse_failure", "protocol_invalid_result")
        if result["status"] != "ok":
            raise CollectionError(result["status"])
        if not isinstance(result.get("html"), str):
            raise CollectionError("parse_failure", "protocol_invalid_result")
        if completed.returncode:
            raise CollectionError("parse_failure", "cli_exit_nonzero")
        return result["html"]
    return None


def fetch_rendered(entry):
    # At most two attempts in total. Only a timeout or missing protocol output is
    # retried; blocked, malformed and other rendered failures are final.
    for attempt in range(2):
        try:
            # ego-browser prints console.log to stderr, so read both streams as one.
            completed = subprocess.run(["ego-browser", "nodejs"],
                                       input=browser_script(entry["sourceUrl"]),
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, encoding="utf-8", timeout=120)
            html = protocol_html(completed)
        except subprocess.TimeoutExpired:
            failure = CollectionError("timeout", "browser_timeout")
        except OSError:
            raise CollectionError("parse_failure", "cli_unavailable") from None
        except CollectionError as error:
            if error.status != "timeout":
                raise
            failure = error
        else:
            if html is not None:
                return html
            failure = CollectionError(
                "parse_failure",
                "cli_exit_nonzero" if completed.returncode else "protocol_missing_result")
        if attempt == 0:
            # Matches the minimum gap between source requests.
            time.sleep(3)
    raise failure


def collect(entries, checkpoint, output, report, *, limit=5, gap=2.0,
            offline_html_dir=None, confirm_source_permission=False, dry_run=False):
    validate_manifest(entries)
    if not 1 <= limit <= 30 or not 2 <= gap < float("inf"):
        raise ValueError("limit must be 1..30 and gap at least 2 seconds")
    if offline_html_dir is not None and confirm_source_permission:
        raise ValueError("Offline mode cannot assert source permission")
    if not dry_run and offline_html_dir is None and not confirm_source_permission:
        raise ValueError("Fetching requires --confirm-source-permission")
    paths = [Path(path).resolve() for path in (checkpoint, output, report)]
    if len(set(paths)) != 3:
        raise ValueError("Checkpoint, export and report must be distinct files")
    mode = "synthetic/offline" if offline_html_dir is not None else "source"
    config = {"version": VERSION, "mode": mode, "gap": gap, "timeout": 120,
              "offlineDir": str(Path(offline_html_dir).resolve()) if offline_html_dir else None}
    summary = {"mode": mode, "dryRun": dry_run, "currentness": "unverified",
               "manifestCount": len(entries), "attempted": 0, "succeeded": 0,
               "resumed": 0, "errors": 0, "reviewRequired": 0, "stopped": None, "records": []}
    if dry_run:
        return summary
    state = {"version": VERSION, "records": {}}
    if Path(checkpoint).exists():
        state = json.loads(Path(checkpoint).read_text(encoding="utf-8"))
        if state.get("version") != VERSION or not isinstance(state.get("records"), dict):
            raise ValueError("Unsupported checkpoint")
        if any(record.get("mode") != mode for record in state["records"].values()):
            raise ValueError("Source and synthetic checkpoints must remain separate")
    elif Path(output).exists():
        raise ValueError("Existing export requires its checkpoint")
    last_request = None
    consecutive_failures = 0
    for entry in entries:
        identity = entry["sourceId"]
        fixture = Path(offline_html_dir) / (identity + ".html") if offline_html_dir else None
        html = None
        if fixture is not None:
            try:
                html = fixture.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                pass
        fingerprint = digest({"source": entry, "config": config,
                              "fixture": digest(html) if fixture else None})
        prior = state["records"].get(identity, {})
        if prior.get("fingerprint") == fingerprint and prior.get("status") == "success":
            summary["resumed"] += 1
            consecutive_failures = 0
            continue
        if summary["attempted"] >= limit:
            summary["stopped"] = "limit"
            break
        if last_request is not None:
            time.sleep(max(0, gap - (time.monotonic() - last_request)))
        last_request = time.monotonic()
        summary["attempted"] += 1
        observed = datetime.now(timezone.utc).isoformat()
        record = {"fingerprint": fingerprint, "sourceId": identity, "sourceUrl": entry["sourceUrl"],
                  "observedAt": observed, "mode": mode}
        # Retry an unsuccessful record only once in this run, never loop on errors.
        try:
            if fixture is not None:
                if html is None:
                    raise CollectionError("parse_failure")
            else:
                html = fetch_rendered(entry)
            row = parse_listing(html, entry, observed)
            record.update(status="success", row=row, successFingerprint=fingerprint)
            summary["succeeded"] += 1
        except Exception as error:
            status = error.status if isinstance(error, CollectionError) else "parse_failure"
            record["status"] = status
            if "row" in prior:
                record.update(row=prior["row"], successFingerprint=prior.get("successFingerprint"),
                              retainedPriorSuccess=True)
            summary["errors"] += 1
        status = record["status"]
        record["reviewRequired"] = status in REVIEW_EVIDENCE
        if record["reviewRequired"]:
            record["evidenceCode"] = REVIEW_EVIDENCE[status]
            summary["reviewRequired"] += 1
        consecutive_failures = consecutive_failures + 1 if status in ("timeout", "parse_failure") else 0
        state["records"][identity] = record
        atomic_json(checkpoint, state)
        summary["records"].append({key: record[key] for key in
                                   ("sourceId", "sourceUrl", "observedAt", "status",
                                    "reviewRequired", "evidenceCode") if key in record})
        if record["status"] == "blocked" or consecutive_failures >= 3:
            summary["stopped"] = "blocked" if record["status"] == "blocked" else "circuit_breaker"
            break
    # Preserve previous successes, including records not attempted in this run.
    # Failed refreshes retain their original observedAt and are explicit in report.
    rows = [record["row"] for record in state["records"].values() if "row" in record]
    summary["exported"] = len(rows)
    summary["menuRows"] = sum(len(row["menu_items"]) for row in rows)
    summary["refillOfferings"] = sum(len(row["refill_evidence"]["offerings"]) for row in rows)
    summary["retainedPriorSuccess"] = [key for key, value in state["records"].items()
                                       if value.get("retainedPriorSuccess")]
    summary["unattempted"] = len(entries) - summary["attempted"] - summary["resumed"]
    atomic_json(output, build_export(rows))
    atomic_json(report, summary)
    return summary
