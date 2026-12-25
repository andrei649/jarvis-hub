# Nerva landing page

Static, self-contained dev half for O26-P3.6 / M3.3.

Open `index.html` directly in a browser, or serve the `marketing/landing/` folder from any static
host. No external scripts, stylesheets, fonts, images, or API calls are required; the page is safe
to preview offline and stays outside the HUD build pipeline. Its one outside address is a plain link
to the repository, so the page also works when only `index.html` is uploaded.

## Source material

- Copy spine: `docs/marketing/TEASER_PACK.md`
- Launch language: `docs/marketing/ANNOUNCEMENT.md`
- Visual tokens and voice: `docs/BRAND_BOOK.md`
- Capture checklist: `demo-shot-list.md`, distilled from `docs/marketing/TEASER_PACK.md` section 6

## Scope

This branch supplies the landing surface and demo capture support. The owner records the actual
video in M4 using real HUD data or clearly badged demo mode.

## Contract

The test `tests/test_o26_p3_6_landing_page.py` pins the important promises:

- self-contained HTML only: one plain link to the repository, no other outside address, and every
  link on the page leads somewhere;
- the page's colour and font tokens;
- the agent count equals `project-status.json`, and the "40,000+" and "1,000+" figures stay true
  against it;
- the channels named are the ones that ship, and nothing that was removed is mentioned;
- the two cards with sample values say "Example";
- a sentence, list item or description that names living memory or a tamper-evident log also says it has
  to be switched on;
- no copy says that approvals become rarer with use: a good record removes no approval request today;
- demo shot-list support present beside the page.

The announcement, the teaser pack and the approved proof points in `docs/marketing/DESIGN_BRIEF.md`
are held to the same counts and the same conditions.
