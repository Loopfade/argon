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
  const page = await browser.newPage({viewport: {width, height: 900}, isMobile: width <= 620});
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

  async function checkCount(total) {
    const text = `0 PR в main · открытых PR: ${total}`;
    await page.getByText(text, {exact: true}).waitFor();
    assert.equal(await count.textContent(), text);
  }

  async function checkViewport() {
    const dimensions = await page.evaluate(() => ({
      layout: document.documentElement.clientWidth,
      scroll: document.documentElement.scrollWidth,
    }));
    assert.equal(dimensions.layout, width, "Страница должна использовать заданную ширину viewport");
    assert(dimensions.scroll <= width, `Горизонтальный выход за viewport ${width}px`);
  }

  async function checkCard(pr) {
    const card = list.locator(`details[data-fold="pr/${pr.number}"]`);
    const heading = card.getByRole("heading", {name: `#${pr.number} ${pr.title}`, exact: true});
    await heading.waitFor({state: "visible"});
    if (await card.getAttribute("open") === null) await card.locator("summary").click();
    const state = card.locator(".pr-state");
    await state.waitFor({state: "visible"});
    assert.match(await state.innerText(), pr.draft ? /^Черновик\s/ : /^Открыт\s/);
    for (const [label, href] of [["Открыть PR в GitHub", pr.html_url],
      ["Только изменения PR", `${pr.html_url}/files`]]) {
      const link = card.getByRole("link", {name: label, exact: true});
      await link.waitFor({state: "visible"});
      assert.equal(await link.getAttribute("href"), href);
    }
    record(`Карточка #${pr.number} доступна, состояние и ссылки совпадают`);
  }

  try {
    record(`Viewport ${width}px`);
    await page.goto(url);
    await checkCount(2);
    await panel.screenshot({path: join(output, "before-open-prs.png")});
    await panel.locator("summary").first().click();
    assert.deepEqual(await list.locator("summary h4").allTextContents(),
      ["#102 Браузер", "#101 Панель"]);
    for (const pr of openPrs) await checkCard(pr);
    await checkViewport();
    await panel.screenshot({path: join(output, "open-prs.png")});

    const refresh = page.getByRole("button", {name: "Обновить", exact: true});
    openPrs = [];
    await refresh.click();
    await checkCount(0);
    const emptyState = list.locator(":scope > .subtle");
    await emptyState.waitFor();
    assert.match(await emptyState.innerText(), /\S/, "Пустому списку нужно пояснение");
    assert.equal(await list.locator("summary h4").count(), 0, "В пустом списке остались карточки PR");
    await checkViewport();
    record(`После обновления видно: ${await list.innerText()}`);
    await panel.screenshot({path: join(output, "empty-prs.png")});

    openPrs = [snapshot.open_prs[1]];
    await refresh.click();
    await checkCount(1);
    assert.equal(await emptyState.count(), 0, "После заполнения осталось пустое состояние");
    assert.deepEqual(await list.locator("summary h4").allTextContents(), ["#101 Панель"]);
    await checkCard(openPrs[0]);
    await checkViewport();
    await panel.screenshot({path: join(output, "one-pr.png")});
    assert.deepEqual(errors, [], "Ошибки JavaScript или консоли");
    record("Подтверждён переход между списками с двумя, нулём и одним PR");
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
