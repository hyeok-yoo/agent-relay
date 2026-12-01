// Renders docs/banner.html to docs/banner.png (2x, for the README) and docs/social-preview.png (1280x640, for
// GitHub's social preview, which is uploaded by hand in Settings). Needs playwright-core and a local Chrome.
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_CORE || "playwright-core");
const here = path.dirname(fileURLToPath(import.meta.url));
const CHROME = process.env.CHROME || "C:/Program Files/Google/Chrome/Application/chrome.exe";
const browser = await chromium.launch({ executablePath: CHROME, args: ["--force-color-profile=srgb"] });
for (const [scale, name] of [[2, "banner.png"], [1, "social-preview.png"]]) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 640 }, deviceScaleFactor: scale });
  await page.goto(pathToFileURL(path.join(here, "banner.html")).href);
  await page.screenshot({ path: path.join(here, name) });
  await page.close();
}
await browser.close();
