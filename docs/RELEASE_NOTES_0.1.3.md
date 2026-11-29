# MossDL v0.1.3

## Search

- **Explore:** a search box beside the address bar, above the filters. It matches names, addresses, sites, types and tags on files, links and pages, and takes filters such as `type:video`, `size:>500mb`, `host:`, `is:queued` and `-word`.
- **Settings:** search every setting, shortcut, theme and plugin. Results open the row, and simple settings can be switched in place.

## Downloads list

- Columns fit the window. Widths saved in a large window no longer push columns off the edge of a smaller one, and less important columns drop out when the window is very narrow.

## System tray

- The tray shows the app icon instead of an empty slot.
- New tray items: add a download, pause all, resume all, open the download folder, and go to Explore, History or Settings.

## Fixes

- A right-click opens one menu, at the pointer. Explore could show two, and menus opened out of place when the interface was scaled.
- Open menus keep keyboard focus while downloads update.
- The Delete key asks before removing downloads. It could remove them before the question appeared. Enter on Cancel now cancels.
- Shortcuts no longer act on the list behind an open dialog.
- Text fields have the normal cut, copy and paste menu.
- Ticking a group in a filtered Explore list takes only the files shown.
- The Timeout setting shows and saves the right value, and settings with an unlisted value no longer display a different one.
- "Don't ask me again" when clearing finished downloads can be turned back on in Settings.

## Signing

Installers are signed for in-app update verification. Windows Authenticode signing is not configured yet, so SmartScreen may show a warning.
