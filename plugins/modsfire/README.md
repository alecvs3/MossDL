# ModsFire Plugin

Resolves `modsfire.com` file pages (`/<id>` and `/d/<id>`) into verified direct download items.

- Extracts the `/d/<id>` handoff link and filename metadata from landing HTML.
- Verifies binary content via `Range: bytes=0-511`, `Content-Type`, and `has_html_prefix`.
- Raises `NeedsUser` / `NeedsCaptcha` on CAPTCHA, Cloudflare, or countdown gates.
