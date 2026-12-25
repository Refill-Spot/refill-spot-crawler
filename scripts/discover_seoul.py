"""Manual pending-candidate discovery, never publication or eligibility evidence.

Transport uses the installed ego-browser CLI (`ego-browser nodejs`) with an isolated task space.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import quote, urlsplit, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.core.collection import atomic_json, digest, validate_manifest

DISTRICTS = (
    "종로구", "중구", "용산구", "성동구", "광진구", "동대문구", "중랑구", "성북구",
    "강북구", "도봉구", "노원구", "은평구", "서대문구", "마포구", "양천구", "강서구",
    "구로구", "금천구", "영등포구", "동작구", "관악구", "서초구", "강남구", "송파구", "강동구",
)
ORIGIN = "https://www.diningcode.com"
MARKER = "SEOUL_DISCOVERY_RESULT="


def search_url(district):
    if district not in DISTRICTS:
        raise ValueError("Not an official Seoul district")
    return ORIGIN + "/list.dc?query=" + quote(f"서울 {district} 무한리필", safe="")


def profile_id(url):
    if not isinstance(url, str):
        return None
    parsed = urlsplit(url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    values = query.get("rid", [])
    if (parsed.scheme != "https" or parsed.netloc != "www.diningcode.com"
            or parsed.path != "/profile.php" or parsed.fragment or set(query) != {"rid"}
            or len(values) != 1 or not re.fullmatch(r"[A-Za-z0-9]+", values[0])):
        return None
    return values[0]


def browser_script(district):
    source = json.dumps(search_url(district))
    return r'''let task;
let owned;
let result = {status: "protocol_error"};
try {
  task = await createTaskSpace("refill-spot-discover-" + Date.now() + "-" + Math.random().toString(36).slice(2, 8));
  owned = task.page("p1");
  await owned.goto(SOURCE);
  const url = await owned.url();
  const title = await owned.title();
  const view = await owned.snapshot();
  const blocked = /captcha|access\s*denied|verify you are human|접근\s*(차단|제한)|자동\s*입력\s*방지/i;
  if (blocked.test(title + " " + JSON.stringify(view))) result = {status: "blocked"};
  else if (url !== SOURCE) result = {status: "unexpected_url"};
  else result = await owned.evaluate(() => {
    const blocked = /captcha|access\s*denied|verify you are human|접근\s*(차단|제한)|자동\s*입력\s*방지/i;
    if (blocked.test(document.body.innerText) || document.querySelector('[id*="captcha"], iframe[src*="captcha"]'))
      return {status: "blocked"};
    const rows = [];
    for (const anchor of document.querySelectorAll("a[href]")) {
      const heading = anchor.querySelector("h2");
      if (!heading || anchor.closest('[itemprop="review"], .review, .reviews')) continue;
      let url;
      try { url = new URL(anchor.getAttribute("href"), document.baseURI); }
      catch { continue; }
      const id = url.searchParams.get("rid");
      if (url.origin !== "https://www.diningcode.com" || url.username || url.password ||
          url.pathname !== "/profile.php" || url.hash ||
          [...url.searchParams.keys()].length !== 1 || !/^[A-Za-z0-9]+$/.test(id || "")) continue;
      // Only semantic address text inside this result, never a query/district fallback.
      const address = anchor.querySelector('address, [itemprop="address"]');
      rows.push({sourceId: id, sourceUrl: url.href, name: heading.innerText.trim(),
                 address: address ? address.innerText.trim() || null : null});
    }
    return {status: "ok", rows};
  });
} catch (error) {
  result = {status: /timeout/i.test(String(error)) ? "timeout" : "browser_error"};
} finally {
  if (task) {
    try { await task.finish({keep: []}); } catch { result = {status: "cleanup_error"}; }
  }
}
console.log("SEOUL_DISCOVERY_RESULT=" + JSON.stringify(result));
'''.replace("SOURCE", source)


def fetch_district(district):
    try:
        # ego-browser prints console.log to stderr, so read both streams as one.
        completed = subprocess.run(
            ["ego-browser", "nodejs"], input=browser_script(district),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", timeout=120,
        )
    except subprocess.TimeoutExpired:
        return {"status": "timeout"}
    except OSError:
        return {"status": "browser_error"}
    if completed.returncode:
        return {"status": "browser_error"}
    lines = [line[len(MARKER):] for line in completed.stdout.splitlines() if line.startswith(MARKER)]
    try:
        if len(lines) != 1:
            raise ValueError("Expected one marker")
        result = json.loads(lines[0])
        if not isinstance(result, dict):
            raise ValueError("Expected object")
        status = result.get("status")
        if status == "ok" and isinstance(result.get("rows"), list):
            return {"status": status, "rows": result["rows"]}
        if status in {"blocked", "unexpected_url", "timeout", "browser_error", "cleanup_error"}:
            return {"status": status}
    except (ValueError, TypeError):
        pass
    return {"status": "protocol_error"}


def classify(rows, district, existing, seen):
    candidates, missing, invalid = [], [], []
    known = duplicates = 0
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            invalid.append({"row": index, "fields": ["record"]})
            continue
        absent = [key for key in ("sourceId", "sourceUrl", "name")
                  if row.get(key) is None or row.get(key) == ""]
        bad = []
        identity = row.get("sourceId")
        if "sourceId" not in absent and (not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9]+", identity)):
            bad.append("sourceId")
        try:
            valid_url = profile_id(row.get("sourceUrl"))
        except ValueError:
            valid_url = None
        if "sourceUrl" not in absent and (valid_url is None or valid_url != identity):
            bad.append("sourceUrl")
        if "name" not in absent and (not isinstance(row["name"], str) or not row["name"].strip()):
            bad.append("name")
        address = row.get("address")
        if address is not None and (not isinstance(address, str) or not address.strip()):
            bad.append("address")
        if absent:
            missing.append({"row": index, "fields": absent})
        if bad:
            invalid.append({"row": index, "fields": bad})
        if absent or bad:
            continue
        if address is None:
            missing.append({"row": index, "fields": ["address"]})
        if identity in existing:
            known += 1
        elif identity in seen:
            duplicates += 1
        else:
            seen.add(identity)
            candidates.append({"sourceId": identity, "sourceUrl": row["sourceUrl"],
                               "name": row["name"].strip(), "address": address,
                               "source": "diningcode_search", "regionStatus": "needs_address_verification",
                               "discoveredInDistrictQuery": district})
    return {"candidates": candidates, "missingFields": missing, "invalidFields": invalid,
            "knownIdsFiltered": known, "duplicateIdsFiltered": duplicates}


def discover(manifest, checkpoint, output, *, limit=3, confirm_source_permission=False):
    if not confirm_source_permission:
        raise ValueError("Explicit source permission confirmation required")
    if not 1 <= limit <= 25:
        raise ValueError("limit-districts must be 1..25")
    paths = [Path(path).resolve() for path in (manifest, checkpoint, output)]
    if len(set(paths)) != 3:
        raise ValueError("Manifest, checkpoint and output must be distinct")
    manifest, checkpoint, output = paths
    entries = json.loads(manifest.read_text(encoding="utf-8-sig"))
    validate_manifest(entries)
    if len(entries) != 436 or any(profile_id(entry["sourceUrl"]) != entry["sourceId"] for entry in entries):
        raise ValueError("Existing manifest must contain exactly 436 unique alphanumeric DiningCode IDs")
    fingerprint = digest(entries)
    if checkpoint.exists():
        state = json.loads(checkpoint.read_text(encoding="utf-8"))
        if state.get("kind") != "pending_seoul_candidates" or state.get("version") != 1 or state.get("manifestDigest") != fingerprint:
            raise ValueError("Checkpoint does not match current manifest/format")
    else:
        if output.exists():
            raise ValueError("Output exists without checkpoint")
        state = {"kind": "pending_seoul_candidates", "version": 1, "manifestDigest": fingerprint,
                 "publicationReady": False, "eligibilityStatus": "unverified",
                 "districts": {}, "candidates": [], "stopped": None}
        atomic_json(checkpoint, state)
    existing = {entry["sourceId"] for entry in entries}
    seen = {row["sourceId"] for row in state["candidates"]}
    # Failed or interrupted attempts are never automatically retried, including on resume.
    atomic_json(output, state)
    if state["stopped"]:
        return state
    attempted = False
    for district in DISTRICTS[:limit]:
        if district in state["districts"]:
            continue
        if attempted or state["districts"]:
            time.sleep(3)
        attempted = True
        state["districts"][district] = {"status": "interrupted", "queryUrl": search_url(district)}
        atomic_json(checkpoint, state)
        result = fetch_district(district)
        record = state["districts"][district]
        record["status"] = result["status"]
        if result["status"] == "ok":
            classified = classify(result["rows"], district, existing, seen)
            state["candidates"].extend(classified.pop("candidates"))
            record.update(classified)
        else:
            state["stopped"] = result["status"]
        atomic_json(checkpoint, state)
        atomic_json(output, state)
        if state["stopped"]:
            break
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--existing-manifest", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit-districts", type=int, choices=range(1, 26), default=3)
    parser.add_argument("--confirm-source-permission", action="store_true", required=True)
    args = parser.parse_args()
    try:
        state = discover(args.existing_manifest, args.checkpoint, args.output,
                         limit=args.limit_districts, confirm_source_permission=args.confirm_source_permission)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Discovery refused ({type(error).__name__}); check input files and access policy.\n")
    print(json.dumps({"pendingCandidates": len(state["candidates"]), "stopped": state["stopped"]}))
    return int(bool(state["stopped"] or any(row["status"] != "ok" for row in state["districts"].values())))


if __name__ == "__main__":
    sys.exit(main())
