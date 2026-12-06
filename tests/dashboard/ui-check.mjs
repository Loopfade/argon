import {attachEvidence} from '../visual/browser-evidence.mjs';
import assert from "node:assert/strict";
import {mkdir, readFile, writeFile} from "node:fs/promises";
import {join, resolve} from "node:path";
import {pathToFileURL} from "node:url";

const {chromium} = await import(pathToFileURL(process.env.ARGON_PLAYWRIGHT_MODULE).href);
const source = process.argv[2] ?? new URL("../../index.html", import.meta.url);
const html = await readFile(source, "utf8");
const output = resolve(process.env.ARGON_DASHBOARD_ARTIFACTS);
await mkdir(output, {recursive: true});

const url = "https://argon.example/";
const snapshot = {
  schema_version: 2,
  repository: "fixture/argon",
  generated_at: "2026-12-06T09:00:00Z",
  builds: [],
  releases: [],
  days: [],
  unreleased: {pr_count: 0, included_prs: []},
  open_prs: [
    {number: 102, title: "Браузер", draft: true, base: "main",
      html_url: "https://github.com/fixture/argon/pull/102", test_runs: []},
    {number: 101, title: "Панель", draft: false, base: "dashboard",
      html_url: "https://github.com/fixture/argon/pull/101", test_runs: []},
  ],
};

const events = [];
const errors = [];
function record(event) {
  const line = `${new Date().toISOString()} ${event}`;
  events.push(line);
  console.log(line);
}

const browser = await chromium.launch({executablePath: process.env.ARGON_CHROMIUM_PATH});
await attachEvidence(browser,output);
try {
  const width = Number(process.env.ARGON_DASHBOARD_WIDTH || 430);
  const page = await browser.newPage({viewport: {width, height: 900}, isMobile: width < 600});
  page.setDefaultTimeout(10000);
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") errors.push(message.text());
  });
  let openPrs = snapshot.open_prs;
  await page.route(`${url}**`, async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/") {
      await route.fulfill({contentType: "text/html; charset=utf-8", body: html});
    } else if (path === "/dashboard-data.json") {
      record(`GET ${path} → 200, открытые PR ${openPrs.map(pr => pr.number).join(", ") || "∅"}`);
      await route.fulfill({json: {...snapshot, open_prs: openPrs}});
    } else {
      await route.fulfill({status: 204});
    }
  });

  const panel = page.locator('details[data-fold="changes"]');
  const count = page.locator("#change-count");
  const list = page.locator("#open-prs");
  const populatedCount = "0 PR в main · открытых PR: 2";
  const emptyCount = "0 PR в main · открытых PR: 0";

  try {
    await page.goto(url);
    await page.getByText(populatedCount, {exact: true}).waitFor();
    await panel.locator("summary").first().click();
    assert.deepEqual(await list.locator("summary h4").allTextContents(),
      ["#102 Браузер", "#101 Панель"]);
    assert.equal(await count.textContent(), populatedCount);
    record(`Видимо: ${populatedCount}; в списке #102 в main и #101 в dashboard`);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Горизонтальный выход за viewport");

    const draft = list.locator('details[data-fold="pr/102"]');
    await draft.locator("summary").click();
    await draft.getByText("Черновик", {exact: false}).waitFor();
    assert.equal(await draft.getByRole("link", {name: "Открыть PR в GitHub"}).getAttribute("href"),
      snapshot.open_prs[0].html_url);
    record("Видимо: карточка #102 раскрылась и показала черновик и ссылку");
    const other = list.locator('details[data-fold="pr/101"]');
    await other.locator("summary").click();
    assert.equal(await other.getByRole("link", {name: "Открыть PR в GitHub"}).getAttribute("href"),
      snapshot.open_prs[1].html_url);
    await panel.screenshot({path: join(output, "open-prs.png")});

    openPrs = [];
    await page.getByRole("button", {name: "Обновить", exact: true}).click();
    await page.getByText(emptyCount, {exact: true}).waitFor();
    const emptyState = list.locator(":scope > .subtle");
    await emptyState.waitFor();
    assert.match(await emptyState.innerText(), /\S/, "Пустому списку нужно пояснение");
    assert.equal(await list.locator("summary h4").count(), 0, "В пустом списке остались карточки PR");
    record(`После обновления видно: ${await list.innerText()}`);
    await panel.screenshot({path: join(output, "empty-prs.png")});
    assert.deepEqual(errors, [], "Ошибки JavaScript или консоли");
    record("Ожидания по списку PR, пустому состоянию и раскрытию карточки выполнены");
  } catch (error) {
    record(`Ошибка браузерной проверки: ${error.message}`);
    await page.screenshot({path: join(output, "dashboard-failure.png")}).catch(() => {});
    throw error;
  }
} finally {
  await browser.close();
  for (const error of errors) record(`Ошибка страницы: ${error}`);
  await writeFile(join(output, "dashboard-browser.log"), events.join("\n") + "\n");
}
