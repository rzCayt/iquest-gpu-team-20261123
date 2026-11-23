"""Inspect H20 pair artifacts and reuse the current contest's timing adapters."""

import argparse
from importlib import import_module
from math import isfinite
from pathlib import Path
import re
from statistics import median, quantiles
import sys

import c_release_pair
from h20_eval import HERE, ROOT, digest, encode, manifest, read_json, source_bytes
from pair_core import compile_cuda, compose, diff_sm90, summarize


def build_c_dispatch(directory):
    folder = ROOT / directory
    template = folder / "118_spine_transport_timeline.cu"
    fragment = folder / "h20_dispatch_latency_probe.cuh"
    path = folder / "h20_dispatch_latency_v3_20261118.cu"
    source = source_bytes(template).decode("utf-8")
    separator = '\n}\n\nextern "C" void solution('
    old_sort = "void sort_samples(float* a) {\n    for (int i = 1; i < kReps; ++i)"
    new_sort = "void sort_samples(float* a, int count = kReps) {\n    for (int i = 1; i < count; ++i)"
    if (source.count(separator) != 1 or source.count("diag::measure()") != 1
            or source.count(old_sort) != 1):
        raise ValueError(f"Unexpected V118 diagnostic template: {template}")
    source = source.replace(
        separator, "\n" + source_bytes(fragment).decode("utf-8") + separator
    ).replace(old_sort, new_sort).replace("diag::measure()", "diag::measure_dispatch()").encode("utf-8")
    if path.exists():
        if path.read_bytes() != source:
            raise ValueError(f"Existing diagnostic has different bytes: {path}")
    else:
        with path.open("xb") as stream:
            stream.write(source)
    return {"source": str(path), "sha256": digest(source)}


def c_dispatch(text, cases, device):
    lines = [line.strip() for line in text.splitlines() if line.strip().startswith("C_DISPATCH_")]
    if (not lines or not lines[0].startswith(f"C_DISPATCH_DEVICE NVIDIA {device} ")
            or lines[-1] != "C_DISPATCH_COMPLETE"):
        raise ValueError("Incomplete C dispatch diagnostic or device mismatch")
    expected = {(int(n), mode, arm) for n in cases for mode in (0, 1)
                for arm in ("empty", "cooperative_empty", "copy", "scan")}
    result = {}
    first = {}
    for line in lines:
        if line.startswith("C_DISPATCH_FIRST "):
            _, n, *measurements = line.split()
            values = list(map(float, measurements))
            if len(values) not in (1, 2) or int(n) in first or any(
                not 0 < value < float("inf") for value in values
            ):
                raise ValueError(f"Malformed first-call timing: {line}")
            first[int(n)] = values[-1]
        elif line.startswith("C_DISPATCH_US "):
            _, n, mode, arm, *measurements = line.split()
            key = int(n), int(mode), arm
            values = list(map(float, measurements))
            if len(values) not in (3, 4):
                raise ValueError(f"Malformed dispatch timing: {line}")
            q1, q2, q3 = values[-3:]
            if (key in result or not 0 < q1 <= q2 <= q3 < float("inf")
                    or (len(values) == 4 and not 0 <= values[0] < float("inf"))):
                raise ValueError(f"Malformed dispatch timing: {line}")
            result[key] = values
    if result.keys() != expected or first.keys() != set(map(int, cases)):
        raise ValueError("Dispatch timing matrix is incomplete")
    checks = [tuple(map(int, line.split()[1:])) for line in lines
              if line.startswith("C_DISPATCH_CHECK ")]
    if len(checks) != 2 * len(cases) or set(checks) != {
        (int(n), seed, 0) for n in cases for seed in (0, 1)
    }:
        raise ValueError("Dispatch output checks are incomplete or failed")
    timings = [{"n": n, "prequeued": mode, "arm": arm,
             **({"host_us": timing[0]} if len(timing) == 4 else {}),
             "event_q1_us": timing[-3], "event_us": timing[-2], "event_q3_us": timing[-1]}
            for (n, mode, arm), timing in sorted(result.items())]
    return {"first_event_us": first, "timing": timings, "output_checks": len(checks)}


def c_spine(text, cases, device):
    prefixes = ("C_RELEASE", "C_TERMINAL", "C_VSPINE", "C_SPINE")
    observed = [name for name in prefixes if name + "_DEVICE " in text]
    if len(observed) != 1:
        raise ValueError("Expected one C spine diagnostic")
    prefix, = observed
    lines = [line.strip() for line in text.splitlines()
             if line.strip().startswith(prefix + "_")]
    if not lines or not lines[0].startswith(f"{prefix}_DEVICE NVIDIA {device} "):
        raise ValueError(f"Missing NVIDIA {device} runtime identity")
    if lines[-1] != prefix + "_COMPLETE" or any(
        line.startswith(tuple(prefix + suffix for suffix in
                              ("_INVALID", "_BIT_INVALID", "_ERROR", "_UNAVAILABLE")))
        for line in lines
    ):
        raise ValueError("Incomplete or failed C spine diagnostic")
    conditions = {(int(n), state) for n in cases
                  for state in range(2 if prefix == "C_SPINE" else 3)}
    result = {}
    paired = {}
    for line in lines:
        if line.startswith(prefix + "_US "):
            _, n, state, *timings = line.split()
            key = (int(n), int(state))
            if key in result:
                raise ValueError(f"Duplicate timing row: {key}")
            values = {k: float(v) for k, v in (field.split("=") for field in timings)}
            if len(values) != 4 or any(not 0 < value < float("inf") for value in values.values()):
                raise ValueError(f"Invalid timing row: {line}")
            if prefix == "C_VSPINE":
                values["vector_spine"] = values.pop("release")
            result[key] = values
        if prefix == "C_VSPINE" and line.startswith(prefix + "_PAIR "):
            _, n, state, *quantiles = line.split()
            key = (int(n), int(state))
            if key in paired:
                raise ValueError(f"Duplicate paired timing row: {key}")
            low, median, high = map(float, quantiles)
            if not float("-inf") < low <= median <= high < float("inf"):
                raise ValueError(f"Invalid paired timing row: {line}")
            paired[key] = {"q25": low, "median": median, "q75": high}
    if result.keys() != conditions:
        raise ValueError(f"Missing C conditions: {conditions - result.keys()}")
    records = [{"n": n, "state": state, "timings_us": result[n, state]} for n, state in sorted(result)]
    if prefix == "C_VSPINE":
        if paired.keys() != conditions:
            raise ValueError(f"Missing C paired conditions: {conditions - paired.keys()}")
        for record in records:
            record["candidate_minus_v63_us"] = paired[record["n"], record["state"]]
    return records


def a_target(text):
    for n in (256, 512):
        if f"TARGET_PAIR_COMPLETE n={n}" not in text:
            raise ValueError(f"Missing A completion marker at n={n}")
    if "TARGET_LAUNCH_FAILED" in text:
        raise ValueError("A candidate launch failed")
    checks = re.findall(r"TARGET_CHECK n=(\d+) phase=(\d+) failure=(\d+)", text)
    expected = {(str(n), str(phase), "0") for n in (256, 512) for phase in (0, 1)}
    if len(checks) != 4 or set(checks) != expected:
        raise ValueError("A output checks missing or failed")
    rows = {}
    for n, rep, mode, ms in re.findall(
        r"TARGET_PAIR n=(\d+) rep=(\d+) mode=(\d+) ms=(\d+\.\d+)", text
    ):
        key = (int(n), int(rep), int(mode))
        if key in rows or not 0 < float(ms):
            raise ValueError(f"Invalid A timing row: {key}")
        rows[key] = float(ms) * 1000
    expected = {(n, rep, mode) for n in (256, 512) for rep in range(7) for mode in (0, 1)}
    if rows.keys() != expected:
        raise ValueError("A pair timings are missing or unexpected")
    return [{"n": n, "paired_gain_us": median(
        rows[n, rep, 0] - rows[n, rep, 1] for rep in range(7)
    )} for n in (256, 512)]


def a_k7_fft32(text, device):
    if not text.startswith(f"K7_R32_DEVICE NVIDIA {device} ") or not text.rstrip().endswith(
        "K7_R32_COMPLETE"
    ):
        raise ValueError("K7 FFT32 diagnostic is incomplete or has the wrong device")
    normalized = (
        text.replace("K7_R32_CHECK ", "K7_R32_CHECK case=256,7 ")
        .replace(" bad=", " failure=")
        .replace("K7_R32_TIME ", "K7_R32_PAIR case=256,7 ")
        .replace("K7_R32_COMPLETE", "K7_R32_PAIR_COMPLETE case=256,7")
    )
    return summarize(normalized, "K7_R32", 5, 4, 6)


def a_paired_cost(text):
    if ("BOTH_PAIR_COMPLETE n=512" not in text
            or re.search(r"BOTH_\w*FAILED|A_STAGE_ERROR", text)):
        raise ValueError("A K9 paired cost diagnostic did not complete")
    checks = re.findall(r"BOTH_CHECK n=512 phase=(\d+) mode=(\d+) failure=(\d+)", text)
    expected = {("0", "1", "0"), ("0", "2", "0"), ("1", "1", "0"), ("2", "1", "0")}
    transport = re.findall(r"BOTH_TRANSPORT_CHECK mode=(\d+) failure=(\d+)", text)
    if len(checks) != 4 or set(checks) != expected or sorted(transport) != [("1", "0"), ("2", "0")]:
        raise ValueError("A K9 diagnostic output checks missing or failed")

    def timings(pattern, modes):
        matches = re.findall(pattern, text)
        values = {(int(rep), int(mode)): float(ms) * 1000 for rep, mode, ms in matches}
        if (len(matches) != 7 * modes or values.keys() != {
            (rep, mode) for rep in range(7) for mode in range(modes)
        } or any(not 0 < value < float("inf") for value in values.values())):
            raise ValueError("A K9 timing matrix is incomplete")
        return [median(values[rep, mode] for rep in range(7)) for mode in range(modes)], values

    pair, samples = timings(r"BOTH_PAIR n=512 rep=(\d+) mode=(\d+) ms=(\d+\.\d+)", 2)
    transport_us, _ = timings(r"BOTH_TRANSPORT rep=(\d+) mode=(\d+) ms=(\d+\.\d+)", 3)
    phases = []
    for payload in re.findall(r"BOTH_PHASE ([^\n]+)", text):
        values = {key: int(value) for key, value in re.findall(r"(\w+)=(\d+)", payload)}
        if not {"x", "y", "z", "rank", "fir", "forward_y", "input_barrier"}.issubset(values):
            raise ValueError("Malformed A K9 kernel phase row")
        phases.append(values)
    if not phases:
        raise ValueError("A K9 instrumented phase evidence is missing")
    phase_keys = phases[0].keys() - {"x", "y", "z", "rank"}
    return {"pair_us": pair, "fold_gain_us": median(
        samples[rep, 0] - samples[rep, 1] for rep in range(7)
    ), "transport_us": transport_us, "trace_samples": len(phases),
            "median_trace_cycles": {key: median(p[key] for p in phases)
                                    for key in sorted(phase_keys)}}


def b_existing(directory, path):
    sys.path.insert(0, str(ROOT / directory))
    try:
        parser = import_module("summarize_cosine")
        tag, labels = parser.RUNS[path.stem]
        return parser.run(path, tag, labels)
    finally:
        sys.path.pop(0)


def recent_receipt(path, question, prefix, cases, states, arms, check_arms, device, title):
    receipt = read_json(path)["receipt"]
    if (receipt["status"] != "Sample Run Passed" or receipt["action"] != "Run"
            or receipt["device"] != device or receipt["title"] != title):
        raise ValueError("Expected a passed Run receipt on the configured device")
    labels = tuple(map(int, cases))
    conditions = {(n, state) for n in labels for state in range(states)}
    lines = [line for line in receipt["raw"].splitlines() if line.startswith(prefix + "_")]
    if (not lines or not lines[0].startswith(f"{prefix}_DEVICE NVIDIA {device} ")
            or any(line.startswith(tuple(prefix + suffix for suffix in
                                     ("_UNAVAILABLE", "_INVALID", "_BIT_INVALID",
                                      "_NUMERIC_INVALID", "_ERROR"))) for line in lines)):
        raise ValueError("Run device or diagnostic verification failed")
    times = {}
    results = []
    if question == "B":
        expected = {(n, state, arm) for n, state in conditions for arm in range(arms)}
        checks = [tuple(map(int, line.split()[1].split(","))) for line in lines
                  if line.startswith(prefix + "_CHECK ")]
        expected_checks = {(n, phase, arm, 0) for n in labels for phase in (0, 1)
                           for arm in range(check_arms)}
        ends = [int(line.split()[1]) for line in lines if line.startswith(prefix + "_COMPLETE ")]
        if (set(checks) != expected_checks or len(checks) != len(expected_checks)
                or set(ends) != set(labels) or len(ends) != len(labels)):
            raise ValueError("B diagnostic completion or output checks are incomplete")
        for line in lines:
            if line.startswith(prefix + "_TIME "):
                fields = line.split()[1].split(",")
                key = tuple(map(int, fields[:3]))
                values = tuple(map(float, fields[3:]))
                if key in times or not values or any(not 0 < v < float("inf") for v in values):
                    raise ValueError(f"Bad B time row: {line}")
                times[key] = values
        if times.keys() != expected or len({len(v) for v in times.values()}) != 1:
            raise ValueError("Incomplete B timing matrix")
        for n, state in sorted(conditions):
            baseline = times[n, state, 0]
            paired = [tuple(x - y for x, y in zip(baseline, times[n, state, a], strict=True))
                      for a in range(1, arms)]
            quartiles = [quantiles(samples, n=4, method="inclusive") if len(samples) > 1
                         else [samples[0]] * 3 for samples in paired]
            results.append({"n": n, "state": state,
                            "median_us": [median(times[n, state, a]) for a in range(arms)],
                            "paired_gain_us": [round(median(samples), 3) for samples in paired],
                            "paired_gain_quartiles_us": [[round(value, 3) for value in row]
                                                         for row in quartiles]})
    else:
        if lines[-1] != prefix + "_COMPLETE":
            raise ValueError("C diagnostic completion is missing")
        expected = {(n, state, arm) for n, state in conditions for arm in range(1, arms)}
        for line in lines:
            if line.startswith(prefix + "_PAIR "):
                _, n, state, *fields = line.split()
                arm = int(fields.pop(0)) if len(fields) == 4 else 1
                key = int(n), int(state), arm
                q1, q2, q3 = map(float, fields)
                if key in times or not all(map(isfinite, (q1, q2, q3))) or not q1 <= q2 <= q3:
                    raise ValueError(f"Bad C pair row: {line}")
                times[key] = q1, q2, q3
        if times.keys() != expected:
            raise ValueError("Incomplete C paired timing matrix")
        for n, state in sorted(conditions):
            results.append({"n": n, "state": state,
                            "paired_gain_us": [-times[n, state, a][1] for a in range(1, arms)],
                            "candidate_minus_base_quartiles_us":
                                [times[n, state, a] for a in range(1, arms)]})
    return {"attempt": receipt["attempt"], "prefix": prefix, "results": results}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--config", type=Path, default=HERE / "contest.json")
    commands = cli.add_subparsers(dest="command", required=True)
    compare = commands.add_parser("compare")
    compare.add_argument("question", choices=("A", "B", "C"))
    compare.add_argument("log", type=Path)
    compare.add_argument("--prefix", help="parse a B/C Run receipt with this diagnostic prefix")
    compare.add_argument("--case", action="append", help="restrict a receipt to its measured cases")
    compare.add_argument("--states", type=int, default=3)
    compare.add_argument("--arms", type=int, default=2)
    compare.add_argument("--check-arms", type=int, help="B arms with explicit output check rows")
    build = commands.add_parser("build-c-dispatch")
    build.set_defaults(question="C")
    build_release = commands.add_parser("build-c-release")
    build_release.set_defaults(question="C")
    generic = commands.add_parser("compose")
    generic.add_argument("body", nargs="*", type=Path)
    generic.add_argument("--fixture", required=True, type=Path)
    generic.add_argument("--output", required=True, type=Path)
    compilation = commands.add_parser("compile")
    binary = commands.add_parser("diff-sm90")
    binary.add_argument("baseline", type=Path)
    binary.add_argument("candidate", type=Path)
    compilation.add_argument("source", type=Path)
    compilation.add_argument("--arch", choices=("sm_90", "sm_90a"), default="sm_90")
    compilation.add_argument("--output", required=True, type=Path)
    compilation.add_argument("--log", required=True, type=Path)
    summary = commands.add_parser("summarize")
    summary.add_argument("log", type=Path)
    summary.add_argument("--prefix", default="H20")
    summary.add_argument("--rounds", type=int, default=7)
    summary.add_argument("--arms", type=int, default=2)
    summary.add_argument("--checks", type=int, required=True)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("question", choices=("A", "B", "C"))
    prepare.add_argument("baseline", type=Path)
    prepare.add_argument("diagnostic", type=Path)
    args = cli.parse_args()
    if args.command == "compose":
        print(compose(args.body, args.fixture, args.output), args.output.resolve())
        return
    if args.command == "diff-sm90":
        print(encode(diff_sm90(args.baseline,args.candidate)))
        return
    if args.command == "compile":
        compile_cuda(args.source, args.output, args.log, args.arch)
        return
    if args.command == "summarize":
        if args.rounds < 2 or args.arms < 2 or args.checks < 1:
            cli.error("summarize needs at least two rounds and arms and one correctness check")
        print(encode(summarize(args.log.read_text(encoding="utf-8"), args.prefix,
                               args.rounds, args.arms, args.checks)))
        return
    config = read_json(args.config)
    problem = config["problems"][args.question]
    if args.command == "build-c-release":
        print(encode(c_release_pair.build(problem["directory"])))
    elif args.command == "build-c-dispatch":
        print(encode(build_c_dispatch(problem["directory"])))
    elif args.command == "prepare":
        baseline = manifest(config, args.question, "Run", args.baseline)
        diagnostic = manifest(config, args.question, "Run", args.diagnostic)
        if baseline["sha256"] == diagnostic["sha256"]:
            raise ValueError("Diagnostic must have distinct content")
        print(encode({"baseline": baseline, "diagnostic": diagnostic,
                      "cases": problem["cases"]}))
    elif args.prefix:
        cases = args.case or problem["cases"]
        check_arms = args.arms if args.check_arms is None else args.check_arms
        if (args.question not in ("B", "C") or not re.fullmatch(r"[A-Z][A-Z0-9_]*", args.prefix)
                or not set(cases) <= set(problem["cases"]) or len(cases) != len(set(cases))
                or args.states < 1 or args.arms < 2 or not 1 <= check_arms <= args.arms):
            cli.error("invalid Run diagnostic matrix")
        print(encode(recent_receipt(args.log, args.question, args.prefix, cases,
                                    args.states, args.arms, check_arms, config["device"], problem["title"])))
    elif args.question == "B":
        print(encode(b_existing(problem["directory"], args.log)))
    else:
        log = args.log.read_text(encoding="utf-8")
        if args.question == "A":
            if log.startswith("K7_R32_DEVICE "):
                result = a_k7_fft32(log, config["device"])
            else:
                result = a_paired_cost(log) if "BOTH_" in log else a_target(log)
        else:
            parser = c_dispatch if "C_DISPATCH_DEVICE " in log else c_spine
            result = parser(log, problem["cases"], config["device"])
        print(encode(result))


if __name__ == "__main__":
    main()
