# Check a published guide

## Before deployment

Use the repository's existing build and link checks. On a Praetor site with
structured data, run `praetorctl seo audit --json site` against the actual build
directory. This checks structured data, sitemaps and crawler rules. A project
under a shared host path cannot set the host's crawler rules.

Compare the site and repository description with the release you can install.
Use the words a reader would use to find that release. A compiler in CI or
a transitive dependency alone is a poor reason to add a topic.

## Browser check

Start with the published README. Follow the first guide link in an anonymous
browser. Check the task title, section links and the route back. Use an
existing Playwright test or browser session. Keep expected words and URLs in
the test, independent of the page you inspect.

The [page check](../scripts/check-page.mjs) runs inside the browser and takes
no dependencies. Here is a Playwright example for a nested guide. Import the
module relative to the skill folder. Replace the sample URL, terms, link and
navigation selector with the project's own. Omit `breadcrumb` for a flat site.

```js
import assert from "node:assert/strict";
import { checkPage } from "./scripts/check-page.mjs";

const guide = {
  canonical: "https://example.org/project/guide/import/",
  terms: ["Read a CSV file", "Go"],
  links: [{ label: "Go CSV reference", url: "https://pkg.go.dev/encoding/csv" }],
  breadcrumb: { selector: 'nav[aria-label="Breadcrumb"]', parent: "../" },
};

const response = await page.goto(guide.canonical, { timeout: 30000 });
assert.ok(response?.ok());
for (const width of [390, 1440]) {
  await page.setViewportSize({ width, height: 900 });
  await page.evaluate(() => document.fonts.ready.then(() => true));
  assert.deepEqual(await page.evaluate(checkPage, guide), []);
}
```

The check expects a title, description, one canonical URL and no horizontal
page overflow. It looks for text and visible links inside `main`, falling back
to the page body. When there is one `article`, it checks that article so
sidebar navigation cannot satisfy the test. Relative targets use the canonical
URL. The optional selector identifies the breadcrumb containing the parent
link. This checks destinations in the markup without requesting them.

Open the changed public destinations separately. Check the final URL and
section after redirects. A successful response can still show a sign-in page,
a soft error or a different release. Inspect line breaks, code blocks and
tables at both widths. Save the URL, revision, viewport and failed step with
the result. Keep private links and browser state out of public evidence.
