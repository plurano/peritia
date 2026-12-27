// SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
// SPDX-License-Identifier: EUPL-1.2
//
// Adds a filter field above the skill list on the "Whole library" page. The
// page is complete without it. `document$` is Material's page event; it fires
// again when instant navigation swaps the page.

/* global document$ */

document$.subscribe(() => {
  const holder = document.getElementById("skill-filter");
  if (!holder || holder.childElementCount > 0) return;

  const field = document.createElement("input");
  field.type = "search";
  field.className = "skill-filter";
  field.placeholder = "Filter by name, purpose or licence";
  field.setAttribute("aria-label", "Filter skills by name, purpose or licence");
  const status = document.createElement("p");
  status.className = "skill-filter-status";
  status.setAttribute("role", "status");
  holder.append(field, status);

  const tables = [...document.querySelectorAll("table.skill-list")];
  const total = tables.reduce((sum, table) => sum + table.tBodies[0].rows.length, 0);

  /** Show the rows that contain every typed word and count them. */
  const apply = () => {
    const words = field.value.toLowerCase().split(/\s+/).filter(Boolean);
    let shown = 0;
    for (const table of tables) {
      let visible = 0;
      for (const row of table.tBodies[0].rows) {
        const text = row.textContent.toLowerCase();
        row.hidden = !words.every((word) => text.includes(word));
        if (!row.hidden) visible += 1;
      }
      shown += visible;
      table.hidden = visible === 0;
      // Hide the heading and, where there is one, the source line of a section without a match.
      const intro = table.previousElementSibling;
      const heading = intro?.tagName === "P" ? intro.previousElementSibling : intro;
      for (const element of new Set([intro, heading])) {
        if (element) element.hidden = visible === 0;
      }
    }
    status.textContent = words.length ? `${shown} of ${total} skills` : `${total} skills`;
  };

  field.addEventListener("input", apply);
  apply();
});
