"""Centralized LinkedIn Easy Apply & dialog selectors (EN/TR)."""

from __future__ import annotations

MODAL_CONTAINER_SELECTOR = (
    'dialog[open], dialog[data-testid="dialog"], '
    'div.jobs-easy-apply-modal, div[role="dialog"], div.artdeco-modal'
)

MODAL_DISMISS_SELECTOR = (
    'button[aria-label="Dismiss"], button[aria-label="Kapat"], '
    'button[data-testid="dialog-close-button"], button.artdeco-modal__dismiss'
)

DISCARD_EXACT_LABELS: tuple[str, ...] = (
    "Discard application",
    "Discard",
    "Başvuruyu iptal et",
    "Başvuruyu sil",
    "Kaydetmeden çık",
    "İptal et",
    "Vazgeç",
    "Sil",
    "At",
    "Çık",
)

SUBMIT_DENY_TOKENS: tuple[str, ...] = (
    "submit",
    "send application",
    "gönder",
    "başvuruyu gönder",
)

# Narrow post-submission confirmation indicators (avoid broad phrases like 'application status')
CONFIRMATION_HEADING_LABELS: tuple[str, ...] = (
    "Application sent",
    "Your application was sent",
    "Başvurunuz gönderildi",
    "Başvuru gönderildi",
)
