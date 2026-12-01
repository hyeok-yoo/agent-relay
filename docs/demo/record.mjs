// Records the dashboard demo from tests/preview_dashboard.py (sample data, no daemon, no real conversations).
// Usage: node record.mjs <outDir> [--shots] [--scale 1|1.3333]
// Needs playwright-core (PLAYWRIGHT_CORE env = path to the package) and a local Chrome.
// Start the preview first:  PREVIEW_STEP=1.3 python tests/preview_dashboard.py
import { createRequire } from "node:module";
import fs from "node:fs";
import path from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_CORE || "playwright-core");
const out = process.argv[2];
const SHOTS = process.argv.includes("--shots");
const scaleArg = process.argv.indexOf("--scale");
const SCALE = scaleArg > 0 ? Number(process.argv[scaleArg + 1]) : 4 / 3;  // 1440x810 CSS -> 1920x1080 video; 16/9 -> 2560x1440
const URL = process.env.DEMO_URL || "http://127.0.0.1:47899/?lang=en";
const CHROME = process.env.CHROME || "C:/Program Files/Google/Chrome/Application/chrome.exe";
fs.mkdirSync(path.join(out, "frames"), { recursive: true });

const browser = await chromium.launch({ executablePath: CHROME, args: ["--force-color-profile=srgb", "--hide-scrollbars"] });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 810 }, deviceScaleFactor: SCALE, colorScheme: "dark", locale: "en-US" });
const page = await ctx.newPage();
// Restart the scripted job first, so the page sees its activity arrive item by item.
await fetch(new globalThis.URL("/__reset", URL));
await page.goto(URL);
await page.waitForTimeout(900);

// Captions, badge and end card live in popovers so they stay above the settings <dialog> (all top-layer).
await page.evaluate(() => {
  const st = document.createElement("style");
  st.textContent = `
  #demoCap{position:fixed;inset:auto 0 40px 0;margin:0 auto;width:max-content;max-width:1340px;padding:14px 28px;border:0;
    border-radius:16px;background:rgba(12,12,14,.9);color:#fff;font:600 25px/1.35 "Segoe UI",system-ui,sans-serif;
    letter-spacing:-.01em;box-shadow:0 12px 40px rgba(0,0,0,.5);pointer-events:none;opacity:0;
    transition:opacity .35s ease, transform .35s ease;transform:translateY(8px)}
  #demoCap.on{opacity:1;transform:none}
  #demoCap code{font:600 21px/1.3 ui-monospace,Consolas,monospace;color:#9fe3b4}
  #demoBadge{position:fixed;inset:auto 0 10px 0;margin:0 auto;width:max-content;padding:4px 10px;border:0;border-radius:6px;background:rgba(255,255,255,.08);
    color:#a1a1aa;font:500 14px "Segoe UI",system-ui,sans-serif;pointer-events:none}
  #demoEnd{position:fixed;inset:0;width:100vw;height:100vh;max-width:none;max-height:none;margin:0;border:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:18px;
    text-align:center;background:#0d0e11;color:#f4f4f5;font-family:"Segoe UI",system-ui,sans-serif;opacity:0;transition:opacity .5s ease}
  #demoEnd.on{opacity:1}
  #demoEnd h1{font-size:84px;line-height:1.05;font-weight:700;letter-spacing:-.035em;margin:0}
  #demoEnd p{font-size:28px;line-height:1.4;color:#a1a1aa;margin:0}
  #demoEnd b{color:#f4f4f5;font-weight:600}
  .demoRing{outline:3px solid #f59e0b;outline-offset:6px;border-radius:10px;transition:outline-color .4s}`;
  document.head.append(st);
  const mk = (id) => { const d = document.createElement("div"); d.id = id; d.popover = "manual"; document.body.append(d); return d; };
  const cap = mk("demoCap"), badge = mk("demoBadge"), end = mk("demoEnd");
  badge.textContent = "Sample data";
  badge.showPopover();
  end.innerHTML = "<h1>agent-relay</h1><p>Claude Code delegates to Antigravity and OpenCode,<br>and moves to new models on its own.</p>" +
    "<p><b>github.com/hyeok-yoo/agent-relay</b></p>";
  window.__top = () => { for (const p of [badge, cap]) if (p.matches(":popover-open")) { p.hidePopover(); p.showPopover(); } };
  window.__cap = (html) => {
    cap.classList.remove("on");
    setTimeout(() => {
      cap.innerHTML = html;
      if (!html) return;
      if (cap.matches(":popover-open")) cap.hidePopover();
      cap.showPopover();
      requestAnimationFrame(() => cap.classList.add("on"));
    }, 360);
  };
  window.__ring = (sel, on) => { const el = document.querySelector(sel); if (el) el.classList.toggle("demoRing", on); };
  window.__end = () => { end.showPopover(); requestAnimationFrame(() => end.classList.add("on")); };
});

// -- recording -------------------------------------------------------------------------------------
const frames = [];
let cdp;
if (!SHOTS) {
  cdp = await ctx.newCDPSession(page);
  cdp.on("Page.screencastFrame", async (f) => {
    const file = path.join(out, "frames", `f${String(frames.length).padStart(5, "0")}.jpg`);
    fs.writeFileSync(file, Buffer.from(f.data, "base64"));
    frames.push({ file, t: f.metadata.timestamp });
    try { await cdp.send("Page.screencastFrameAck", { sessionId: f.sessionId }); } catch {}
  });
}
let shot = 0;
const mark = async (name) => {
  if (SHOTS) await page.screenshot({ path: path.join(out, `${String(++shot).padStart(2, "0")}-${name}.png`) });
};
const wait = (ms) => page.waitForTimeout(ms);
const cap = (html) => page.evaluate((h) => window.__cap(h), html);
const ring = (sel, on) => page.evaluate(([s, o]) => window.__ring(s, o), [sel, on]);
const savingsSel = "aside.insp section:nth-of-type(3)";

if (!SHOTS) await cdp.send("Page.startScreencast", { format: "jpeg", quality: 92, everyNthFrame: 1 });

// 1. overview
await cap("Claude Code hands work to <b>Antigravity</b> and <b>OpenCode</b>, and stays the lead.");
await wait(3600); await mark("overview");

// 2. live activity of the running job
await cap("See the peer work live: its thinking, files it reads, commands, its plan.");
await wait(4400); await mark("activity-mid");
await wait(4400); await mark("activity-end");

// 3. every job is scored
await ring(savingsSel, true);
await cap("Every delegation is scored: tokens it saved against tokens it cost.");
await wait(3600); await mark("savings");
await ring(savingsSel, false);

// 4. model change detected
await page.evaluate(() => document.getElementById("changes").scrollIntoView({ block: "center" }));
await wait(500);
await ring("#changes", true);
await cap("A new model ships. relay spots it without spending a model token…");
await wait(3400); await mark("model-change");
await ring("#changes", false);

// 5. Claude re-routes via relay_config (shown through the settings dialog)
await page.evaluate(() => document.getElementById("btnCfg").click());
await wait(700);
await page.evaluate(() => window.__top());
const field = page.locator("#cfg_gemini_std");
await field.scrollIntoViewIfNeeded();
await cap("…and Claude re-routes itself: <code>relay_config set gemini.std gemini-4.1-neon-high</code>");
await wait(1300);
await field.click({ clickCount: 3, force: true });
await page.keyboard.type("gemini-4.1-neon-high", { delay: 45 });
await page.keyboard.press("Tab");
await wait(2600); await mark("rerouted");

// 6. settings are one validated key each
const gate = page.locator("#cfg_gates_gemini_min_5h_pct");
await gate.scrollIntoViewIfNeeded();
await cap("Quota gates, caps, timeouts: one validated key each. Ask Claude, or click.");
await wait(1100);
await gate.click({ clickCount: 3, force: true });
await page.keyboard.type("30", { delay: 110 });
await page.keyboard.press("Tab");
await wait(2700); await mark("settings");

// 7. end card
await cap("");
await page.evaluate(() => window.__end());
await wait(3400); await mark("end");

if (!SHOTS) {
  await cdp.send("Page.stopScreencast");
  await wait(300);
  const lines = ["ffconcat version 1.0"];
  for (let i = 0; i < frames.length; i++) {
    const dur = i + 1 < frames.length ? frames[i + 1].t - frames[i].t : 0.8;
    lines.push(`file '${path.basename(frames[i].file)}'`, `duration ${Math.max(dur, 0.001).toFixed(4)}`);
  }
  lines.push(`file '${path.basename(frames[frames.length - 1].file)}'`);
  fs.writeFileSync(path.join(out, "frames", "list.ffconcat"), lines.join("\n"));
  console.log(`frames: ${frames.length}, span ${(frames.at(-1).t - frames[0].t).toFixed(1)}s`);
}
// put the demo setting values back
for (const key of ["gemini.std", "gates.gemini_min_5h_pct"]) {
  await fetch(new globalThis.URL("/api/config/reset", URL), { method: "POST", body: JSON.stringify({ key }) }).catch(() => {});
}
await browser.close();
