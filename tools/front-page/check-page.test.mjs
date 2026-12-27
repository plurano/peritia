// SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
// SPDX-License-Identifier: EUPL-1.2

// Run with a fresh Playwright page. These fixtures never request external URLs.
// From an existing Playwright suite in the repository root:
// import { test } from "@playwright/test";
// import { testPageChecks } from "./tools/front-page/check-page.test.mjs";
// test("front page regression cases", async ({ page }) => testPageChecks(page));
import assert from "node:assert/strict";
import { checkPage } from "../../skills/front-page/scripts/check-page.mjs";

/** Exercise metadata, rendered text, navigation and layout with no network requests. */
export async function testPageChecks(page) {
  const expected = {
    canonical: "https://example.org/project/guide/",
    links: [{ label: "Read the guide", url: "../guide/#start" }],
    terms: ["package reader"],
    breadcrumb: { selector: 'nav[aria-label="Breadcrumb"]', parent: "../" },
  };
  const clean = `<!doctype html>
    <title>Get started</title>
    <base href="https://example.org/project/guide/">
    <meta name="description" content="Install the package reader">
    <link rel="canonical" href="./">
    <nav aria-label="Breadcrumb"><a href="../">Project</a></nav>
    <main><h1 id="start">Package   reader</h1>
    <a href="#start">Read the <em>guide</em></a></main>`;
  for (const [needle, replacement, issue] of [
    ["Package   reader", "Package   reader", null],
    ["Package   reader", '<span style="opacity:0">Package   reader</span>', "missing text: package reader"],
    ["<em>guide", '<em style="opacity:0">guide', "missing link: Read the guide"],
    ["<em>guide</em>", '<span style="opacity:0"><em>guide</em></span>', "missing link: Read the guide"],
    ["<em>guide</em>", '<em>gu<span style="opacity:0">hidden</span>ide</em>', null],
    ["<em>guide", '<em style="opacity:0.1">guide', null],
    ["Package   reader", 'Package<br>reader<span style="opacity:0">Hidden</span>', null],
    ["<main>", '<main style="display:contents">', null],
    ['<a href="#start">', '<a style="display:contents" href="#start">', null],
    ['<a href="../">', '<a style="display:contents" href="../">', null],
    ['<a href="../">Project', '<a style="display:contents" href="../"><span hidden>Project</span>',
      "missing breadcrumb parent"],
    ['<a href="../">', '<a style="display:contents;visibility:hidden" href="../">', "missing breadcrumb parent"],
    ['<a href="../">', '<a style="display:contents;opacity:0" href="../">', "missing breadcrumb parent"],
    ['<a href="../">Project', '<a style="display:contents" href="../"><span>Project</span>', null],
    ["Package   reader", "Viewer", "missing text: package reader"],
    ["#start", "#other", "missing link: Read the guide"],
    ["#start", "#start\" hidden=\"hidden", "missing link: Read the guide"],
    ["../", "/", "missing breadcrumb parent"],
    ["./\"", "/\"", "wrong or missing canonical"],
    ["<title>Get started", "<title>", "missing title"],
    ['name="description"', 'name="other"', "missing description"],
    ["<main>", '<main style="width: 200vw">', "horizontal overflow"],
  ]) {
    await page.setContent(clean.replace(needle, replacement));
    assert.deepEqual(await checkPage(page, expected), issue ? [issue] : []);
  }
  await page.setContent(clean.replace("Package   reader", "Goose reader"));
  const go = { ...expected, terms: ["Go"] };
  assert.deepEqual(await checkPage(page, go), ["missing text: Go"]);
  await page.setContent(clean.replace("Package   reader", "Read in Go."));
  assert.deepEqual(await checkPage(page, go), []);
  await page.setContent(clean.replace("Package   reader", "Use C++ and Google Go. 𐐀Rust"));
  const literal = { ...expected, terms: ["C++", "Go", "Rust", "C.+", ""] };
  assert.deepEqual(await checkPage(page, literal), ["missing text: Rust", "missing text: C.+", "missing text: "]);
  await page.setContent(clean.replace(/<nav.*<\/nav>/u, ""));
  assert.deepEqual(await checkPage(page, { ...expected, breadcrumb: null }), []);
  await testDocumentBoundaries(page, clean, expected);
}

/** Separate head metadata, article content and the viewport from their surrounding markup. */
async function testDocumentBoundaries(page, clean, expected) {
  for (const [style, issues] of [
    ["display:none", ["missing breadcrumb parent"]],
    ["display:block;content-visibility:hidden", ["missing breadcrumb parent"]],
    ["opacity:0", ["missing breadcrumb parent"]],
    ["visibility:hidden", []],
  ]) {
    await page.setContent(clean);
    await page.locator("nav a").evaluate((anchor, css) => {
      anchor.style.display = "contents";
      const span = document.createElement("span");
      span.style.cssText = css;
      const text = document.createElement("em");
      text.style.cssText = "display:contents;visibility:visible";
      text.textContent = anchor.textContent;
      span.append(text);
      anchor.replaceChildren(span);
    }, style);
    assert.deepEqual(await checkPage(page, expected), issues, style);
  }
  await page.setContent(clean);
  await page.evaluate(() => {
    const main = document.querySelector("main");
    main.append(document.querySelector("link[rel=canonical]"), document.querySelector("meta"));
  });
  assert.deepEqual(await checkPage(page, expected), ["missing description", "wrong or missing canonical"]);
  await page.setContent(clean);
  await page.locator("main").evaluate((main) => {
    const article = document.createElement("article");
    article.textContent = "Only this text";
    main.prepend(article);
  });
  assert.deepEqual(await checkPage(page, expected), ["missing text: package reader", "missing link: Read the guide"]);
  await page.setContent(clean);
  assert.deepEqual(await checkPage(page, { canonical: expected.canonical }), []);
  // Model a classic scrollbar even when the headless browser uses overlay scrollbars.
  await page.evaluate(() => {
    document.body.style.height = "200vh";
    Object.defineProperty(document.documentElement, "clientWidth", { value: window.innerWidth - 15 });
    Object.defineProperty(document.documentElement, "scrollWidth", { value: window.innerWidth - 14 });
  });
  assert.deepEqual(await checkPage(page, expected), ["horizontal overflow"]);
}
