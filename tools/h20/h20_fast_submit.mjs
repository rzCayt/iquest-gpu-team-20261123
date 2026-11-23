import {execFile} from "node:child_process";
import {promisify} from "node:util";
import {fileURLToPath} from "node:url";
import {setTimeout as delay} from "node:timers/promises";
import {platform} from "node:os";
import {createHash} from "node:crypto";
import {readFile} from "node:fs/promises";
import {resolve} from "node:path";
const {default: browser} = await import(new URL("./h20_browser.js?problem-console-snapshot-v2", import.meta.url).href);

const exec = promisify(execFile);
const root = fileURLToPath(new URL("../..", import.meta.url));
const ledgerScript = fileURLToPath(new URL("./h20_eval.py", import.meta.url));
const host = typeof process === "undefined" ? platform() : process.platform;
const pythonOverride = typeof process === "undefined" ? undefined : process.env.H20_PYTHON;
export const pythonCommand = pythonOverride || (host === "win32" ? "python" : "python3");
export const fastReceiptRead = Object.freeze({
  firstReadMs: 9_000,
  pendingReadDelays: Object.freeze([2_500, 4_000]),
  problemPageReceipt: true,
});

async function ledger(config, ...args) {
  const {stdout} = await exec(pythonCommand, ["-B", "-X", "utf8", ledgerScript, "--config", config,
    ...args], {cwd: root, windowsHide: true});
  return JSON.parse(stdout);
}

function newReceiptUrl(address, manifest, previousIds) {
  if (!address) return null;
  const site = new URL(manifest.url);
  const url = new URL(address, site);
  const match = /^\/submissions\/([a-z0-9]+)$/.exec(url.pathname);
  if (url.origin !== site.origin || url.search || url.hash || !match ||
      previousIds.includes(match[1])) return null;
  return url.href;
}

export function nativeSourceControls(nativeTab) {
  const modifier = host === "darwin" ? "super" : "ctrl";
  const state = () => nativeTab.getAXState({emit: false, disableDiffing: true});
  const editor = /^\s*(\d+) editor \(settable\) (?:Description: )?Editor content;Press Alt\+F1[^\n]*$/gm;
  const index = (snapshot, pattern) => {
    const matches = [...snapshot.matchAll(pattern)];
    if (matches.length !== 1) throw Error("Native H20 editor or action is missing or ambiguous");
    return Number(matches[0][1]);
  };
  const verifyTab = tab => {
    if (tab.id !== nativeTab.id) throw Error("Native input is bound to a different H20 tab");
  };
  async function copySource(tab) {
    verifyTab(tab);
    const target = index(await state(), editor);
    await tab.clipboard.writeText("H20 native editor readback pending");
    await nativeTab.pressKey(target, `${modifier}+a`);
    await nativeTab.pressKey(null, `${modifier}+c`);
    return (await tab.clipboard.readText()).replace(/\r\n?/g, "\n");
  }
  async function verifySource(tab, packet) {
    if (await copySource(tab) !== packet.source) throw Error("Native editor differs from the frozen packet");
  }
  return {
    copySource,
    async saveLinkedSubmission(tab, packet, address) {
      verifyTab(tab);
      if (await tab.url() !== address) return undefined;
      return browser.saveNativeLinkedSubmission(await state(), packet, address);
    },
    async stage(tab, packet) {
      verifyTab(tab);
      await browser.checkPage(tab, packet.manifest);
      await nativeTab.pressKey(index(await state(), editor), `${modifier}+a`);
      await nativeTab.paste(null, packet.source);
      await verifySource(tab, packet);
    },
    async sendOnce(tab, packet, armed) {
      verifyTab(tab);
      const {action} = packet.manifest;
      if (armed.kind !== "armed" || armed.attempt !== packet.manifest.attempt || packet.clicked ||
          !["Run", "Submit"].includes(action)) throw Error("Native H20 evaluation is not currently armed");
      await browser.checkPage(tab, packet.manifest);
      await verifySource(tab, packet);
      const target = index(await state(), new RegExp(`^\\s*(\\d+) button ${action}\\s*$`, "gm"));
      if (action === "Run") packet.runBefore = await browser.terminalPanel(tab);
      packet.clicked = true;
      await nativeTab.click(target);
    },
  };
}

const clickedTabs = new Map();
// One live Run per account. Keep only the object that actually traversed sendOnce.
const pendingRuns = new Map();

export async function collectRunCandidate(tab, attempt, options) {
  const run = pendingRuns.get(attempt);
  if (!run || run.tab !== tab) throw Error("Run collection requires its original tab and live click");
  const result = await browser.saveRun(tab, run.packet, options);
  if (result?.status === "busy_rejected") {
    await run.runLedger(run.config, "reject-busy", attempt, "--reason", result.reason);
  }
  if (result) pendingRuns.delete(attempt);
  return result;
}

async function visibleReceiptLinks(tab, manifest, previousIds) {
  const links = await tab.playwright.getByRole("link", {name: "View submission", exact: true}).all();
  const urls = new Set();
  for (const link of links) {
    if (!await link.isVisible()) continue;
    const href = newReceiptUrl(await link.getAttribute("href"), manifest, previousIds);
    if (href) urls.add(href);
  }
  return urls;
}

async function collect(tab, config, packet, previousIds, runLedger, sourceControls, problemPageReceipt,
                       allowDetailFallback = false) {
  const {manifest} = packet;
  let url = manifest.receipt_url, snapshot;
  if (!url && clickedTabs.get(manifest.attempt)?.tab === (tab.id ?? tab)) {
    const current = await tab.url();
    if (!problemPageReceipt) url = newReceiptUrl(current, manifest, previousIds);
    if (!url && current === manifest.url) {
      if (problemPageReceipt) {
        snapshot = await tab.playwright.domSnapshot();
        url = newReceiptUrl(browser.problemReceiptHref(snapshot), manifest, previousIds);
      } else {
        const urls = await visibleReceiptLinks(tab, manifest, previousIds);
        if (urls.size > 1) throw Error("Multiple new submission links; inspect the current attempt");
        [url] = urls;
      }
    }
    if (url && !problemPageReceipt) await runLedger(config, "bind-receipt", manifest.attempt, url);
  }
  if (url) {
    let saved;
    if (problemPageReceipt) saved = (await browser.saveProblemSubmission(tab, packet, url, snapshot)) ?? null;
    if (saved === null && allowDetailFallback && manifest.receipt_url === url) {
      console.info("Continuing the already-bound H20 receipt in its detail view");
      saved = undefined;
    }
    if (saved === undefined) saved = await sourceControls?.saveLinkedSubmission?.(tab, packet, url);
    if (saved === undefined) saved = await browser.saveLinkedSubmission(tab, packet, url);
    if (saved) {
      const binding = problemPageReceipt && !manifest.receipt_url ? ["--bind-problem-receipt", url] : [];
      const archived = await runLedger(config, "finish", manifest.attempt, saved.receipt, ...binding);
      clickedTabs.delete(manifest.attempt);
      const {receipt} = archived;
      return {attempt: packet.manifest.attempt, url, status: receipt.status,
              score: receipt.score, total_us: receipt.total_us, cases: receipt.cases,
              ...(receipt.receipt_view ? {receipt_view: receipt.receipt_view} : {})};
    }
    if (problemPageReceipt && !manifest.receipt_url) await runLedger(config, "bind-receipt", manifest.attempt, url);
  }
  return {attempt: packet.manifest.attempt, status: "pending", url: url ?? null};
}

async function startCandidate(tab, {
  config, question, source, action, language, repeat, waitSeconds = 20, readyMarker,
  archivedIds, sourceControls, beforeArm, firstReadMs = 10_000, pendingReadDelays = [],
  problemPageReceipt = false, prestageSource = false,
}, {runLedger = ledger, wait = delay} = {}) {
  if (archivedIds !== undefined && (!Array.isArray(archivedIds) ||
      archivedIds.some(id => typeof id !== "string" || !/^[a-z0-9]+$/.test(id)))) {
    throw Error("Invalid archived submission IDs");
  }
  if (sourceControls && (typeof sourceControls.stage !== "function" ||
      typeof sourceControls.sendOnce !== "function")) {
    throw Error("Both native source controls are required");
  }
  const args = [question, action, source];
  if (language) args.push("--language", language);
  if (repeat) args.push("--repeat", repeat);
  let staged;
  if (prestageSource) {
    if (action === "Submit" && !problemPageReceipt) throw Error("Preloading requires same-page Submit receipts");
    const active = await runLedger(config, "status");
    if (active) return {status: "busy", activeAttempt: active.attempt};
    staged = await runLedger(config, "prepare", ...args);
    const text = (await readFile(resolve(root, staged.source), "utf8")).replace(/\r\n?/g, "\n");
    if (createHash("sha256").update(text).digest("hex") !== staged.sha256) {
      throw Error("Source changed during H20 preloading");
    }
    if (await tab.url() !== staged.url) throw Error("Preloaded problem differs from the H20 preparation");
    const draft = {manifest: staged, source: text};
    try {
      await (sourceControls ?? browser).stage(tab, draft, readyMarker);
    } catch (error) {
      if (sourceControls || error.message !== "Editor source differs from the frozen packet" ||
          await tab.url() !== staged.url) throw error;
      const blocking = await runLedger(config, "status");
      if (blocking) return {status: "busy", activeAttempt: blocking.attempt};
      console.info("Refreshing the verified H20 problem after stale editor readback, before reserving");
      await tab.reload();
      await browser.selectProblem(tab, staged, {reloadStalledEditor: false});
      await browser.stage(tab, draft, readyMarker);
    }
  }
  const reservation = await runLedger(config, "reserve", ...args, "--wait-seconds", String(waitSeconds),
                                      "--lease-seconds", "20", "--busy-result");
  if (reservation.kind === "slot_busy") {
    return {status: "busy", activeAttempt: reservation.active_attempt};
  }
  const {manifest} = reservation;
  let arming = false;
  let packet;
  let previousIds = [];
  try {
    packet = await browser.readPacket(manifest);
    if (staged) {
      if (await tab.url() !== manifest.url) throw Error("Preloaded problem differs from the H20 reservation");
      if (manifest.sha256 !== staged.sha256) throw Error("Reserved source differs from the preloaded source");
    } else {
      await browser.selectProblem(tab, manifest);
    }
    if (action === "Submit") {
      previousIds = archivedIds === undefined && !problemPageReceipt
        ? await browser.problemSubmissionIds(tab, manifest) : [...new Set(archivedIds)];
      if (problemPageReceipt) previousIds = [...new Set([...previousIds, ...(reservation.known_receipt_ids ?? [])])];
      const staleLinks = await visibleReceiptLinks(tab, manifest, previousIds);
      previousIds.push(...Array.from(staleLinks, url => new URL(url).pathname.split("/").at(-1)));
    }
    if (!staged) await (sourceControls ?? browser).stage(tab, packet, readyMarker);
    if (beforeArm) await beforeArm(manifest);
    arming = true;
    const armed = await runLedger(config, "arm", manifest.attempt,
                                  ...previousIds.flatMap(id => ["--previous-id", id]));
    if (armed.kind !== "armed" || armed.attempt !== manifest.attempt) {
      throw Error("H20 arm receipt differs from the reserved candidate");
    }
    await (sourceControls ?? browser).sendOnce(tab, packet, armed);
    if (action === "Run") {
      for (const [old, run] of pendingRuns) {
        if (run.packet.manifest.account === manifest.account) pendingRuns.delete(old);
      }
      pendingRuns.set(manifest.attempt, {tab, packet, config, runLedger});
      return {attempt: manifest.attempt, status: "pending",
              saveResult: options => collectRunCandidate(tab, manifest.attempt, options)};
    }
    clickedTabs.set(manifest.attempt, {tab: tab.id ?? tab, problemPageReceipt});
  } catch (error) {
    if (!arming) {
      try {
        await runLedger(config, "release", manifest.attempt);
      } catch (releaseError) {
        console.error("Unable to release the reserved H20 slot:", releaseError);
      }
    }
    throw error;
  }
  if (problemPageReceipt) {
    const timeoutMs = pendingReadDelays.reduce((total, increment) => total + increment, firstReadMs);
    await browser.waitForNewProblemReceipt(tab, manifest, previousIds, timeoutMs);
    return collect(tab, config, packet, previousIds, runLedger, sourceControls, problemPageReceipt);
  }
  let result;
  for (const readDelay of [firstReadMs, ...pendingReadDelays]) {
    await wait(readDelay);
    result = await collect(tab, config, packet, previousIds, runLedger, sourceControls, problemPageReceipt);
    if (result.status !== "pending") return result;
  }
  return result;
}

// The caller supplies an existing competition tab and a validated source file.
export function submitCandidate(tab, options, dependencies) {
  return startCandidate(tab, {...options, action: "Submit"}, dependencies);
}

export function runCandidate(tab, options, dependencies) {
  return startCandidate(tab, {...options, action: "Run"}, dependencies);
}

export async function collectCandidate(tab, {config, attempt, sourceControls, originalTab, problemPageReceipt,
                                             allowDetailFallback},
                                       {runLedger = ledger} = {}) {
  const manifest = await runLedger(config, "status");
  if (manifest?.attempt !== attempt || manifest.action !== "Submit" || manifest.phase !== "armed") {
    throw Error("Attempt is not the active armed Submit");
  }
  const packet = await browser.readPacket(manifest);
  const stayOnProblem = problemPageReceipt ?? clickedTabs.get(attempt)?.problemPageReceipt ?? false;
  if (originalTab !== undefined) {
    if (originalTab !== tab.id) throw Error("Recovery requires the recorded contest tab");
    clickedTabs.set(attempt, {tab: tab.id, problemPageReceipt: stayOnProblem});
  }
  return collect(tab, config, packet, manifest.previous_ids, runLedger, sourceControls, stayOnProblem, allowDetailFallback);
}
