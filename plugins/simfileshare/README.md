# SimFileShare Plugin

Resolves `simfileshare.net` (`/download/<id>/`, `/filedetails/<id>/`) and `simfil.es/<id>` short URLs into verified direct download items.

- Fast-paths direct redirects to `cdn.simfileshare.net`.
- Falls back to parsing `/filedetails/<id>/` HTML when a landing page is served.
- Verifies binary content via `Range: bytes=0-511`, `Content-Type`, and `has_html_prefix`.
- Raises `NeedsUser` / `NeedsCaptcha` on CAPTCHA or WAF gates.
