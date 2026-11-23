import {execFile} from "node:child_process";
import {appendFile} from "node:fs/promises";
import {join} from "node:path";
import {promisify} from "node:util";
import {fileURLToPath} from "node:url";
import {setTimeout as delay} from "node:timers/promises";
import {collectCandidate, fastReceiptRead, pythonCommand, submitCandidate} from "./h20_fast_submit.mjs";
import browser from "./h20_browser.js";

const exec = promisify(execFile);
const path = fileURLToPath(new URL("./h20_batch.py", import.meta.url));
const root = fileURLToPath(new URL("../..", import.meta.url));
const running = new Set();

async function command(store, args, configs) {
  const {stdout} = await exec(pythonCommand, ["-B", "-X", "utf8", path, "--store", store,
    ...configs.flatMap(config => ["--config", config]), ...args], {cwd: root, windowsHide: true});
  return JSON.parse(stdout);
}

// Short calls may resume the same durable queue. The pilot budget is stored on disk.
export async function runBatch(tab, {
  store, configs = [], sliceMs = 100_000, sourceControls, navigate = url => tab.goto(url),
  onFeedback = () => {}, preferredQuestion,
}, {
  queue = (args) => command(store, args, configs),
  submit = submitCandidate, collect = collectCandidate, sleep = delay, now = Date.now,
  preflight = (tab, job) => browser.selectProblem(tab, job, {editorWaitMs: 30000, reloadStalledEditor: false}),
  emit = async event => appendFile(join(store, "feedback.jsonl"), JSON.stringify(event) + "\n", "utf8"),
} = {}) {
  if (running.has(store)) throw Error("Another runner is active for this queue");
  running.add(store);
  const until = now() + sliceMs;
  const returned = [];
  let lastReport = now();
  try {
    const best = Object.fromEntries(Object.entries(await queue(["report"])).map(([q, row]) => [q, row.best]));
    while (now() < until) {
      const prefer = preferredQuestion && !returned.length ? ["--prefer", preferredQuestion] : [];
      const next = await queue(["tick", tab.id, ...prefer]);
      if (next.status === "stopped") break;
      if (next.status === "busy" || next.status === "waiting") {
        const wait = next.status === "busy" ? 30_000 : 2_000;
        if (now() + wait >= until) break;
        await sleep(wait);
        await emit({event: next.status, at: new Date(now()).toISOString(), wait_ms: wait});
        continue;
      }
      let result;
      if (next.status === "recover") {
        result = await collect(tab, {...next, sourceControls, originalTab: tab.id, allowDetailFallback: true,
                                     problemPageReceipt: fastReceiptRead.problemPageReceipt});
      } else if (next.status === "send") {
        const from = new URL(await tab.url());
        const to = new URL(next.url);
        if (from.origin !== to.origin) throw Error("Runner left the configured contest website");
        if (from.href !== to.href && /^\/submissions\/[a-z0-9]+$/.test(from.pathname)) {
          try {
            await navigate(to.href);
          } catch (error) {
            if (await tab.url() !== to.href) throw error;
          }
        }
        await preflight(tab, next.preview);
        result = await submit(tab, {
            ...next, ...fastReceiptRead, sourceControls, waitSeconds: 0,
            beforeArm: async () => {
              await queue(["check-open"]);
            },
          });
      } else {
        throw Error(`Unexpected queue status: ${next.status}`);
      }
      if (result.status === "busy" || result.status === "pending") {
        if (now() + 30_000 >= until) break;
        await sleep(30_000);
        await emit({event: result.status, at: new Date(now()).toISOString(), wait_ms: 30_000});
        continue;
      }
      returned.push(result);
      const snapshot = await queue(["report"]);
      const newHighs = Object.entries(snapshot).filter(([q, row]) => row.best > best[q]);
      await emit({event: "receipt", result, at: new Date(now()).toISOString(),
        new_highs: Object.fromEntries(newHighs), depth: Object.fromEntries(
          Object.entries(snapshot).map(([q, row]) => [q, row.waiting]))});
      if (newHighs.length || now() - lastReport >= 120_000) {
        await onFeedback(snapshot);
        lastReport = now();
      }
      for (const [question, score] of newHighs) best[question] = score.best;
    }
    const report = await queue(["report"]);
    await emit({event: "snapshot", at: new Date(now()).toISOString(), report});
    return {submitted: returned, report};
  } finally {
    running.delete(store);
  }
}
