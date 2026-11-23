"""Shared CUDA pair assembly, compilation, and timing validation."""

from collections import defaultdict
from math import isfinite
import os
from pathlib import Path
import re
from hashlib import sha256
import shutil
from statistics import median
import subprocess

from h20_eval import digest, source_bytes


def sm90_instructions(dump):
    if re.findall(r"code for sm_(\d+)", dump) != ["90"]:
        raise ValueError("Expected a single sm_90 code image")
    functions = {}
    for name,body in re.findall(r"Function : (\S+)(.*?)(?=Function :|\Z)",dump,re.S):
        words = re.findall(r"/\* (0x[\da-fA-F]{16}) \*/",body)
        instructions = re.findall(r"^\s*/\*[\da-fA-F]+\*/",body,re.M)
        if not instructions or len(words)!=2*len(instructions) or name in functions:
            raise ValueError(f"Missing, partial or duplicate SASS function: {name}")
        code = b"".join(int(word,16).to_bytes(8,"little") for word in words)
        functions[name] = sha256(code).hexdigest()
    if not functions:
        raise ValueError("No SASS functions found")
    return functions


def diff_sm90(baseline, candidate):
    tool = shutil.which("cuobjdump")
    if tool is None:
        raise FileNotFoundError("cuobjdump is required to compare GPU instructions")
    left,right = [sm90_instructions(subprocess.check_output(
        [tool,"--dump-sass",str(path)],text=True,encoding="utf-8"))
        for path in (baseline,candidate)]
    common = left.keys() & right.keys()
    return {"unchanged":sorted(k for k in common if left[k]==right[k]),
            "changed":sorted(k for k in common if left[k]!=right[k]),
            "added":sorted(right.keys()-left.keys()),"removed":sorted(left.keys()-right.keys())}


def source_text(path):
    text = source_bytes(path).decode("utf-8")
    if "\ufeff" in text or "\x00" in text:
        raise ValueError(f"Unexpected BOM or NUL in {path}")
    return text


def summarize(log, prefix, rounds, arms, expected_checks):
    groups = defaultdict(dict)
    checks = set()
    closed = set()
    check_count = 0
    for line in log.splitlines():
        if re.search(r"\b" + re.escape(prefix) + r"_(ERROR|FAILED)\b", line):
            raise ValueError(f"Diagnostic reported failure: {line}")
        event = re.search(r"\b" + re.escape(prefix) + r"_(PAIR_COMPLETE|PAIR|CHECK)\b(.*)", line)
        if not event:
            continue
        kind, data = event.groups()
        fields = dict(re.findall(r"(\w+)=(\S+)", data))
        case = fields.pop("case", fields.pop("n", None))
        if not case:
            raise ValueError(f"Case identifier missing: {line}")
        if kind == "CHECK":
            failure = fields.get("failure", fields.get("failures"))
            if failure is None or int(failure) != 0:
                raise ValueError(f"Correctness check failed: {line}")
            identity = case, tuple(sorted((key, value) for key, value in fields.items()
                                           if key not in ("failure", "failures", "max_abs")))
            if identity in checks:
                raise ValueError(f"Duplicate correctness check: {line}")
            checks.add(identity)
            check_count += 1
        elif kind == "PAIR_COMPLETE":
            if case in closed:
                raise ValueError(f"Duplicate completion marker: {line}")
            closed.add(case)
        else:
            index = int(fields["rep"]), int(fields["mode"])
            milliseconds = float(fields["ms"])
            if index in groups[case] or not isfinite(milliseconds) or milliseconds <= 0:
                raise ValueError(f"Duplicate or invalid timing: {line}")
            groups[case][index] = milliseconds
    if not groups or set(groups) != closed or check_count < expected_checks:
        raise ValueError("Missing case timings, completion markers or correctness checks")
    checked_modes = {(case, dict(fields).get("mode")) for case, fields in checks}
    if any((case, str(mode)) not in checked_modes for case in groups for mode in range(1, arms)):
        raise ValueError("A timed candidate is missing correctness checks")
    expected = {(rep, mode) for rep in range(rounds) for mode in range(arms)}
    result = {}
    for case, values in groups.items():
        if set(values) != expected:
            raise ValueError(f"{case}: unexpected repetitions or routes")
        result[case] = {
            str(mode): {
                "ms": [values[rep, mode] for rep in range(rounds)],
                "median_ms": median(values[rep, mode] for rep in range(rounds)),
                "saved_us_paired_median": median(
                    (values[rep, 0] - values[rep, mode])*1000 for rep in range(rounds)),
                "faster_pairs": sum(values[rep, 0] > values[rep, mode] for rep in range(rounds)),
            }
            for mode in range(arms)
        }
    return {"checks": check_count, "cases": result}


def compose(bodies, fixture, output):
    chunks = [source_text(item) for item in bodies]
    adapter = source_text(fixture)
    if any(re.search(r'(?m)^\s*#\s*include\s+"', chunk) for chunk in (*chunks, adapter)):
        raise ValueError("Flatten quoted local includes with the problem's generator before composing")
    chunks += [source_text(Path(__file__).with_name("pair_cuda.cuh")), adapter]
    result = "\n\n".join(chunk.rstrip("\n") for chunk in chunks) + "\n"
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(result)
    return digest(result.encode("utf-8"))


def compile_cuda(source, output, log, architecture):
    env = dict(os.environ)
    if os.name == "nt":
        from setuptools._distutils._msvccompiler import _get_vc_env
        env.update({key.upper(): value for key, value in _get_vc_env("x86_amd64").items()})
    nvcc = shutil.which("nvcc", path=env["PATH"])
    if nvcc is None:
        raise FileNotFoundError("nvcc not found in the CUDA toolchain environment")
    if output.exists() or log.exists():
        raise FileExistsError("Use fresh output and log paths for this compile")
    source = source.resolve(strict=True)
    result = subprocess.run(
        [nvcc, str(source), "-cubin", "-O3", "-std=c++17", f"-arch={architecture}",
         "-allow-unsupported-compiler", "-Xptxas=-v", "-o", str(output.resolve())],
        env=env, capture_output=True,
    )
    with log.open("xb") as stream:
        stream.write(result.stdout)
        stream.write(result.stderr)
    result.check_returncode()
    print(f"{architecture} exit=0 sha256={digest(source_bytes(source))} resources={log.resolve()}")
