"""Freeze a source, coordinate one account's evaluation, and reconcile receipts."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LANGUAGES = {".cu": "CUDA C++", ".py": "Triton|CuTe DSL"}
RUN_TERMINAL = {"Sample Run " + status for status in (
    "Passed", "Failed", "Wrong Answer", "Compile Error", "Runtime Error",
    "Time Limit Exceeded", "Memory Limit Exceeded", "Evaluation Error",
    "System Error", "Cancelled", "Error",
)}


class SlotOccupied(ValueError):
    def __init__(self, attempt):
        self.attempt = attempt
        super().__init__(f"Account has a pending evaluation: {attempt}")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def encode(obj):
    return json.dumps(obj, ensure_ascii=False)


def source_bytes(path):
    # Store and compare exactly the bytes entered in the web editor.
    return path.read_text(encoding="utf-8").encode("utf-8")


def digest(data):
    return sha256(data).hexdigest()


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def check_cuda_rules(data, blocked_headers=()):
    # These are the explicit CUDA restrictions on the current contest page.
    tokens = re.sub(rb'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"', b" ", data, flags=re.S)
    match = re.search(rb"\b(?:std\s*::\s*(?:sort|stable_sort)|qsort)\b\s*\(|"
                      rb"\bthrust\s*::|#\s*include\s*<thrust/", tokens)
    if match:
        raise ValueError(f"CUDA source uses a prohibited operation: {match[0].decode('ascii')}")
    includes = set(re.findall(rb"^\s*#\s*include\s*<([^>\n]+)>", tokens, flags=re.M))
    blocked = includes.intersection(header.encode("ascii") for header in blocked_headers)
    if blocked:
        raise ValueError(f"CUDA source includes a header rejected in this contest: {sorted(blocked)}")


def manifest(config, question, action, source, language=None, repeat=None):
    problem = config["problems"][question]
    max_points = problem.get("max_points", 1500)
    if (isinstance(max_points, bool) or not isinstance(max_points, (int, float))
            or not isfinite(max_points) or max_points <= 0):
        raise ValueError(f"Invalid configured points cap for {question}")
    path = Path(source).resolve(strict=True)
    if not path.is_relative_to((ROOT / problem["directory"]).resolve()):
        raise ValueError(f"{path} is outside the configured {question} source directory")
    supported = LANGUAGES[path.suffix].split("|")
    if language is None and len(supported) == 1:
        language = supported[0]
    if language not in supported:
        raise ValueError(f"Specify the supported editor language: {', '.join(supported)}")
    data = source_bytes(path)
    if not data.strip() or data.startswith(b"\xef\xbb\xbf") or b"\x00" in data:
        raise ValueError(f"Empty source or unsupported BOM/NUL: {path}")
    if action == "Submit" and re.search(rb"\b[A-Z][A-Z0-9_]*_PAIR_COMPLETE\b", data):
        raise ValueError("Paired diagnostics use Run")
    if language == "CUDA C++":
        check_cuda_rules(data, config.get("blocked_cuda_headers", ()))
    url = f'{config["origin"]}/contests/{config["contest"]}/problems/{problem["slug"]}'
    return {
        "attempt": uuid4().hex, "contest": config["contest"],
        "question": question, "url": url, "title": problem["title"],
        "account": config["account"], "device": config["device"], "language": language,
        "action": action, "source": str(path.relative_to(ROOT)), "sha256": digest(data),
        "case_count": len(problem["cases"]), "max_points": max_points, "repeat_reason": repeat,
    }


def verified_source(item):
    data = source_bytes(ROOT / item["source"])
    if digest(data) != item["sha256"]:
        raise ValueError(f'Frozen source changed: {item["source"]}')
    return data.decode("utf-8")


@contextmanager
def locked(state):
    state.mkdir(parents=True, exist_ok=True)
    with (state / "account.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def history(state):
    journal = state / "evaluations.jsonl"
    if not journal.exists():
        return []
    return [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]


def pending(events):
    active = None
    for event in events:
        if event["kind"] == "reserved":
            if active:
                raise ValueError("Overlapping reservations in ledger")
            active = dict(event["manifest"], reserved_at=event["at"], phase="reserved")
        elif not active or active["attempt"] != event["attempt"]:
            raise ValueError("Ledger event has no matching reservation")
        elif event["kind"] == "armed" and active["phase"] == "reserved":
            active.update(phase="armed", armed_at=event["at"],
                          previous_ids=event["previous_ids"])
        elif (event["kind"] == "linked_submit" and active["phase"] == "armed"
              and active["action"] == "Submit" and "receipt_url" not in active):
            active["receipt_url"] = event["receipt_url"]
        elif (event["kind"] == "retry_run" and active["phase"] == "armed"
              and active["action"] == "Run" and "retry_at" not in active):
            active.update(retry_at=event["at"], retry_reason=event["reason"])
        elif event["kind"] == "finished" and active["phase"] == "armed":
            active = None
        elif event["kind"] == "busy_rejected" and active["phase"] == "armed":
            active = None
        elif (event["kind"] == "unconfirmed_run" and active["phase"] == "armed"
              and active["action"] == "Run"):
            active = None
        elif event["kind"] == "released" and active["phase"] == "reserved":
            active = None
        else:
            raise ValueError(f'Unexpected ledger transition: {event["kind"]}')
    return active


def append(state, kind, item, **details):
    event = {"kind": kind, "attempt": item["attempt"], "at": utc_now(), **details}
    with (state / "evaluations.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(encode(event) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    return event


def reservation_expired(active):
    if not active or active["phase"] != "reserved" or "lease_seconds" not in active:
        return False
    age = datetime.fromisoformat(utc_now()) - datetime.fromisoformat(active["reserved_at"])
    return age.total_seconds() >= active["lease_seconds"]


def current_slot(state, *, wait_seconds=0):
    if wait_seconds < 0:
        raise ValueError("Slot wait must be nonnegative")
    deadline = monotonic() + wait_seconds
    while state.exists():
        with locked(state):
            active = pending(history(state))
            if not active or reservation_expired(active):
                return None
        remaining = deadline - monotonic()
        if remaining <= 0:
            return active
        sleep(min(1, remaining))
    return None


def reserve(state, item, *, wait_seconds=0, lease_seconds=None):
    if wait_seconds < 0:
        raise ValueError("Slot wait must be nonnegative")
    if lease_seconds is not None and not 1 <= lease_seconds <= 20:
        raise ValueError("Preparation lease must be between 1 and 20 seconds")
    deadline = monotonic() + wait_seconds
    while True:
        with locked(state):
            events = history(state)
            active = pending(events)
            if reservation_expired(active):
                append(state, "released", active, reason="Preparation lease expired")
                active = None
            if not active:
                if item["action"] == "Submit" and not item["repeat_reason"] and any(
                    event["kind"] == "finished" and same_submission(item, event["manifest"])
                    for event in events
                ):
                    raise ValueError("Same source already submitted. Record a repeat reason.")
                data = verified_source(item).encode("utf-8")
                packet = (state / f'{item["attempt"]}.txt').resolve()
                with packet.open("xb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                staged = dict(item, packet_file=str(packet))
                if lease_seconds is not None:
                    staged["lease_seconds"] = lease_seconds
                event = append(state, "reserved", staged, manifest=staged)
                if item["action"] == "Submit":
                    # The browser console can reopen on an older result that
                    # was hidden when the new submission was armed.
                    prior = {}
                    for old in reversed(events):
                        receipt = old.get("receipt", {})
                        address = receipt.get("receipt_url")
                        if receipt.get("url") != item["url"] or not address:
                            continue
                        match = re.fullmatch(r"/submissions/([a-z0-9]+)", urlsplit(address).path)
                        if match:
                            prior[match[1]] = None
                        if len(prior) == 8:
                            break
                    event["known_receipt_ids"] = list(prior)
                return event
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise SlotOccupied(active["attempt"])
        sleep(min(1, remaining))


def same_submission(a, b):
    return all(a[k] == b[k] for k in ("url", "account", "language", "sha256", "action"))


def require_active(state, attempt, phase=None):
    active = pending(history(state))
    if not active or active["attempt"] != attempt or (phase and active["phase"] != phase):
        raise ValueError(f"Attempt {attempt} is not active in the expected phase {phase}")
    return active


def check_submission_url(item, address):
    expected = urlsplit(item["url"])
    url = urlsplit(address)
    if ((url.scheme, url.netloc) != (expected.scheme, expected.netloc)
            or not re.fullmatch(r"/submissions/[a-z0-9]+", url.path) or url.query or url.fragment):
        raise ValueError("Receipt must have an official submission URL")
    if url.path.split("/")[-1] in item.get("previous_ids", ()):
        raise ValueError("Receipt was already present before this evaluation")


def bind_receipt(state, attempt, address):
    with locked(state):
        active = require_active(state, attempt, "armed")
        if active["action"] != "Submit":
            raise ValueError("Only a Submit can bind an official receipt link")
        check_submission_url(active, address)
        if "receipt_url" in active:
            if active["receipt_url"] != address:
                raise ValueError("Submission already has a different receipt link")
            return active
        return append(state, "linked_submit", active, receipt_url=address)


def record_receipt(item, receipt, code=None):
    for key in ("url", "title", "account", "device", "language", "action"):
        if receipt[key] != item[key]:
            raise ValueError(f"Receipt {key} mismatch: {receipt[key]!r} != {item[key]!r}")
    if item["action"] == "Submit":
        check_submission_url(item, receipt["receipt_url"])
        if code is None:
            if not (receipt.get("source_verification") == "editor_and_receipt_link"
                    and receipt.get("attempt") == item["attempt"]
                    and receipt.get("source_sha256") == item["sha256"]
                    and receipt["receipt_url"] == item.get("receipt_url")):
                raise ValueError("Submit needs a verified server source or its bound editor receipt")
        elif digest(code.encode("utf-8")) != item["sha256"]:
            raise ValueError("Server source differs from the frozen submission")
        if receipt["status"] not in {
            "Accepted", "Wrong Answer", "Runtime Error", "Compile Error", "Time Limit Exceeded",
            "Memory Limit Exceeded", "Evaluation Error", "System Error", "Cancelled",
        }:
            raise ValueError(f'Unknown or unfinished status: {receipt["status"]}')
        if receipt["status"] == "Accepted":
            count = item["case_count"]
            # Earlier archives also stored labelled [case, microseconds] pairs.
            cases = [value[1] if isinstance(value, (list, tuple)) and len(value) == 2 else value
                     for value in receipt["cases"]]
            if (receipt["passed"] != f"{count}/{count}" or len(receipt["cases"]) != count
                    or not all(isinstance(time, (int, float)) and not isinstance(time, bool)
                               and isfinite(time) and time > 0
                               for time in [receipt["total_us"], *cases])
                    or not 0 <= receipt["score"] <= item.get("max_points", 1500)):
                raise ValueError("Accepted receipt is missing correctness, timings, or score")
            receipt = {**receipt, "cases": cases}
    else:
        if receipt["status"] not in RUN_TERMINAL:
            raise ValueError("Run has no visible terminal result")
        if receipt["attempt"] != item["attempt"] or receipt["source_sha256"] != item["sha256"]:
            raise ValueError("Run evidence is not bound to the armed source")
    return {**receipt, "sha256": item["sha256"]}


def finish(state, attempt, receipt_path, server_path, bind_problem_receipt=None):
    value = read_json(receipt_path)
    code = source_bytes(Path(server_path)).decode("utf-8") if server_path else None
    with locked(state):
        active = require_active(state, attempt, "armed")
        new_link = False
        if bind_problem_receipt is not None:
            if (active["action"] != "Submit" or code is not None
                    or value.get("receipt_view") != "problem_console"
                    or value.get("receipt_url") != bind_problem_receipt):
                raise ValueError("Combined binding needs the matching problem-console receipt")
            check_submission_url(active, bind_problem_receipt)
            existing_link = active.get("receipt_url")
            if existing_link is not None and existing_link != bind_problem_receipt:
                raise ValueError("Submission already has a different receipt link")
            new_link = existing_link is None
            active = {**active, "receipt_url": bind_problem_receipt}
        receipt = record_receipt(active, value, code)
        if active["action"] == "Submit" and code is None:
            if digest(Path(active["packet_file"]).read_bytes()) != active["sha256"]:
                raise ValueError("Frozen TXT differs from the linked receipt source")
        archive = state / f"{attempt}.receipt.json"
        proof = dict(receipt=receipt, server_source=code)
        if archive.exists():
            if read_json(archive) != proof:
                raise ValueError("Existing recovery evidence differs")
        else:
            with archive.open("x", encoding="utf-8") as handle:
                handle.write(encode(proof) + "\n")
        if new_link:
            append(state, "linked_submit", active, receipt_url=bind_problem_receipt)
        return append(state, "finished", active, manifest=active, receipt=receipt,
                      evidence=archive.name)


def record_busy_rejection(state, attempt, reason):
    if not re.search(r"\bEVALUATION_IN_PROGRESS\b", reason):
        raise ValueError("A fresh, confirmed EVALUATION_IN_PROGRESS rejection is required")
    with locked(state):
        active = require_active(state, attempt, "armed")
        return append(state, "busy_rejected", active, manifest=active, reason=reason)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--config", type=Path, default=HERE / "contest.json")
    cli.add_argument("--state", type=Path)
    commands = cli.add_subparsers(dest="command", required=True)
    for command in ("prepare", "reserve"):
        parser = commands.add_parser(command)
        parser.add_argument("question")
        parser.add_argument("action", choices=("Run", "Submit"))
        parser.add_argument("source")
        parser.add_argument("--language")
        parser.add_argument("--repeat")
        if command == "reserve":
            parser.add_argument("--wait-seconds", type=int, default=0,
                                help="wait this long to claim the shared account slot")
            parser.add_argument("--lease-seconds", type=int, choices=range(1, 21), metavar="SECONDS",
                                help="limit pre-click preparation to at most 20 seconds")
            parser.add_argument("--busy-result", action="store_true",
                                help="return a slot_busy event if the waiting window ends")
    commands.add_parser("status")
    slot = commands.add_parser("slot", help="print yes if the local slot is free, otherwise no")
    slot.add_argument("--wait-seconds", type=int, default=0,
                      help="wait this long for the local slot to become free")
    review = commands.add_parser("review", help="read-only timeline and receipt comparison")
    review.add_argument("--question")
    review.add_argument("--baseline", help="official submission ID")
    review.add_argument("--candidate", help="official submission ID")
    review.add_argument("--changed-case", action="append", default=[])
    for command in ("arm", "release", "finish", "bind-receipt", "retry-run", "reconcile-run", "reject-busy"):
        parser = commands.add_parser(command)
        parser.add_argument("attempt")
        if command == "arm":
            parser.add_argument("--previous-id", action="append", default=[])
        if command == "finish":
            parser.add_argument("receipt")
            parser.add_argument("--server-source")
            parser.add_argument("--bind-problem-receipt", help="bind a new URL from the terminal problem console")
        if command == "bind-receipt":
            parser.add_argument("receipt_url")
        if command in ("retry-run", "reconcile-run", "reject-busy"):
            parser.add_argument("--reason", required=True)
    args = cli.parse_args()
    config = read_json(args.config)
    state = args.state or ROOT / ".h20" / config["account"]
    if args.command in ("prepare", "reserve"):
        item = manifest(config, args.question, args.action, args.source, args.language, args.repeat)
        if args.command == "reserve":
            try:
                item = reserve(state, item, wait_seconds=args.wait_seconds,
                               lease_seconds=args.lease_seconds)
            except SlotOccupied as error:
                if not args.busy_result:
                    raise
                item = {"kind": "slot_busy", "active_attempt": error.attempt}
        print(encode(item))
    elif args.command == "status":
        print(encode(current_slot(state)))
    elif args.command == "slot":
        print("no" if current_slot(state, wait_seconds=args.wait_seconds) else "yes")
    elif args.command == "review":
        from h20_review import review_receipts

        if bool(args.baseline) != bool(args.candidate) or (args.changed_case and not args.baseline):
            review.error("Provide both receipt IDs for a comparison")
        if args.question and args.question not in config["problems"]:
            review.error(f"Unknown question {args.question}")
        events = history(state)
        pending(events)
        result = review_receipts(config, events, ROOT, question=args.question,
                                 baseline=args.baseline, candidate=args.candidate,
                                 changed_cases=args.changed_case)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    elif args.command == "finish":
        print(encode(finish(state, args.attempt, args.receipt, args.server_source, args.bind_problem_receipt)))
    elif args.command == "bind-receipt":
        print(encode(bind_receipt(state, args.attempt, args.receipt_url)))
    elif args.command == "reject-busy":
        print(encode(record_busy_rejection(state, args.attempt, args.reason)))
    elif args.command == "retry-run":
        with locked(state):
            active = require_active(state, args.attempt, "armed")
            if active["action"] != "Run" or "retry_at" in active or not args.reason.strip():
                raise ValueError("One reconciliation retry can be recorded for a sample Run")
            print(encode(append(state, "retry_run", active, reason=args.reason)))
    elif args.command == "reconcile-run":
        with locked(state):
            active = require_active(state, args.attempt, "armed")
            if active["action"] != "Run" or not args.reason.strip():
                raise ValueError("Only an unmatched sample Run can be reconciled this way")
            print(encode(append(state, "unconfirmed_run", active, reason=args.reason,
                                manifest=active)))
    else:
        with locked(state):
            active = require_active(state, args.attempt, "reserved")
            if args.command == "arm":
                verified_source(active)
                if digest(Path(active["packet_file"]).read_bytes()) != active["sha256"]:
                    raise ValueError("Frozen TXT changed after reservation")
                if reservation_expired(active):
                    append(state, "released", active, reason="Preparation lease expired")
                    raise ValueError("Preparation lease expired before evaluation was armed")
                print(encode(append(state, "armed", active, previous_ids=args.previous_id)))
            else:
                print(encode(append(state, "released", active)))


if __name__ == "__main__":
    main()
