// SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
// SPDX-License-Identifier: EUPL-1.2

// Run with a fresh Playwright page. These fixtures never request external URLs.
// From an existing Playwright suite in the repository root:
// import { test } from "@playwright/test";
// import { testPageChecks } from "./tools/front-page/check-page.test.mjs";
// test("front page regression cases", async ({ page }) => testPageChecks(page));
import assert from "node:assert/strict";
import { checkPage } from "../../skills/front-page/scripts/check-page.mjs";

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
    assert.deepEqual(await page.evaluate(checkPage, expected), issue ? [issue] : []);
  }
  await page.setContent(clean.replace("Package   reader", "Goose reader"));
  const go = { ...expected, terms: ["Go"] };
  assert.deepEqual(await page.evaluate(checkPage, go), ["missing text: Go"]);
  await page.setContent(clean.replace("Package   reader", "Read in Go."));
  assert.deepEqual(await page.evaluate(checkPage, go), []);
  await page.setContent(clean.replace(/<nav.*<\/nav>/u, ""));
  assert.deepEqual(await page.evaluate(checkPage, { ...expected, breadcrumb: null }), []);
}
