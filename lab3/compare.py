import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def pairs(items):
    return {(item["doc_id"], item["version"]) for item in items}


def covered(case, items):
    found = pairs(items)
    return set(map(tuple, case["expected"])) <= found or (
        case["id"] == "К08" and ("B-04", "1.1") in found
    )


def ask(http, base_url, case, private):
    payload = {"query": case["query"], **case.get("filters", {}), "private": private}
    request = urllib.request.Request(
        base_url.rstrip("/") + "/api/ask",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json"},
    )
    started = time.monotonic()
    with http.open(request, timeout=90) as response:
        answer = json.load(response)
    context = {"index_version": answer["index_version"], "cards": answer["cards"]}
    context_json = json.dumps(context, ensure_ascii=False, sort_keys=True).encode()
    return {
        "request_id": answer["request_id"],
        "route": answer["route"],
        "reason": answer["reason"],
        "elapsed_ms": round((time.monotonic() - started) * 1000),
        "index_version": answer["index_version"],
        "context_sha256": hashlib.sha256(context_json).hexdigest(),
        "expected_in_top5": covered(case, answer["cards"][:5]),
        "expected_in_sources": covered(case, answer["sources"]),
        "cards": [[card["doc_id"], card["version"]] for card in answer["cards"][:5]],
        "sources": [source["url"] for source in answer["sources"]],
        "answer": answer["answer"],
    }


def main():
    parser = argparse.ArgumentParser(description="Сравнение маршрутов RAG на вопросах К01–К08.")
    parser.add_argument("url", nargs="?", default="http://127.0.0.1:18080")
    parser.add_argument("--local-only", action="store_true", help="только запросы private=true")
    args = parser.parse_args()
    questions = json.loads((Path(__file__).parent / "data/control_questions.json").read_text())[:8]
    http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    report = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "base_url": args.url,
        "answer_formats": {"cloud": "generated", "local": "model-selected source excerpts"},
        "cases": [],
    }
    failed = False
    modes = [("private", True)] if args.local_only else [("default", False), ("private", True)]
    for case in questions:
        result = {"id": case["id"], "expected": case["expected"]}
        if case["id"] == "К08":
            result["accepted_alternative"] = [["B-04", "1.1"]]
        for mode, private in modes:
            try:
                result[mode] = ask(http, args.url, case, private)
            except (urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError) as error:
                result[mode] = {"error": str(error)}
                failed = True
        if not args.local_only:
            default_hash = result["default"].get("context_sha256")
            private_hash = result["private"].get("context_sha256")
            result["same_retrieved_context"] = bool(default_hash and default_hash == private_hash)
            failed |= not result["same_retrieved_context"]
        report["cases"].append(result)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
