# ShareMods Plugin

Resolves `sharemods.com` XFileSharing two-stage POST-form file pages into verified direct download items.

- Extracts and submits `download1` / `download2` POST form fields cleanly.
- Verifies binary content via `Range: bytes=0-511`, `Content-Type`, and `has_html_prefix`.
- Detects CAPTCHA, Cloudflare, and countdown gates honestly and raises `NeedsUser` / `NeedsCaptcha`.
