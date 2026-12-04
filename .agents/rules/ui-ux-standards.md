# UI & UX Standards

1. **First-Time User Perspective**: Design every view for someone opening the app for the first time — maximum simplicity, zero internal jargon, and clear visual hierarchy.
2. **Hover/Focus Tooltips for `ⓘ`**: `ⓘ` info icons MUST be pure hover/focus tooltips (`title` or CSS tooltip), NEVER click-to-expand panels. Use chevron (`▾`) controls (`<details>`) for expandable accordions/sections.
3. **No Redundant Link Buttons**: If a title or heading can be a clickable link (e.g., Job Title -> LinkedIn URL), NEVER add a separate redundant "Open / Go to Job" button.
4. **Single Concept = Single Badge**: Never render overlapping or contradictory status badges on the same card (e.g., never show both `Applied` and `Applied by App`, and never show a noisy `Not Applied` badge).
5. **Aligned Form Rows (Row Alignment Rule)**: Every input/select in a horizontal form row MUST have a `<label>` above it (never mix labeled and unlabeled inputs in the same row!) and MUST share identical vertical top & height (`|Δtop| <= 2px`, `|Δheight| <= 2px`), verified by Playwright geometry checks.
6. **Zero Mystery Icon Buttons**: No icon-only button (`↻`, `✏️`, `👁️`, `🗑️`, `✕`, etc.) may ever exist without a localized `title`, `aria-label`, and/or hover tooltip (`.tooltip-wrap`), and refresh buttons MUST sit next to the list they refresh (never inside an unrelated form card!).
7. **Zero Untranslated Labels**: Every visible `<label>` and button MUST use `data-i18n` / `t(...)` — zero hardcoded English strings (e.g., `"Min Score"`).
8. **Notification Graceful Degradation**: Browser `Notification` API requires HTTPS or `localhost` (`window.isSecureContext`). On HTTP LAN origins, show a clear, friendly explanation and automatically provide in-app toast + tab-title badge `(N)` fallback.
9. **Responsive & Theme Parity**: Maintain zero horizontal overflow (`scrollWidth <= innerWidth`) on Desktop (`1280x800`) and Mobile (`390x844`), and keep both Dark and Light themes crisp and high-contrast.
