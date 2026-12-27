// SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
// SPDX-License-Identifier: EUPL-1.2

// Read the page without changing it or following links. Each browser callback stands alone.
function metadata(canonical) {
  const issues = [];
  if (!document.title.trim()) issues.push("missing title");
  if (!document.head?.querySelector('meta[name="description" i]')?.content.trim()) issues.push("missing description");
  const heads = document.querySelectorAll('link[rel~="canonical" i]');
  const head = heads.length === 1 && document.head?.contains(heads[0]) ? heads[0] : null;
  if (!head?.getAttribute("href")?.trim() || head.href !== new URL(canonical).href) issues.push("wrong or missing canonical");
  const root = document.documentElement;
  if (root.scrollWidth > root.clientWidth) issues.push("horizontal overflow");
  return issues;
}

/** Collect the rendered content and only links requested by the caller. */
function readContent({ targets, selector }) {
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
  /** innerText includes transparent descendants. Filter those without changing the page. */
  const readableText = (element) => {
    if (![...element.querySelectorAll("*")].some((part) => getComputedStyle(part).opacity === "0")) {
      return element.innerText;
    }
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    const parts = [];
    let previousBlock;
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (node.nodeType === Node.ELEMENT_NODE) {
        if (node.localName === "br" && visible(node)) parts.push(" ");
        continue;
      }
      const owner = node.parentElement;
      if (getComputedStyle(owner).visibility !== "visible" || !visible(owner)) continue;
      let block;
      let transparent = false;
      for (let box = owner; box; box = box.parentElement) {
        const style = getComputedStyle(box);
        if (style.opacity === "0") transparent = true;
        if (!block && !["contents", "inline"].includes(style.display)) block = box;
      }
      if (transparent) continue;
      if (block !== previousBlock) parts.push(" ");
      previousBlock = block;
      parts.push(node.data);
    }
    return parts.join("");
  };
  const main = document.querySelector("main") ?? document.body;
  const articles = main.querySelectorAll("article");
  const content = articles.length === 1 ? articles[0] : main;
  const usable = (a) => visible(a) && a.getAttribute("href")?.trim();
  const links = [...content.querySelectorAll("a[href]")].filter((a) => targets.includes(a.href) && usable(a));
  const anchors = links.map((a) => ({ href: a.href, text: readableText(a) }));
  const path = selector ? document.querySelector(selector) : null;
  const parents = [...(path?.querySelectorAll("a[href]") ?? [])].filter(usable).map((a) => a.href);
  return { hidden: !visible(content), text: readableText(content), anchors, parents };
}

/** Run on a loaded Playwright page. Return only unmet expectations. */
export async function checkPage(page, { canonical, terms = [], links = [], breadcrumb }) {
  const issues = await page.evaluate(metadata, canonical);
  const targets = links.map(({ url }) => new URL(url, canonical).href);
  const view = await page.evaluate(readContent, { targets, selector: breadcrumb?.selector });
  if (view.hidden) issues.unshift("hidden content");
  const normalize = (text) => text.replace(/\s+/gu, " ").trim().toLowerCase();
  const text = normalize(view.text);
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
  for (const { label, url } of links) {
    const target = new URL(url, canonical).href;
    const found = view.anchors.some((a) => a.href === target && normalize(a.text) === normalize(label));
    if (!label.trim() || !found) issues.push("missing link: " + label);
  }
  if (breadcrumb && !view.parents.includes(new URL(breadcrumb.parent, canonical).href)) {
    issues.push("missing breadcrumb parent");
  }
  return issues;
}
