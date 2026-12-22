---
name: ui-ux-pro-max
description: "UI/UX design workflow and local searchable guideline database (styles, palettes, typography, UX guidelines, accessibility, layout). Use ONLY for UI/UX design, layout, component, styling, redesign, or visual audit tasks. Do NOT load for backend, DB, API, scraping, or DevOps tasks."
---

# UI/UX Pro Max (JobFlow AI Token-Optimized)

Local, zero-dependency design intelligence powered by `.agents/skills/ui-ux-pro-max/scripts/search.py` and offline CSV datasets in `data/`.

## Mandatory JobFlow AI Overrides (Always Apply First)

1. **Read & Obey `.agents/rules/ui-ux-standards.md` (All 9 Rules)** — those project rules override any generic search suggestion:
   - First-time-user simplicity, zero jargon, zero redundant buttons.
   - **User-Journey Ordering** (Setup → Discovery/Filtering → Evaluation → Reading/Translation → Preparation → Application).
   - **Primary Action on Title** (no duplicate "Open"/"Go to"/"Preview" buttons next to clickable titles).
   - **Native `<select>`** for bounded choices (never `<datalist>` text-filter traps; put a `Manual` option at bottom when custom entry is needed).
   - **Row Alignment**: Every control in a horizontal form row has a `<label>` above it and matches `|Δtop| <= 2px`, `|Δheight| <= 2px`.
   - **Tooltips**: `ⓘ` is hover/focus + mobile tap tooltip, never an accordion; use `<details>` chevron (`▾`) for expandable panels.
   - **100% EN/TR i18n parity**, **toggle buttons show opposite action**, **no unnecessary manual `↻` buttons**.
   - **Mandatory Visual Audit**: Playwright Desktop (`1280×800`) + Mobile (`390×844`, `scrollWidth <= innerWidth`, Dark/Light parity) screenshots inspected via `read_file` before declaring done.
2. **Stack Override**: JobFlow AI's web panel is vanilla HTML/CSS/JS inside `src/web/static/index.html` using existing CSS custom properties (`--surface`, `--surface-2`, `--surface-3`, `--border`, `--primary`, `--text`, `--text-soft`, `--text-muted`, etc.) with Dark & Light themes. **Do NOT introduce React, Tailwind, Bootstrap, or external CDN frameworks.**
3. **Token Discipline**:
   - Do **not** run `scripts/search.py` for tiny 1–2 line UI tweaks (copy, label, single CSS fix).
   - Run targeted searches (`-n 3`) **only** when designing a new view, modal, complex component, or major redesign.
   - Never persist or commit generated `design-system/` files unless the user explicitly asks.
4. **UX Akış Referansı**: Yeni ekran, akış veya durum değişikliği yaparken önce `docs/UX_FLOWS.md` içindeki ilgili diyagramı oku, ona sadık kal ve akış değiştiyse diyagramı da güncelle.

## When Designing a New View or Major Redesign

Run targeted offline queries from the project root:

```powershell
.venv\Scripts\python.exe .agents/skills/ui-ux-pro-max/scripts/search.py "<2-5 terms>" --domain ux -n 3
```

Useful domains:
- `ux` — accessibility, forms, validation, loading/empty/error states, responsive layout, hierarchy
- `color` / `style` — contrast, surface hierarchy, dark/light harmony
- `typography` — font sizing, line height, readability
- `icons` — accessible icon labels (`aria-label`, `title`)
- `chart` — data visualization patterns

For a brand-new product/page visual direction (rare in this repo):
```powershell
.venv\Scripts\python.exe .agents/skills/ui-ux-pro-max/scripts/search.py "<product> <keywords>" --design-system --density 7
```

## Rule Priority Checklist (1 → 8)

1. **Accessibility (CRITICAL)**: 4.5:1 contrast, visible focus rings, `aria-label`/`title` on icon buttons, keyboard Escape closes modals/menus.
2. **Interaction & Feedback (CRITICAL)**: Loading spinners on async buttons, inline validation/error messages inside modals, no instant dead clicks.
3. **Layout & Responsive (HIGH)**: Zero horizontal overflow on Desktop (`1280×800`) and Mobile (`390×844`), aligned form rows (`|Δtop| <= 2px`).
4. **Clarity & Hierarchy (HIGH)**: Clear labels (no mystery quote bars or unlabeled boxes), single concept = single badge, user-journey ordering.
5. **Consistency (HIGH)**: Reuse existing `.card`, `.kv-box`, `.badge`, `.filter-pill`, `.btn`, CSS variables, and Dark/Light theme parity.
6. **Typography & Spacing (MEDIUM)**: Comfortable line-height (`1.5–1.65`), readable body (`>= 13px`), structured headings/bullets for long text.
7. **Forms (MEDIUM)**: Always `<label>` above inputs/selects, native `<select>` + optional `Manual` entry, clear empty states.
8. **Verification (REQUIRED)**: Run `pytest tests/test_i18n.py` + Playwright visual screenshot check before finishing.

## Zero-Result Rule
If `scripts/search.py` returns 0 matches, retry once with simpler terms (`--domain ux`). Never fabricate database results.
