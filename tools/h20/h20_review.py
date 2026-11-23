"""Read recorded H20 submissions and compare their actual affected cases."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from math import isfinite
import json
import re
from statistics import median

BEIJING = timezone(timedelta(hours=8))
SERVER_DATE = re.compile(
    r"\b(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?)\s+\(?Beijing\b"
)


def timestamp(value):
    time = datetime.fromisoformat(value)
    if time.utcoffset() is None:
        raise ValueError(f"Timestamp lacks a timezone: {value!r}")
    return time.astimezone(BEIJING)


def submitted_at(config, submission_id, raw=""):
    match = SERVER_DATE.search(raw)
    if match:
        return datetime.fromisoformat(match[1]).replace(tzinfo=BEIJING), "receipt"
    if config.get("legacy_id_timestamps"):
        # This convention was checked against preserved receipts for this practice.
        millis = int(submission_id[1:9], 36)
        estimate = datetime.fromtimestamp(millis / 1000, BEIJING)
        start, end = (timestamp(config[key]) for key in ("starts_at", "deadline"))
        if start <= estimate < end:
            return estimate, "legacy_id_estimate"
    return None, None


def submission_id(config, url):
    match = re.fullmatch(re.escape(config["origin"]) + r"/submissions/([a-z0-9]+)", url)
    if not match:
        raise ValueError(f"Unexpected receipt URL: {url!r}")
    return match[1]


def row(config, problem, *, identifier, source, sha, status, score, total, cases,
        raw="", receipt_date=None):
    url = f'{config["origin"]}/submissions/{identifier}'
    submission_id(config, url)
    if status == "Accepted":
        if (cases is None or len(cases) != len(problem["cases"])
                or not all(isfinite(value) and value > 0 for value in [total, *cases])
                or not 0 <= score <= problem.get("max_points", 1500)):
            raise ValueError(f"Invalid accepted timing or score: {identifier}")
    received, origin = ((timestamp(receipt_date), "receipt") if receipt_date
                        else submitted_at(config, identifier, raw))
    return {"id": identifier, "url": url, "source": source, "sha256": sha, "status": status,
            "score": score, "total_us": total, "cases_us": cases,
            "received_at": received.isoformat() if received else None,
            "received_at_source": origin}


def historic_rows(config, problem, root):
    archive = problem.get("review_history")
    if archive is None:
        return []
    path = root / problem["directory"] / archive["path"]
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = []
    if archive["format"] == "accepted_submissions":
        if data["contest"] != config["contest"]:
            raise ValueError(f"Wrong contest in {path}")
        for item in data["accepted_submissions"].values():
            labels, times = zip(*item["cases"], strict=True)
            if list(map(str, labels)) != problem["cases"]:
                raise ValueError(f"Wrong case order in {item['url']}")
            rows.append(row(config, problem, identifier=submission_id(config, item["url"]),
                            source=item["source"], sha=item["sha256"], status="Accepted",
                            score=item["score"], total=item["total_us"], cases=list(times)))
    elif archive["format"] == "received":
        if data["contest"] != config["contest"] or list(map(str, data["sizes"])) != problem["cases"]:
            raise ValueError(f"Wrong contest or size order in {path}")
        for item in data["received"]:
            rows.append(row(config, problem, identifier=item["id"], source=item["source"],
                            sha=item.get("sha256"), status=item["status"], score=item.get("points"),
                            total=item.get("time_us"), cases=item.get("times_us"),
                            receipt_date=item.get("submitted_at")))
    else:
        raise ValueError(f"Unsupported receipt archive format: {archive['format']}")
    return rows


def add_row(rows, entry):
    previous = rows.get(entry["id"])
    if previous:
        for key in ("status", "sha256", "score", "total_us", "cases_us"):
            before, after = previous[key], entry[key]
            if before is not None and after is not None and before != after:
                raise ValueError(f"Conflicting {key} for receipt {entry['id']}")
        entry = {**previous, **{key: value for key, value in entry.items() if value is not None}}
    rows[entry["id"]] = entry


def duration(first, last):
    if first is None or last is None:
        return None
    elapsed = (timestamp(last) - timestamp(first)).total_seconds()
    # A captured legacy receipt's timestamp is an estimate, and older manual
    # records may have been registered after the server accepted the attempt.
    return round(elapsed, 3) if elapsed >= 0 else None


def stage_times(event, stamps, entry=None):
    active = event["manifest"]
    received = entry.get("received_at") if entry and entry["received_at_source"] == "receipt" else None
    archived = event["at"]
    linked = stamps.get("linked_submit")
    match = re.search(r"(?s)(?:Evaluation time|Evaluated in).{0,60}?(\d+):([0-5]\d) of",
                      event["receipt"].get("raw", ""))
    view = event["receipt"].get("receipt_view", "detail") if active["action"] == "Submit" else None
    return {"attempt": event["attempt"], "action": active["action"], "receipt_view": view,
            "reserve_to_arm_s": duration(stamps.get("reserved"), stamps.get("armed")),
            "arm_to_archive_s": duration(stamps.get("armed"), archived),
            "arm_to_bound_link_s": duration(stamps.get("armed"), linked),
            "bound_link_to_archive_s": duration(linked, archived),
            "arm_to_server_receipt_s": duration(stamps.get("armed"), received),
            "server_receipt_to_archive_s": duration(received, archived),
            "platform_evaluation_s": int(match[1]) * 60 + int(match[2]) if match else None}


def spread(values):
    return {"min": min(values), "median": median(values), "max": max(values),
            "range": round(max(values) - min(values), 6)}


def phase_summary(phases):
    summaries = {}
    for action in ("Run", "Submit"):
        matching = [item for item in phases if item["action"] == action]
        if not matching:
            continue
        fields = [field for field in matching[0] if field.endswith("_s")]
        summaries[action] = {"attempts": len(matching)}
        for field in fields:
            values = [item[field] for item in matching if item[field] is not None]
            summaries[action][field] = {"samples": len(values), **(spread(values) if values else {})}
    return summaries


def question_report(problem, rows, phases):
    dated = sorted((entry for entry in rows.values() if entry["received_at"]),
                   key=lambda entry: entry["received_at"])
    accepted = [entry for entry in rows.values() if entry["status"] == "Accepted"]
    def score_rank(entry):
        return -entry["score"], entry["received_at"] or "~", entry["id"]

    best = min(accepted, key=score_rank, default=None)
    case_records = {}
    if accepted:
        for i,label in enumerate(problem["cases"]):
            fastest=min(accepted,key=lambda e:(e["cases_us"][i],-e["score"],e["id"]))
            case_records[label]={"us":fastest["cases_us"][i],"receipt":fastest["id"],
                                 "sha256":fastest["sha256"],"source":fastest["source"]}
    progression = []
    groups = defaultdict(list)
    for entry in dated:
        if entry["status"] == "Accepted" and (not progression or entry["score"] > progression[-1]["score"]):
            progression.append(entry)
    for entry in accepted:
        if entry["sha256"]:
            groups[entry["sha256"]].append(entry)
    repeats = []
    repeat_deltas = {case: [] for case in problem["cases"]}
    repeat_total = []
    dated_repeat_groups = 0
    for sha, entries in groups.items():
        if len(entries) >= 2:
            winner = min(entries, key=score_rank)
            repeats.append({"sha256": sha, "ids": [entry["id"] for entry in entries],
                            "accepted_count": len(entries), "best_receipt_id": winner["id"],
                            "score": spread([entry["score"] for entry in entries]),
                            "total_us": spread([entry["total_us"] for entry in entries]),
                            "cases_us": {case: spread([entry["cases_us"][index] for entry in entries])
                                         for index, case in enumerate(problem["cases"])}})
            ordered = sorted((entry for entry in entries if entry["received_at"]),
                             key=lambda entry: (entry["received_at"], entry["id"]))
            if len(ordered) >= 2:
                dated_repeat_groups += 1
            for before, after in zip(ordered, ordered[1:]):
                repeat_total.append(round(abs(before["total_us"] - after["total_us"]), 6))
                for case, old, new in zip(problem["cases"], before["cases_us"], after["cases_us"], strict=True):
                    repeat_deltas[case].append(round(abs(old - new), 6))
    after_best = None
    if best and best["received_at"] and len(dated) == len(rows):
        after_best = sum(entry["received_at"] > best["received_at"] for entry in dated)
    first = progression[0] if progression else None
    to_best = duration(first["received_at"], best["received_at"]) if first else None
    gain = round(best["score"] - first["score"], 4) if first else None
    return {
        "archive_format": problem.get("review_history", {}).get("format"),
        "observed_submits": len(rows), "accepted": len(accepted),
        "statuses": dict(Counter(entry["status"] for entry in rows.values())),
        "missing_receipt_timestamps": len(rows) - len(dated),
        "estimated_receipt_timestamps": sum(entry["received_at_source"] == "legacy_id_estimate" for entry in dated),
        "missing_accepted_sha256": sum(not entry["sha256"] for entry in accepted),
        "best": best, "submits_after_best": after_best,
        "first_dated_accepted": first, "seconds_from_first_accepted_to_best": to_best,
        "points_from_first_accepted_to_best": gain,
        "observed_points_per_hour_to_best": round(3600 * gain / to_best, 4) if to_best else None,
        "seconds_from_best_to_last_submit": (duration(best["received_at"], dated[-1]["received_at"])
                                            if after_best is not None else None),
        "strict_bests": progression, "same_sha_repeats": repeats,
        "same_sha_adjacent_abs_delta_us": {
            "pairs": len(repeat_total), "sha_groups": dated_repeat_groups,
            "total": spread(repeat_total) if repeat_total else None,
            "cases": {case: spread(values) for case, values in repeat_deltas.items() if values},
        },
        "best_recorded_cases":case_records,
        "mixed_receipt_sum_us":round(sum(v["us"] for v in case_records.values()),6) if case_records else None,
        "ledger_phases": phases, "ledger_phase_summary": phase_summary(phases),
        "receipts": [*dated, *(entry for entry in rows.values() if not entry["received_at"])],
    }


def compare_receipts(problem, rows, baseline, candidate, changed_cases):
    old, new = (rows[identifier] for identifier in (baseline, candidate))
    if baseline == candidate or any(entry["status"] != "Accepted" for entry in (old, new)):
        raise ValueError("Comparison requires two distinct accepted receipts")
    known_same = old["sha256"] is not None and old["sha256"] == new["sha256"]
    if (len(set(changed_cases)) != len(changed_cases) or not set(changed_cases) <= set(problem["cases"])
            or (known_same and changed_cases)):
        raise ValueError("Invalid changed cases for this pair")
    changes = set(changed_cases) if changed_cases or known_same else None
    cases = [{"case": label, "changed": None if changes is None else label in changes,
              "baseline_us": before, "candidate_us": after, "saved_us": round(before - after, 6)}
             for label, before, after in zip(problem["cases"], old["cases_us"], new["cases_us"], strict=True)]
    controls = [case["saved_us"] for case in cases if case["changed"] is False]
    targets = [case["saved_us"] for case in cases if case["changed"] is True]
    control_median = median(controls) if controls else None
    return {"baseline": baseline, "candidate": candidate,
            "actual_score_delta": round(new["score"] - old["score"], 4),
            "total_saved_us": round(old["total_us"] - new["total_us"], 6), "cases": cases,
            "control_case_count": len(controls) if changes is not None else None,
            "control_median_saved_us": round(control_median,6) if controls else None,
            "target_saved_minus_control_median_us": (
                round(sum(targets)-len(targets)*control_median,6) if controls and targets else None),
            **{f"{label}_cases_saved_us": (
                None if changes is None else round(sum(case["saved_us"] for case in cases
                                                       if case["changed"] == changed), 6))
               for label, changed in (("changed", True), ("unchanged", False))}}


def review_receipts(config, events, root, *, question=None, baseline=None, candidate=None, changed_cases=()):
    problems = config["problems"]
    selected = {question: problems[question]} if question else problems
    rows = {key: {} for key in selected}
    phases = defaultdict(list)
    stamps = defaultdict(dict)
    for key, problem in selected.items():
        for entry in historic_rows(config, problem, root):
            add_row(rows[key], entry)
    for event in events:
        kind = event["kind"]
        attempt = event["attempt"]
        if kind in ("reserved", "armed", "linked_submit"):
            stamps[attempt][kind] = event["at"]
        if kind != "finished":
            continue
        active, receipt = event["manifest"], event["receipt"]
        key = active["question"]
        if active["contest"] != config["contest"] or active["account"] != config["account"] or key not in selected:
            continue
        entry = None
        if active["action"] == "Submit":
            entry = row(config, selected[key], identifier=submission_id(config, receipt["receipt_url"]),
                        source=active["source"], sha=receipt["sha256"], status=receipt["status"],
                        score=receipt.get("score"), total=receipt.get("total_us"),
                        cases=receipt.get("cases"), raw=receipt.get("raw", ""))
            add_row(rows[key], entry)
        phases[key].append(stage_times(event, stamps[attempt], entry))
    result = {"contest": config["contest"], "account": config["account"],
              "scope": "Observed receipts from the ledger and configured archives",
              "questions": {key: question_report(problem, rows[key], phases[key])
                            for key, problem in selected.items()}}
    if baseline is not None:
        matches = [key for key, entries in rows.items() if baseline in entries and candidate in entries]
        if len(matches) != 1:
            raise ValueError("Both receipt IDs must belong to the same selected problem")
        key, = matches
        result["comparison"] = {"question": key, **compare_receipts(
            selected[key], rows[key], baseline, candidate, changed_cases)}
    return result
