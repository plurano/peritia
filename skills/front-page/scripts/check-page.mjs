// SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
// SPDX-License-Identifier: EUPL-1.2

// Pass this function to Playwright's page.evaluate on a loaded documentation page.
// Report only the caller's expectations. Never crawl URLs supplied by a page.
export function checkPage({ canonical, terms = [], links = [], breadcrumb }) {
  const issues = [];
  const options = { opacityProperty: true, visibilityProperty: true };
  /** Include rendered descendants and direct text when the wrapper itself has no box. */
  const visible = (element) => {
    if (element.checkVisibility(options)) return getComputedStyle(element).contentVisibility !== "hidden";
    if (getComputedStyle(element).display !== "contents") return false;
    return [element, ...element.querySelectorAll("*")].some((part) => {
      const style = getComputedStyle(part);
      if (part.checkVisibility(options)) return style.contentVisibility !== "hidden";
      if (style.display !== "contents" || style.visibility !== "visible") return false;
      if (!Array.from(part.childNodes).some((n) => n.nodeType === Node.TEXT_NODE && n.data.trim())) return false;
      let box = part;
      for (; box && getComputedStyle(box).display === "contents"; box = box.parentElement) {
        if (getComputedStyle(box).opacity === "0") return false;
      }
      return box?.checkVisibility({ opacityProperty: true }) && getComputedStyle(box).contentVisibility !== "hidden";
    });
  };
  const normalize = (text) => text.replace(/\s+/gu, " ").trim().toLowerCase();
  const main = document.querySelector("main") ?? document.body;
  const articles = main.querySelectorAll("article");
  const content = articles.length === 1 ? articles[0] : main;
  if (!visible(content)) issues.push("hidden content");
  if (!document.title.trim()) issues.push("missing title");
  if (!document.head?.querySelector('meta[name="description" i]')?.content.trim()) issues.push("missing description");
  const heads = document.querySelectorAll('link[rel~="canonical" i]');
  const head = heads.length === 1 && document.head?.contains(heads[0]) ? heads[0] : null;
  if (!head?.getAttribute("href")?.trim() || head.href !== new URL(canonical).href) issues.push("wrong or missing canonical");
  const root = document.documentElement;
  if (root.scrollWidth > root.clientWidth) issues.push("horizontal overflow");
  const text = normalize(content.innerText);
  /** Match literal terms like C++ and Go without crediting Google or splitting Unicode letters. */
  const mentions = (needle) => {
    if (!needle) return false;
    for (let at = text.indexOf(needle); at >= 0; at = text.indexOf(needle, at + 1)) {
      const before = [...text.slice(Math.max(0, at - 2), at)].at(-1) ?? "";
      const after = [...text.slice(at + needle.length, at + needle.length + 2)][0] ?? "";
      if (!/[\p{L}\p{M}\p{N}_]/u.test(before + after)) return true;
    }
    return false;
  };
  for (const term of terms) if (!mentions(normalize(term))) issues.push("missing text: " + term);
  const usable = (a) => visible(a) && a.getAttribute("href")?.trim();
  const anchors = Array.from(content.querySelectorAll("a[href]")).filter(usable);
  for (const { label, url } of links) {
    const target = new URL(url, canonical).href;
    const found = anchors.some((a) => a.href === target && normalize(a.innerText) === normalize(label));
    if (!label.trim() || !found) issues.push("missing link: " + label);
  }
  if (breadcrumb) {
    const path = document.querySelector(breadcrumb.selector);
    const target = new URL(breadcrumb.parent, canonical).href;
    const parents = Array.from(path?.querySelectorAll("a[href]") ?? []);
    if (!parents.some((a) => a.href === target && usable(a))) issues.push("missing breadcrumb parent");
  }
  return issues;
}
