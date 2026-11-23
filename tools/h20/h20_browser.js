// The caller supplies the existing Chrome browser Tab API object.
import {readFile, writeFile} from "node:fs/promises";
import {createHash} from "node:crypto";
import {dirname, join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {platform} from "node:os";

export default (function h20Browser() {
  const editorName = "Editor content;Press Alt+F1 for Accessibility Options.";
  const host = typeof process === "undefined" ? platform() : process.platform;
  const modifier = host === "darwin" ? "Meta" : "Control";
  const normalize = (value) => value.replace(/\r\n?/g, "\n");
  const editor = (tab) => tab.playwright.getByRole("textbox", {name: editorName, exact: true});
  const button = (tab, name) => tab.playwright.getByRole("button", {name, exact: true});

  async function verifyNavigation(tab, expected, move) {
    try {
      await move();
    } catch (error) {
      const timedOut = /Timed out (?:waiting for (?:tab|URL)|after \d+ms waiting for CDP command Page\.navigate)/i
        .test(String(error.message));
      if (!timedOut) throw error;
      if (await tab.url() === expected) return;
      try {
        await tab.playwright.waitForURL(expected, {timeoutMs: 3000});
      } catch {
        if (await tab.url() !== expected) throw error;
      }
    }
  }

  async function findProblem(browser, job, tabId) {
    const contest = new URL(job.url);
    const prefix = contest.pathname.slice(0, contest.pathname.lastIndexOf("/") + 1);
    const eligible = (tab) => {
      if (tabId && tab.id !== tabId) return false;
      if (!tab.url?.startsWith(contest.origin + prefix)) return false;
      return /^[a-z0-9-]+$/.test(tab.url.slice((contest.origin + prefix).length));
    };
    const exact = (tabs) => {
      const matches = tabs.filter(eligible);
      const same = matches.filter(tab => tab.url === job.url);
      return same.length ? same : matches;
    };
    const local = (await browser.tabs.list()).filter(eligible);
    const users = (await browser.user.openTabs()).filter(eligible);
    const owned = new Map(local.map(tab => [tab.id, tab]));
    const matches = exact([...new Map([...users, ...local].map(tab => [tab.id, tab])).values()]);
    if (matches.length !== 1) {
      throw Error(`Select one existing Chrome contest tab for ${job.question}; found ${matches.length}`);
    }
    const match = matches[0];
    const tab = owned.has(match.id) ? await browser.tabs.get(match.id) : await browser.user.claimTab(match);
    await selectProblem(tab, job);
    return tab;
  }

  async function navigateToProblem(tab, job) {
    const currentUrl = await tab.url();
    if (currentUrl !== job.url) {
      const current = new URL(currentUrl);
      const target = new URL(job.url);
      const fromReceipt = current.origin === target.origin && /^\/submissions\/[a-z0-9]+$/.test(current.pathname);
      const scope = fromReceipt
        ? tab.playwright.getByRole("heading", {name: job.title, level: 1, exact: true})
        : tab.playwright.getByRole("navigation", {name: "Contest tasks", exact: true});
      const link = scope.getByRole("link", {name: fromReceipt ? job.title : job.question, exact: true});
      await link.waitFor({state: "visible", timeoutMs: 10000});
      if (await link.count() !== 1 || await link.getAttribute("href") !== target.pathname) {
        throw Error("Contest navigation does not match the requested problem");
      }
      await verifyNavigation(tab, job.url, async () => {
        await link.click();
        if (await tab.url() !== job.url) {
          await tab.playwright.waitForURL(job.url, {timeoutMs: 10000});
        }
      });
    }
  }

  async function selectProblem(tab, job, {editorWaitMs = 10000, reloadStalledEditor = true} = {}) {
    await navigateToProblem(tab, job);
    try {
      await editor(tab).waitFor({state: "visible", timeoutMs: editorWaitMs});
    } catch (error) {
      if (!reloadStalledEditor || !/selector deadline exceeded|timed out/i.test(String(error.message)) ||
          await tab.url() !== job.url ||
          !await tab.playwright.getByText("Loading editor...", {exact: true}).isVisible()) throw error;
      console.info("Reloading the verified problem after the editor stalled");
      await tab.reload();
      await tab.playwright.waitForURL(job.url, {timeoutMs: 10000});
      await editor(tab).waitFor({state: "visible", timeoutMs: 10000});
    }
    const ready = {state: "visible", timeoutMs: 10000};
    await Promise.all([
      tab.playwright.getByRole("heading", {name: job.title, level: 1, exact: true}).waitFor(ready),
      button(tab, job.account).waitFor(ready),
      button(tab, "NVIDIA " + job.device).waitFor(ready),
      button(tab, job.language).waitFor(ready),
      button(tab, job.action).waitFor(ready),
    ]);
    await checkPage(tab, job);
  }

  async function readLeaderboard(tab, job) {
    await navigateToProblem(tab, job);
    if (await tab.url() !== job.url) throw Error("Leaderboard problem URL differs from the manifest");
    const ready = {state: "visible", timeoutMs: 10000};
    const title = tab.playwright.getByRole("heading", {name: job.title, level: 1, exact: true});
    const account = button(tab, job.account);
    const board = button(tab, "Leaderboard");
    for (const control of [title, account, board]) {
      await control.waitFor(ready);
      if (await control.count() !== 1) throw Error("Missing or ambiguous leaderboard controls");
    }
    await board.click();
    const back = tab.playwright.getByRole("link", {name: "Open problem", exact: true});
    await back.waitFor(ready);
    if (await back.count() !== 1 || await back.getAttribute("href") !== new URL(job.url).pathname) {
      throw Error("Leaderboard belongs to a different problem");
    }
    try {
      await tab.playwright.getByRole("row", {name: /^1 @/}).waitFor(ready);
      const rows = [];
      const snapshot = await tab.playwright.domSnapshot();
      const ranked = /^\s*- row "(\d+) @([^\s"]+) ([\d.]+) pts·([\d.]+) ([μµ]s|ms|ns|s) ([^"\n]+)":/gm;
      const scale = {"μs": 1, "µs": 1, ms: 1000, ns: 0.001, s: 1_000_000};
      for (const [, rank, user, points, value, unit, submitted] of snapshot.matchAll(ranked)) {
        rows.push({rank: Number(rank), user, points: Number(points), time_us: Number(value) * scale[unit], submitted});
      }
      const leader = rows.find(row => row.rank === 1);
      if (!leader) throw Error("Leaderboard has no visible first-place entry");
      return {captured_at: new Date().toISOString(), question: job.question, leader,
              top10: rows.filter(row => row.rank <= 10),
              ours: rows.find(row => row.user === job.account) ?? null};
    } finally {
      await verifyNavigation(tab, job.url, async () => {
        await back.click();
        if (await tab.url() !== job.url) await tab.playwright.waitForURL(job.url, {timeoutMs: 10000});
      });
    }
  }

  async function checkPage(tab, job, requireReady = true) {
    if (await tab.url() !== job.url) throw Error("H20 evaluation URL differs from the manifest");
    const heading = tab.playwright.getByRole("heading", {name: job.title, level: 1, exact: true});
    const checks = [heading, button(tab, job.account), button(tab, "NVIDIA " + job.device),
                    button(tab, job.language), button(tab, job.action), editor(tab)];
    const present = await Promise.all(checks.map(async control =>
      await control.count() === 1 && await control.isVisible()));
    if (!present.every(Boolean)) {
      throw Error("H20 evaluation fields are missing or ambiguous");
    }
    if (requireReady && !await button(tab, job.action).isEnabled()) {
      throw Error("H20 evaluation is unavailable or already in progress");
    }
  }

  // The observer checks the shared account and visible portal state. This
  // helper can wait for a slot but cannot click or reconcile a previous click.
  async function waitForEvaluationSlot(observe, {deadline = Infinity, now = Date.now, sleep = delay} = {}) {
    if (deadline !== Infinity && !Number.isFinite(deadline)) throw Error("Invalid evaluation deadline");
    const pollMs = 30_000;
    while (now() < deadline) {
      const state = await observe();
      if (now() >= deadline) return "deadline";
      if (state === "idle" || state === "unconfirmed") return state;
      if (state !== "busy") throw Error("Unknown H20 evaluation slot state");
      if (now() + pollMs >= deadline) return "deadline";
      await sleep(pollMs);
    }
    return "deadline";
  }

  async function checkSource(tab, source, settlePaste = false) {
    const input = editor(tab);
    for (let check = 0; check < (settlePaste ? 2 : 1); check++) {
      await tab.clipboard.writeText("H20 editor readback pending");
      await input.press(`${modifier}+a`);
      await input.press(`${modifier}+c`);
      const actual = await tab.clipboard.readText();
      if (normalize(actual) === source) return;
      if (settlePaste) await tab.playwright.locator(".monaco-editor").innerText({timeoutMs: 5000});
    }
    throw Error("Editor source differs from the frozen packet");
  }

  async function stage(tab, packet, readyMarker) {
    const {manifest, source} = packet;
    if (readyMarker && !source.includes(readyMarker)) {
      throw Error("Paste marker is absent from the frozen source");
    }
    await checkPage(tab, manifest);
    const input = editor(tab);
    await tab.clipboard.writeText(source);
    await input.press(`${modifier}+a`);
    await input.press(`${modifier}+v`);
    if (readyMarker) {
      await tab.playwright.locator(".monaco-editor")
        .getByText(readyMarker, {exact: true}).waitFor({state: "visible", timeoutMs: 6000});
    }
    // Browser keystrokes can finish before Monaco has committed the paste.
    // Re-read the editor before retrying the copy; the paste itself occurs once.
    await tab.playwright.locator(".monaco-editor").innerText({timeoutMs: 5000});
    await checkSource(tab, source, true);
    await checkPage(tab, manifest);
    return {attempt: manifest.attempt, sourceConfirmed: true, url: manifest.url};
  }

  async function sendOnce(tab, packet, armed) {
    const {manifest, source} = packet;
    const recovering = armed.kind === "retry_run" && manifest.action === "Run";
    if (armed.attempt !== manifest.attempt ||
        (!recovering && (armed.kind !== "armed" || packet.clicked)) ||
        (recovering && packet.retried)) {
      throw Error("H20 attempt has no matching unused armed ledger entry");
    }
    await checkPage(tab, manifest);
    await checkSource(tab, source);
    await checkPage(tab, manifest);
    if (manifest.action === "Run") {
      packet.runBefore = await terminalPanel(tab);
    }
    // Set this before the click. Any transport exception now requires reconciliation.
    packet.clicked = true;
    if (recovering) {
      packet.retried = true;
      await button(tab, manifest.action).press("Enter");
    } else {
      await button(tab, manifest.action).click();
    }
    return {attempt: manifest.attempt, clicked: true};
  }

  async function readPacket(manifest) {
    const data = await readFile(manifest.packet_file);
    if (createHash("sha256").update(data).digest("hex") !== manifest.sha256) {
      throw Error("Frozen TXT differs from the manifest");
    }
    return {manifest, source: new TextDecoder("utf-8", {fatal: true}).decode(data)};
  }

  async function terminalPanel(tab) {
    for (const outcome of ["Passed", "Failed", "Wrong Answer", "Compile Error",
      "Runtime Error", "Time Limit Exceeded", "Memory Limit Exceeded", "Evaluation Error",
      "System Error", "Cancelled", "Error"]) {
      const panel = tab.playwright.getByRole("tabpanel", {
        name: "Sample run " + outcome, exact: true,
      });
      if (await panel.count() === 1 && await panel.isVisible()) {
        const raw = await panel.innerText({timeoutMs: 5000});
        if (!raw.trim()) throw Error("Run result panel has no evidence");
        return {status: "Sample Run " + outcome, raw};
      }
    }
    return null;
  }

  async function readRun(tab, packet) {
    const job = packet.manifest;
    if (job.action !== "Run" || !packet.clicked) {
      throw Error("Run result requires a click from this session");
    }
    if (await tab.url() !== job.url) throw Error("H20 evaluation URL differs from the manifest");
    const panel = await terminalPanel(tab);
    if (!panel) {
      const snapshot = await tab.playwright.domSnapshot();
      if (/tab "Sample run (Queued|Running|Compiling)/.test(snapshot)) {
        packet.runProgressObserved = true;
      }
      return null;
    }
    if (!packet.runProgressObserved && panel.raw === packet.runBefore?.raw) return null;
    await checkPage(tab, job, false);
    const keys = ["url", "title", "account", "device", "language", "action", "attempt"];
    return {
      ...Object.fromEntries(keys.map(key => [key, job[key]])),
      source_sha256: job.sha256, ...panel,
    };
  }

  async function saveRun(tab, packet, {prefix, output, first, last} = {}) {
    const receipt = await readRun(tab, packet);
    if (!receipt) return null;
    const concurrencyMessage = "This contestant account has reached its evaluation concurrency limit. Wait for a Run, Submit or rejudge to finish.";
    if (receipt.status === "Sample Run Error" && receipt.raw.includes(concurrencyMessage)) {
      return {status: "busy_rejected", reason: "EVALUATION_IN_PROGRESS (visible Sample run Error): " + concurrencyMessage};
    }
    if (prefix && receipt.status === "Sample Run Passed") {
      if (!/^[A-Z][A-Z0-9_]+$/.test(prefix)) throw Error("Invalid diagnostic prefix");
      const start = receipt.raw.indexOf(first || prefix + "_DEVICE ");
      const endMarker = last || prefix + "_COMPLETE";
      const finish = receipt.raw.indexOf(endMarker, start);
      if (start < 0 || finish < start) throw Error("Current diagnostic output is incomplete");
      const log = receipt.raw.slice(start, finish + endMarker.length)
        .replace(new RegExp("\\s+(?=" + prefix + "_)", "g"), "\n");
      await writeFile(output, log + "\n", {encoding: "utf8", flag: "wx"});
    }
    const input = join(dirname(packet.manifest.packet_file), receipt.attempt + ".input.json");
    await writeFile(input, JSON.stringify(receipt, null, 2) + "\n", {encoding: "utf8", flag: "wx"});
    return {status: receipt.status, receipt: input, diagnostic: output};
  }

  async function problemSubmissionIds(tab, job) {
    await checkPage(tab, job, false);
    await button(tab, "My submissions").click();
    try {
      const heading = tab.playwright.getByRole("heading", {
        name: "My submissions", level: 2, exact: true,
      });
      await heading.waitFor({state: "visible", timeoutMs: 5000});
      const snap = await tab.playwright.domSnapshot();
      if (/Fetching submissions|Loading submissions/i.test(snap)) {
        throw Error("Submission list did not load");
      }
      return [...new Set(Array.from(snap.matchAll(/\/submissions\/([a-z0-9]+)/g), x => x[1]))];
    } finally {
      const back = button(tab, "Back to problem");
      if (await back.count() === 1 && await back.isVisible()) await back.click();
    }
  }

  function microseconds(value) {
    const match = /^(\d+(?:\.\d+)?) (ns|[μµu]s|ms|s)$/.exec(value ?? "");
    if (!match) throw Error(`Invalid GPU timing: ${value}`);
    return Number(match[1]) * ({ns: 0.001, ms: 1000, s: 1000000}[match[2]] ?? 1);
  }


  function submissionConsole(raw) {
    const lines = raw.split("\n");
    const panels = lines.flatMap((line, index) => {
      const match = /^(\s*)- tabpanel "Submission ([^"]+)":$/.exec(line);
      return match ? [{index, indent: match[1].length, status: match[2]}] : [];
    });
    if (!panels.length) return null;
    if (panels.length !== 1) throw Error("Multiple visible submission consoles");
    const {index, indent, status} = panels[0];
    let end = index + 1;
    while (end < lines.length && /^\s*- /.test(lines[end]) && lines[end].search(/\S/) > indent) ++end;
    const panel = lines.slice(index, end);
    const fields = panel.map(line => line.trim());
    const link = fields.indexOf('- link "View submission":');
    const href = link >= 0 && fields[link + 1]?.startsWith("- /url: ")
      ? fields[link + 1].slice(8) : null;
    return {status, panel, fields, href};
  }

  function problemReceiptHref(raw) {
    return submissionConsole(raw)?.href ?? null;
  }

  function readProblemSubmission(raw, packet, address) {
    const {manifest} = packet;
    const site = new URL(manifest.url);
    const receipt = new URL(address);
    if (manifest.action !== "Submit" || receipt.origin !== site.origin ||
        !/^\/submissions\/[a-z0-9]+$/.test(receipt.pathname) || receipt.search || receipt.hash) {
      throw Error("Expected this contest's official submission URL");
    }
    const console = submissionConsole(raw);
    if (!console?.href || new URL(console.href, site).href !== receipt.href) return null;
    const {panel, fields, status} = console;
    if (!/^(Accepted|Wrong Answer|Runtime Error|Compile Error|Time Limit Exceeded|Memory Limit Exceeded|Evaluation Error|System Error|Cancelled)$/.test(status)) {
      return null;
    }
    if (!fields.includes(`- paragraph: ${status}`)) throw Error("Submission console status differs from its result");
    const evidence = Object.fromEntries(
      ["url", "title", "account", "device", "language", "action"].map(key => [key, manifest[key]])
    );
    Object.assign(evidence, {receipt_url: receipt.href, raw: panel.join("\n"), status,
      attempt: manifest.attempt, source_sha256: manifest.sha256,
      source_verification: "editor_and_receipt_link", receipt_view: "problem_console"});
    if (status === "Accepted") {
      const value = label => {
        const i = fields.indexOf(`- paragraph: ${label}`);
        return i < 0 ? undefined : /^- paragraph: (.+)$/.exec(fields[i + 1] ?? "")?.[1].replace(/^"|"$/g, "");
      };
      const cases = fields.flatMap(line => {
        const time = /^- cell "(\d+(?:\.\d+)? (?:ns|[μµu]s|ms|s))"$/.exec(line);
        return time ? [microseconds(time[1])] : [];
      });
      const points = value("Contest points");
      const total = value("Total GPU time");
      if (!points || !total || cases.length !== manifest.case_count) return null;
      const score = Number(points);
      const total_us = microseconds(total);
      if (!Number.isFinite(score) || score < 0 || !(total_us > 0) || cases.some(time => !(time > 0))) {
        throw Error("Invalid performance fields in the submission console");
      }
      const count = manifest.case_count;
      Object.assign(evidence, {passed: `${count}/${count}`, score, total_us, cases});
    }
    return {evidence, source: null};
  }

  async function saveProblemSubmission(tab, packet, address, snapshot) {
    const {manifest} = packet;
    if (await tab.url() !== manifest.url) return undefined;
    let read = readProblemSubmission(snapshot ?? await tab.playwright.domSnapshot(), packet, address);
    if (!read) {
      const reveal = button(tab, "Show benchmark results");
      if (await reveal.count() === 1 && await reveal.isVisible()) {
        await reveal.click();
        read = readProblemSubmission(await tab.playwright.domSnapshot(), packet, address);
      }
    }
    if (await tab.url() !== manifest.url) throw Error("Problem page changed while collecting the receipt");
    return read ? saveSubmissionFiles(packet, read) : null;
  }

  async function waitForNewProblemReceipt(tab, manifest, previousIds, timeoutMs) {
    if (await tab.url() !== manifest.url || timeoutMs <= 0) return;
    const excluded = previousIds.map(id => `:not([href="/submissions/${id}"])`).join("");
    const locator = tab.playwright.locator(`[role="tabpanel"] a[href^="/submissions/"]${excluded}`);
    try {
      await locator.waitFor({state: "visible", timeoutMs});
    } catch (error) {
      if (error.name !== "TimeoutError" && !/selector deadline exceeded|timed out/i.test(String(error.message))) throw error;
    }
  }

  async function readSubmission(tab, packet, address, copySource, verifyServerSource = true) {
    const {manifest} = packet;
    const site = new URL(manifest.url);
    const receipt = new URL(address, site.origin);
    if (manifest.action !== "Submit" || receipt.origin !== site.origin ||
        !/^\/submissions\/[a-z0-9]+$/.test(receipt.pathname) || receipt.search || receipt.hash) {
      throw Error("Expected this contest's official submission URL");
    }
    if (await tab.url() !== receipt.href) {
      await verifyNavigation(tab, receipt.href, () => tab.goto(receipt.href));
    }
    await tab.playwright.getByRole("heading", {name: manifest.title, exact: true})
      .waitFor({state: "visible", timeoutMs: 12000});
    if (await tab.url() !== receipt.href) throw Error("The submission page changed");
    const raw = await tab.playwright.domSnapshot();
    const listed = raw.split("\n").map(line => line.trim());
    for (const field of [`/url: ${site.pathname}`, `/url: /user/${manifest.account}`,
                         `- generic: ${manifest.language}`, `- generic: ${manifest.device}`]) {
      if (!listed.includes(field) && !listed.includes("- " + field)) {
        throw Error(`Receipt identity differs: ${field}`);
      }
    }
    const paragraphs = listed.map(line => line.replace(/^- paragraph: /, ""));
    const status = paragraphs.find(line => /^(Accepted|Wrong Answer|Runtime Error|Compile Error|Time Limit Exceeded|Memory Limit Exceeded|Evaluation Error|System Error|Cancelled)$/.test(line));
    if (!status) return null;
    let source = null;
    if (verifyServerSource) {
      await tab.clipboard.writeText("H20 server source readback pending");
      if (copySource) {
        await copySource();
      } else {
        const copy = button(tab, "Copy code");
        if (await copy.count() === 1 && await copy.isVisible()) {
          await copy.click();
        } else {
          await editor(tab).press(`${modifier}+a`);
          await editor(tab).press(`${modifier}+c`);
        }
      }
      source = normalize(await tab.clipboard.readText());
      if (createHash("sha256").update(source).digest("hex") !== manifest.sha256) {
        throw Error("Receipt source differs from the frozen submission");
      }
    }
    const value = label => {
      const index = paragraphs.indexOf(label);
      return index < 0 ? undefined : paragraphs[index + 1]?.replace(/^"|"$/g, "");
    };
    const evidence = Object.fromEntries(
      ["url", "title", "account", "device", "language", "action"].map(key => [key, manifest[key]])
    );
    Object.assign(evidence, {receipt_url: receipt.href, raw, status});
    if (!verifyServerSource) {
      Object.assign(evidence, {
        attempt: manifest.attempt, source_sha256: manifest.sha256,
        source_verification: "editor_and_receipt_link",
      });
    }
    if (status === "Accepted") {
      const cases = listed.flatMap(line => {
        const time = /^- cell "(\d+(?:\.\d+)? (?:ns|[μµu]s|ms|s))"$/.exec(line);
        return time ? [microseconds(time[1])] : [];
      });
      const score = Number(value("Contest points"));
      const passed = value("Test cases passed");
      if (cases.length !== manifest.case_count || cases.some(time => !(0 < time)) ||
          passed !== `${manifest.case_count}/${manifest.case_count}` || !Number.isFinite(score)) {
        throw Error("Accepted receipt lacks complete case timings or score");
      }
      Object.assign(evidence, {passed, total_us: microseconds(value("Total GPU time")), score, cases});
    }
    return {evidence, source};
  }

  async function saveSubmissionFiles(packet, read) {
    const {manifest} = packet;
    const dir = dirname(manifest.packet_file);
    const receipt = join(dir, manifest.attempt + ".input.json");
    const serverSource = read.source === null ? null : join(dir, manifest.attempt + ".server.txt");
    const files = [[receipt, JSON.stringify(read.evidence, null, 2) + "\n"]];
    if (serverSource) files.unshift([serverSource, read.source]);
    for (const [path, data] of files) {
      try {
        await writeFile(path, data, {encoding: "utf8", flag: "wx"});
      } catch (error) {
        if (error.code !== "EEXIST" || await readFile(path, "utf8") !== data) throw error;
      }
    }
    return {status: read.evidence.status, receipt, server_source: serverSource};
  }

  async function saveSubmission(tab, packet, address, copySource, verifyServerSource = true) {
    const read = await readSubmission(tab, packet, address, copySource, verifyServerSource);
    return read ? saveSubmissionFiles(packet, read) : null;
  }

  function readNativeLinkedSubmission(raw, packet, address) {
    const {manifest} = packet;
    const site = new URL(manifest.url);
    const receipt = new URL(address);
    if (manifest.action !== "Submit" || receipt.origin !== site.origin ||
        !/^\/submissions\/[a-z0-9]+$/.test(receipt.pathname) || receipt.search || receipt.hash) {
      throw Error("Expected this contest's official submission URL");
    }
    const [header, ...rows] = raw.split(/\r?\n/);
    if (!header.endsWith(`URL: "${receipt.href}".`)) return undefined;
    const fields = rows.map(line => line.trim().replace(/^\d+ /, ""));
    const labels = fields.flatMap(field => field.startsWith("text ") ? [field.slice(5)] : []);
    const identity = [`heading ${manifest.title}, Value: 1`,
      `link Description: ${manifest.title}, Value: ${site.host}${site.pathname}`,
      `link Description: @${manifest.account}, Value: ${site.host}/user/${manifest.account}`];
    if (!identity.every(field => fields.includes(field)) ||
        !labels.includes(`${manifest.language} ${manifest.device} Submitted by`)) return undefined;
    if (!labels.includes("Accepted")) return undefined;
    const value = label => {
      const index = labels.indexOf(label);
      if (index < 0) throw Error(`Native H20 receipt lacks ${label}`);
      return labels[index + 1];
    };
    const benchmark = fields.indexOf("text Benchmark results");
    const source = fields.indexOf("heading Submitted code, Value: 2", benchmark);
    if (benchmark < 0 || source <= benchmark) return undefined;
    const cases = fields.slice(benchmark + 1, source).flatMap(field => {
      const time = /^text (\d+(?:\.\d+)? (?:ns|[μµu]s|ms|s))$/.exec(field);
      return time ? [microseconds(time[1])] : [];
    });
    const passed = value("Test cases passed").replace(/\s/g, "");
    const total = microseconds(value("Total GPU time"));
    const score = Number(value("Contest points"));
    if (cases.length !== manifest.case_count || cases.some(time => !(0 < time)) ||
        passed !== `${manifest.case_count}/${manifest.case_count}` || !Number.isFinite(score) || !(0 < total)) {
      throw Error("Accepted native receipt lacks complete case timings or score");
    }
    const evidence = Object.fromEntries(
      ["url", "title", "account", "device", "language", "action"].map(key => [key, manifest[key]])
    );
    Object.assign(evidence, {receipt_url: receipt.href, raw: [header, ...rows.slice(0, source + 1)].join("\n"),
      status: "Accepted", attempt: manifest.attempt, source_sha256: manifest.sha256,
      source_verification: "editor_and_receipt_link", passed, total_us: total, score, cases});
    return {evidence, source: null};
  }

  async function saveNativeLinkedSubmission(raw, packet, address) {
    const read = readNativeLinkedSubmission(raw, packet, address);
    return read ? saveSubmissionFiles(packet, read) : undefined;
  }

  async function saveLinkedSubmission(tab, packet, address) {
    return saveSubmission(tab, packet, address, undefined, false);
  }

  return {findProblem, selectProblem, readLeaderboard, checkPage, waitForEvaluationSlot, checkSource, readPacket, stage, sendOnce, readRun,
          terminalPanel, saveRun, problemSubmissionIds, readSubmission, saveSubmission,
          saveLinkedSubmission, readNativeLinkedSubmission, saveNativeLinkedSubmission,
          readProblemSubmission, problemReceiptHref, saveProblemSubmission, waitForNewProblemReceipt};
})();
