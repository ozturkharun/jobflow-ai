# UI & UX Standards

1. **First-Time User Perspective & Radical Simplicity**: Design every view for someone opening the app for the first time — maximum simplicity, zero internal jargon, zero redundant buttons, and clear visual hierarchy.
2. **Hover/Focus Tooltips for `ⓘ`**: `ⓘ` info icons MUST be pure hover/focus tooltips (`title` or CSS tooltip), NEVER click-to-expand panels. Use chevron (`▾`) controls (`<details>`) for expandable accordions/sections.
3. **Primary Action on Title (Universal)**: In ANY list (Jobs, CVs, Companies, or future entities), clicking the item's **Title / Name** MUST perform its primary open/view action (e.g., Job Title -> opens job URL; CV Name -> opens PDF Preview modal). NEVER add a redundant `"Open"`, `"Go to"`, or `"Preview"` button alongside a title.
4. **No Unnecessary Manual Refresh Buttons**: Lists that already auto-refresh on tab switch, user actions, and background polling MUST NOT have manual `"Refresh"` (`↻`) buttons cluttering the UI. Only keep on-demand external network scan buttons (such as LLM model discovery).
5. **Mandatory Feedback on Remaining Actions**: Every button that performs an async action MUST show immediate visual feedback (loading state + toast/result).
6. **Single Concept = Single Badge**: Never render overlapping or contradictory status badges on the same card (e.g., never show both `Applied` and `Applied by App`, and never show a noisy `Not Applied` badge).
7. **Aligned Form Rows (Row Alignment Rule)**: Every input/select in a horizontal form row MUST have a `<label>` above it (never mix labeled and unlabeled inputs in the same row!) and MUST share identical vertical top & height (`|Δtop| <= 2px`, `|Δheight| <= 2px`), verified by Playwright geometry checks.
8. **Zero Mystery Icon Buttons**: No icon-only button (`↻`, `✏️`, `🗑️`, `✕`, etc.) may ever exist without a localized `title`, `aria-label`, and/or hover tooltip (`.tooltip-wrap`).
9. **Zero Untranslated Labels**: Every visible `<label>` and button MUST use `data-i18n` / `t(...)` — zero hardcoded English strings (e.g., `"Min Score"`).
10. **Notification Graceful Degradation**: Browser `Notification` API requires HTTPS or `localhost` (`window.isSecureContext`). On HTTP LAN origins, show a clear, friendly explanation and automatically provide in-app toast + tab-title badge `(N)` fallback.
11. **Responsive & Theme Parity**: Maintain zero horizontal overflow (`scrollWidth <= innerWidth`) on Desktop (`1280x800`) and Mobile (`390x844`), and keep both Dark and Light themes crisp and high-contrast.
