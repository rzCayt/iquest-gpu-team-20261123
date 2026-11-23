"""Durable producer queue for the existing H20 browser submitter."""

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from math import isfinite
from pathlib import Path
import sqlite3

from h20_eval import ROOT, append, digest, encode, history, locked, manifest, pending, read_json, reservation_expired, source_bytes
from h20_review import stage_times, submission_id, submitted_at

HERE = Path(__file__).resolve().parent
CONFIGS = ("practice-2026-11-19.json", "contest-2026-11-19.json")
MAX_SUBMISSIONS = 100


class Queue:
    def __init__(self, store, configs, state=None):
        self.store = Path(store).resolve()
        self.store.mkdir(parents=True, exist_ok=True)
        self.configs = {}
        for path in configs:
            path = Path(path).resolve()
            config = read_json(path)
            for question in config["problems"]:
                if question in self.configs:
                    raise ValueError(f"Duplicate question: {question}")
                self.configs[question] = (str(path), config)
        scopes = {(c["contest"], c["origin"], c["account"], c["device"], c["deadline"])
                  for _, c in self.configs.values()}
        if len(scopes) != 1:
            raise ValueError("Configurations must use the same contest, account, device and deadline")
        self.contest, _, self.account, _, deadline = scopes.pop()
        self.deadline = datetime.fromisoformat(deadline)
        self.state = Path(state) if state else ROOT / ".h20" / self.account
        self.db = sqlite3.connect(self.store / "queue.sqlite", timeout=20)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY, question TEXT NOT NULL, sha TEXT NOT NULL,
                body BLOB NOT NULL, metadata TEXT NOT NULL, entered TEXT NOT NULL,
                claimed TEXT, tab TEXT, finished TEXT, result TEXT, UNIQUE(question,sha)
            );
            CREATE TABLE IF NOT EXISTS pilot (
                id INTEGER PRIMARY KEY CHECK(id=1), started TEXT NOT NULL,
                deadline TEXT NOT NULL, cap INTEGER NOT NULL, paused INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS queue_scope (
                id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL
            );
        """)
        scope = encode({question: config for question, (_, config) in sorted(self.configs.items())})
        with self.db:
            self.db.execute("INSERT INTO queue_scope(id,value) VALUES(1,?) ON CONFLICT(id) DO NOTHING", (scope,))
            if self.db.execute("SELECT value FROM queue_scope WHERE id=1").fetchone()[0] != scope:
                raise ValueError("This queue was created with a different contest configuration")

    def enqueue(self, question, items):
        _, config = self.configs[question]
        if not 1 <= len(items) <= 10:
            raise ValueError("Batch needs one to ten candidates")
        entries = []
        for item in items:
            packet = manifest(config, question, "Submit", item["source"])
            cases = list(map(str, item["changed_cases"]))
            points = float(item["expected_points"])
            if (packet["language"] != "CUDA C++" or not cases or len(cases) != len(set(cases))
                    or not set(cases) <= set(config["problems"][question]["cases"])
                    or not isfinite(points) or not item["producer"].strip()
                    or not item["mechanism"].strip()):
                raise ValueError("Invalid candidate metadata")
            data = source_bytes(ROOT / packet["source"])
            if digest(data) != packet["sha256"]:
                raise ValueError("Source changed during admission")
            details = {"producer": item["producer"], "mechanism": item["mechanism"],
                       "source": packet["source"], "changed_cases": cases,
                       "expected_points": points, "baseline": item.get("baseline")}
            entries.append((question, packet["sha256"], data, encode(details), now().isoformat()))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            _, official, jobs = self.refresh()
            closed = self.closed_mechanisms(jobs, official)
            current = {(row["question"], row["sha"]): row for row in jobs}
            incoming = {entry[:2] for entry in entries}.difference(current)
            waiting = sum(row["finished"] is None and self.eligible(row, closed) for row in jobs)
            if waiting + len(incoming) > 6:
                raise ValueError("Queue is full (six outstanding candidates)")
            self.db.executemany("INSERT INTO jobs(question,sha,body,metadata,entered) VALUES(?,?,?,?,?) "
                                "ON CONFLICT(question,sha) DO NOTHING", entries)
            return [dict(self.db.execute("SELECT id,sha FROM jobs WHERE question=? AND sha=?",
                                         entry[:2]).fetchone()) for entry in entries]

    def start(self, minutes, cap):
        if not 0 < minutes <= 720 or not 1 <= cap <= MAX_SUBMISSIONS:
            raise ValueError(f"Batch run is limited to 12 hours and {MAX_SUBMISSIONS} submissions")
        start = now()
        end = min(start + timedelta(minutes=minutes), self.deadline)
        if end <= start:
            raise ValueError("The contest is closed")
        with self.db:
            self.db.execute("INSERT INTO pilot(id,started,deadline,cap) VALUES(1,?,?,?)",
                            (start.isoformat(), end.isoformat(), cap))

    def path(self, row):
        _, config = self.configs[row["question"]]
        return (ROOT / config["problems"][row["question"]]["directory"] / ".batch"
                / f'{self.store.name}-{row["sha"]}.cu')

    def refresh(self):
        with locked(self.state):
            events = history(self.state)
            active = pending(events)
            if reservation_expired(active):
                append(self.state, "released", active, reason="Preparation lease expired")
                active = None
        official = []
        stamps = {}
        for event in events:
            if event["kind"] in ("reserved", "armed"):
                stamps.setdefault(event["attempt"], {})[event["kind"]] = event["at"]
            item = event.get("manifest", {})
            if (event["kind"] != "finished" or item.get("contest") != self.contest
                    or item.get("account") != self.account or item.get("action") != "Submit"
                    or item["question"] not in self.configs):
                continue
            official.append(event)
            queued = self.db.execute("SELECT result FROM jobs WHERE question=? AND sha=?",
                                     (item["question"], item["sha256"])).fetchone()
            if not queued or (queued["result"] and json.loads(queued["result"])["attempt"] != event["attempt"]):
                continue
            result = {key: event["receipt"].get(key) for key in
                      ("status", "receipt_url", "score", "total_us", "cases")}
            _, config = self.configs[item["question"]]
            received, origin = submitted_at(config, submission_id(config, result["receipt_url"]),
                                            event["receipt"].get("raw", ""))
            phase = stage_times(event, stamps.get(event["attempt"], {}),
                                {"received_at": received.isoformat() if received else None,
                                 "received_at_source": origin})
            result.update(phase, received_at=received.isoformat() if origin == "receipt" else None)
            self.db.execute("UPDATE jobs SET finished=?, result=? WHERE question=? AND sha=?",
                            (event["at"], encode(result | {"attempt": event["attempt"]}),
                             item["question"], item["sha256"]))
        return active, official, self.db.execute("SELECT * FROM jobs ORDER BY id").fetchall()

    def check_open(self):
        pilot = self.db.execute("SELECT * FROM pilot").fetchone()
        if not pilot or pilot["paused"] or now() >= datetime.fromisoformat(pilot["deadline"]):
            raise ValueError("Pilot is paused or past the submission deadline")
        return {"open": True}

    def rebind_idle(self, tab):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            active, _, _ = self.refresh()
            if active:
                raise ValueError("An active evaluation must be collected in its original tab")
            cursor = self.db.execute("UPDATE jobs SET tab=? WHERE claimed IS NOT NULL AND finished IS NULL", (tab,))
            return {"tab": tab, "rebound": cursor.rowcount}

    def resume(self, *, cap=None, until_contest_deadline=False):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            active, official, _ = self.refresh()
            pilot = self.db.execute("SELECT * FROM pilot").fetchone()
            if not pilot:
                raise ValueError("No batch has been started")
            deadline = (self.deadline if until_contest_deadline else
                        datetime.fromisoformat(pilot["deadline"]))
            if now() >= min(deadline, self.deadline):
                raise ValueError("The batch window is closed")
            cap = pilot["cap"] if cap is None else cap
            if not 1 <= cap <= MAX_SUBMISSIONS:
                raise ValueError(f"Submission cap must be at most {MAX_SUBMISSIONS}")
            count = sum(event["at"] >= pilot["started"] for event in official)
            if count >= cap:
                raise ValueError("The batch has reached its submission cap")
            if active:
                raise ValueError("Collect the active evaluation before resuming")
            self.db.execute("UPDATE pilot SET paused=0,deadline=?,cap=?",
                            (deadline.isoformat(), cap))
            return {"paused": False, "submissions": count, "cap": cap,
                    "deadline": deadline.isoformat()}

    def comparison(self, question, details, result, anchors):
        anchor = anchors.get((question, details["baseline"]))
        if not anchor or result["status"] != "Accepted":
            return {}
        _, config = self.configs[question]
        cases = config["problems"][question]["cases"]
        return {"delta_points": round(result["score"] - anchor["score"], 4),
                "changed_delta_us": {
                    case: round(before - after, 3)
                    for case, before, after in zip(cases, anchor["cases"], result["cases"], strict=True)
                    if case in details["changed_cases"]}}

    def closed_mechanisms(self, jobs, official):
        anchors = {(e["manifest"]["question"], e["receipt"]["receipt_url"].rsplit("/", 1)[-1]): e["receipt"]
                   for e in official if e["receipt"]["status"] == "Accepted"}
        streak = Counter()
        for row in sorted((row for row in jobs if row["finished"]), key=lambda row: row["finished"]):
            details = json.loads(row["metadata"])
            comparison = self.comparison(row["question"], details, json.loads(row["result"]), anchors)
            if not comparison:
                continue
            key = row["question"], details["mechanism"]
            changed = list(comparison["changed_delta_us"].values())
            if comparison["delta_points"] > 0 or any(delta > 0 for delta in changed):
                streak[key] = 0
            elif any(delta < 0 for delta in changed):
                streak[key] += 1
        return {key for key, failures in streak.items() if failures >= 2}

    @staticmethod
    def eligible(row, closed):
        return row["claimed"] is not None or (row["question"], json.loads(row["metadata"])["mechanism"]) not in closed

    def tick(self, tab, prefer=None):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            active, official, jobs = self.refresh()
            ready = [row for row in jobs if row["finished"] is None]
            if active:
                owned = next((row for row in ready if row["tab"] == tab
                              and active["source"] == str(self.path(row).relative_to(ROOT))
                              and active["sha256"] == row["sha"]), None)
                if owned and active["phase"] == "armed":
                    return {"status": "recover", "attempt": active["attempt"],
                            "config": self.configs[owned["question"]][0]}
                return {"status": "busy", "attempt": active["attempt"]}
            pilot = self.db.execute("SELECT * FROM pilot").fetchone()
            count = sum(event["at"] >= pilot["started"] for event in official) if pilot else 0
            if (not pilot or pilot["paused"] or now() >= datetime.fromisoformat(pilot["deadline"])
                    or count >= pilot["cap"]):
                return {"status": "stopped", "submissions": count}
            closed = self.closed_mechanisms(jobs, official)
            ready = [row for row in ready if self.eligible(row, closed)]
            if not ready:
                return {"status": "waiting", "submissions": count}
            if any(row["claimed"] and row["tab"] != tab for row in ready):
                raise ValueError("Resume in the original contest tab")
            completed = Counter(row["question"] for row in jobs if row["finished"])
            def priority(row):
                question = row["question"]
                weight = 2 if question in ("A", "C") else 1
                return (question != prefer, not bool(row["claimed"]), completed[question] / weight,
                        -json.loads(row["metadata"])["expected_points"] if completed[question] else 0,
                        row["id"])
            job = min(ready, key=priority)
            path = self.path(job)
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                with path.open("xb") as handle:
                    handle.write(job["body"])
            if path.read_bytes() != job["body"]:
                raise ValueError("Frozen source differs from the queue")
            self.db.execute("UPDATE jobs SET claimed=COALESCE(claimed,?),tab=? WHERE id=?",
                            (now().isoformat(), tab, job["id"]))
            preview = manifest(self.configs[job["question"]][1], job["question"], "Submit", path)
            return {"status": "send", "id": job["id"], "question": job["question"],
                    "source": str(path), "sha": job["sha"], "config": self.configs[job["question"]][0],
                    "url": preview["url"], "preview": preview,
                    "deadline": pilot["deadline"], "submissions": count}

    def report(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            _, official, jobs = self.refresh()
            pilot = self.db.execute("SELECT * FROM pilot").fetchone()
            closed = self.closed_mechanisms(jobs, official)
            output = {}
            for question in self.configs:
                group = [row for row in jobs if row["question"] == question]
                finished = [json.loads(row["result"]) | json.loads(row["metadata"]) |
                            {key: row[key] for key in ("sha", "entered", "claimed", "finished")}
                            for row in group if row["finished"]]
                accepted = sorted((row for row in finished if row["status"] == "Accepted"),
                                  key=lambda row: (-row["score"], row["finished"]))
                scored = [e for e in official if e["manifest"]["question"] == question
                          and e["receipt"]["status"] == "Accepted"]
                anchors = {(question, e["receipt"]["receipt_url"].rsplit("/", 1)[-1]): e["receipt"]
                           for e in scored}
                for row in accepted:
                    row.update(self.comparison(question, row, row, anchors))
                old = max((e["receipt"]["score"] for e in scored if not pilot or e["at"] < pilot["started"]),
                          default=0)
                top = max((e["receipt"]["score"] for e in scored), default=0)
                waiting = sum(row["finished"] is None and bool(self.eligible(row, closed)) for row in group)
                output[question] = {"waiting": waiting, "finished": len(finished),
                                    "parked": len(group) - len(finished) - waiting,
                                    "top3": accepted[:3], "lowest": accepted[-1:], "best": top,
                                    "gain": round(top - old, 4),
                                    "parked_mechanisms": sorted(name for q, name in closed if q == question),
                                    "failures": [row for row in finished if row["status"] != "Accepted"],
                                    "results": finished}
            return output


def now():
    return datetime.now(timezone.utc)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--store", required=True, type=Path)
    parser.add_argument("--config", action="append", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    enqueue = commands.add_parser("enqueue")
    enqueue.add_argument("question")
    enqueue.add_argument("batch", type=Path)
    start = commands.add_parser("start")
    start.add_argument("--minutes", type=float, default=30)
    start.add_argument("--limit", type=int, default=12)
    tick = commands.add_parser("tick")
    tick.add_argument("tab")
    tick.add_argument("--prefer")
    commands.add_parser("rebind-idle").add_argument("tab")
    commands.add_parser("report")
    commands.add_parser("check-open")
    commands.add_parser("pause")
    resume = commands.add_parser("resume")
    resume.add_argument("--limit", type=int)
    resume.add_argument("--until-contest-deadline", action="store_true")
    args = parser.parse_args()
    queue = Queue(args.store, args.config or [HERE / name for name in CONFIGS])
    try:
        if args.command == "enqueue":
            result = queue.enqueue(args.question, read_json(args.batch))
        elif args.command == "start":
            result = queue.start(args.minutes, args.limit)
        elif args.command == "tick":
            result = queue.tick(args.tab, args.prefer)
        elif args.command == "rebind-idle":
            result = queue.rebind_idle(args.tab)
        elif args.command == "check-open":
            result = queue.check_open()
        elif args.command == "pause":
            with queue.db:
                queue.db.execute("UPDATE pilot SET paused=1")
            result = {"paused": True}
        elif args.command == "resume":
            result = queue.resume(cap=args.limit, until_contest_deadline=args.until_contest_deadline)
        else:
            result = queue.report()
        print(encode(result))
    finally:
        queue.db.close()


if __name__ == "__main__":
    main()
