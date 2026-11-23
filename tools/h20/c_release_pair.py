"""Test release-only publication, holding the V63 scan and launch geometry fixed."""

import re

from h20_eval import ROOT, digest, source_bytes

BASE_SHA = "a4df894f44cd70fd25fd251aeb605f090cbbc279976258f3fc8b1217887e7a1f"

PUBLISH = r"""
template <int Blocks, bool SingleWarp>
__device__ __forceinline__ Arrival prepare_arrival(int lane) {
    static_assert((Blocks & (Blocks - 1)) == 0);
    if (lane != 0) return {0u, false};
    const unsigned* const arrival = &arrived_blocks<Blocks, SingleWarp>;
    unsigned before;
    asm volatile("ld.relaxed.gpu.global.u32 %0, [%1];"
                 : "=r"(before) : "l"(arrival) : "memory");
    // This CTA has not arrived yet. The counter cannot finish this launch
    // until after it publishes, so its next aligned boundary is our epoch.
    return {(before | (Blocks - 1u)) + 1u, false};
}

template <int Blocks, bool SingleWarp>
__device__ __forceinline__ void release_summary() {
    unsigned* const arrival = &arrived_blocks<Blocks, SingleWarp>;
    asm volatile("red.release.gpu.global.add.u32 [%0], 1;"
                 :: "l"(arrival) : "memory");
}

"""


def replace_one(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"Expected one V63 anchor: {old}")
    return source.replace(old, new)


def release_source(base):
    signature = "template <int Blocks, bool SingleWarp>\n__device__ __forceinline__ "
    begin = base.index(signature + "Arrival signal_summaries")
    end = base.index(signature + "void wait_for_summaries", begin)
    changed = base[:begin] + PUBLISH + base[end:]
    begin = changed.index(signature + "void await_summaries")
    end = changed.index("template <int Blocks, int Threads, int Packs, bool Leader>", begin)
    changed = changed[:begin] + changed[end:]
    changed = replace_one(changed,
        "    const int start = (tile * Threads + warp * 32) * Packs + lane;",
        """    Arrival marker{0u, false};
    if constexpr (Leader) {
        if (warp == 0) marker = prepare_arrival<Blocks, false>(lane);
    }
    const int start = (tile * Threads + warp * 32) * Packs + lane;""")
    changed = replace_one(changed,
        """    Arrival marker{0u, false};
    if constexpr (Leader) {
        if (warp == 0) marker = signal_summaries<Blocks, false>(lane);
""",
        """    if constexpr (Leader) {
        if (warp == 0 && lane == 0) release_summary<Blocks, false>();
""")
    changed = replace_one(changed,
        "    const int start = tile * 32 * Packs + lane;",
        """    Arrival marker{0u, false};
    if constexpr (Leader) marker = prepare_arrival<Blocks, true>(lane);
    const int start = tile * 32 * Packs + lane;""")
    return replace_one(changed,
        "    if constexpr (Leader) await_summaries<Blocks, true>(lane);",
        """    if constexpr (Leader) {
        if (lane == 0) release_summary<Blocks, true>();
        wait_for_summaries<Blocks, true>(lane, marker);
    }""")


def build(directory):
    folder = ROOT / directory
    data = source_bytes(folder / "63_staged_leader_scan.cu")
    if digest(data) != BASE_SHA:
        raise ValueError("V63 differs from its official receipt")
    base = data.decode("utf-8")
    candidate = release_source(base)
    ticket = source_bytes(folder / "107_ordinary_ticket_screen.cu").decode("utf-8")
    start = ticket.index("#include <stdio.h>")
    stop = ticket.index('extern "C" void solution(', start)
    harness = ticket[start:stop].replace("C_TICKET_", "C_RELEASE_").replace(
        '"ticket"', '"release"')
    pattern = r"case (\d+): launched = run_cooperative<([^>]+)>\(input, output\);"
    cases = re.findall(pattern, base)
    if len(cases) != 5:
        raise ValueError("Expected five V63 cooperative routes")
    def bind(source, name):
        body = re.sub(r"(?m)^#include <[^\n]+>\n", "", source)
        body = replace_one(body, 'extern "C" void solution(', "void entry(")
        return f"namespace {name} {{\n{body}\n}}\n"

    arms = "\n".join(
        f"""        case {n}:
            if constexpr (Candidate) return round_release::run_cooperative<{args}>(input, output);
            else return round_base::run_cooperative<{args}>(input, output);"""
        for n, args in cases
    )
    screen = ("#include <cuda_runtime.h>\n#include <cooperative_groups.h>\n"
              + bind(base, "round_base") + bind(candidate, "round_release")
              + """
template <bool Candidate>
bool probe(const float* input, float* output, size_t n) {
    switch (n) {
""" + arms + """
    }
    return false;
}

template <bool Candidate>
void run(const float* input, float* output, size_t n) {
    if (!probe<Candidate>(input, output, n)) throw cudaErrorCooperativeLaunchTooLarge;
}

""" + harness + """
extern "C" void solution(const float* input, float* output, size_t n) {
    static const bool measured = (diag::measure(), true);
    static_cast<void>(measured);
    round_base::entry(input, output, n);
}
""")
    result = {}
    for stem, source in (("h20_release_scan_candidate", candidate),
                         ("h20_release_scan_pair", screen)):
        path = folder / (stem + ".cu")
        content = source.encode("utf-8")
        if path.exists():
            if path.read_bytes() != content:
                raise ValueError(f"Existing output has a different identity: {path}")
        else:
            with path.open("xb") as stream:
                stream.write(content)
        result[stem] = {"source": str(path), "sha256": digest(content)}
    return result
