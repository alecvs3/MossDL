"""MossDL Cross-UI Parity Testing Framework.

Drives both the current Tauri/React frontend (via Playwright) and the future
native Rust UI (GPUI / egui / Blitz via AccessKit or JSON-RPC UiTestBridge)
through the exact same semantic scenario suite, checking:
  1. Canonical UI State Projections
  2. Canonical RPC Wire Transcripts (golden contract parity)
  3. Real SQLite Engine Ground Truth (no UI simulation)
  4. Runtime Guardrails (WCAG contrast, modal/Escape stack, layout, zero errors)
"""
