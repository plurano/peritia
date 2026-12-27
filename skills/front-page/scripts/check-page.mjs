// SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
// SPDX-License-Identifier: EUPL-1.2

// Pass this function to Playwright's page.evaluate on a loaded documentation page.
// Report only the caller's expectations. Never crawl URLs supplied by a page.
export function checkPage({ canonical, terms, links, breadcrumb }) {
  const issues = [];
  const visible = (element) =>
    element.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  const normalize = (text) => text.replace(/\s+/gu, " ").trim().toLowerCase();
  const content = document.querySelector("main") ?? document.body;
  if (!visible(content)) issues.push("hidden content");
  if (!document.title.trim()) issues.push("missing title");
  if (!document.querySelector('meta[name="description" i]')?.content.trim()) {
    issues.push("missing description");
  }
  const heads = document.querySelectorAll('link[rel~="canonical" i]');
  if (heads.length !== 1 || !heads[0].getAttribute("href")?.trim() ||
      heads[0].href !== new URL(canonical).href) {
    issues.push("wrong or missing canonical");
  }
  if (document.documentElement.scrollWidth > window.innerWidth) {
    issues.push("horizontal overflow");
  }
  const text = normalize(content.innerText);
  // Match "Go" in "Go." without treating "Google" as a language mention.
  const contains = (needle) => {
    if (!needle) return false;
    const word = /[\p{L}\p{M}\p{N}_]/u;
    for (let start = 0; start < text.length; start += 1) {
      start = text.indexOf(needle, start);
      if (start < 0) return false;
      if (!word.test(text[start - 1] ?? "") && !word.test(text[start + needle.length] ?? "")) {
        return true;
      }
    }
    return false;
  };
  for (const term of terms) {
    if (!contains(normalize(term))) issues.push("missing text: " + term);
  }
  const usable = (a) => visible(a) && a.getAttribute("href")?.trim();
  for (const { label, url } of links) {
    const matches = Array.from(content.querySelectorAll("a[href]")).filter(
      (a) => usable(a) && normalize(a.innerText) === normalize(label),
    );
    if (!label.trim() || !matches.some((a) => a.href === new URL(url, canonical).href)) {
      issues.push("missing link: " + label);
    }
  }
  if (breadcrumb) {
    const path = document.querySelector(breadcrumb.selector);
    const parents = path ? Array.from(path.querySelectorAll("a[href]")).filter(usable) : [];
    if (!parents.some((a) => a.href === new URL(breadcrumb.parent, canonical).href)) {
      issues.push("missing breadcrumb parent");
    }
  }
  return issues;
}
