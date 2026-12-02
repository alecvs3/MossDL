# MossDL v0.3.1

## Fixes

- **Column headers no longer get covered by an empty box:** when a table was slightly wider than the window, the pinned row-actions header cell painted an opaque block over the last column titles (seen in Downloads and Explore, and shared by every table). The header now keeps its titles visible; row-action buttons still float over scrolled cells on hover.

## Changes

- **Downloads filter folded into the column header:** the separate "Downloads" title row is gone (the status bar already shows the active count and speed). Filtering is now a search icon at the right end of the column header that expands on click or `Ctrl+F`, stays open while a filter is applied, and clears on `Esc`.

## Signing & Verification

- Installers are signed for in-app update verification (`SHA256SUMS.txt` included). Windows Authenticode and macOS notarization are not configured yet, so SmartScreen/Gatekeeper warnings may appear on first launch.
