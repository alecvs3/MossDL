# MossDL v0.3.2

## Fixes

- **No more dark box at the right end of table headers:** on Windows with the glass (Mica/Acrylic) window backdrop, the untitled row-actions header cell repeated the header's translucent tint, which showed as a darker block over the last column titles whenever a table was wider than the window (Downloads, Explore, History, Proxies, VPN Locations). That cell no longer paints anything, so the titles stay visible.
- **Downloads filter icon:** the closed search icon no longer sits on a solid square, and the open filter field uses the header's frosted glass tint instead of an opaque fill.

## Signing & Verification

- Installers are signed for in-app update verification (`SHA256SUMS.txt` included). Windows Authenticode and macOS notarization are not configured yet, so SmartScreen/Gatekeeper warnings may appear on first launch.
