# Evidence review and verification lab

[Program](README.md) · [Measurement protocol](protocol.md) · [Test cases](cases.csv)

## What people have actually tested

Review date 2026-12-11. These are reports from the browser projects and developer documentation. Vendor findings are useful for designing controls. No independent paired comparison of these exact slim Windows artifacts was identified in this review. Record commit IDs and archive the permitted methodology before relying on mutable upstream pages in a release decision.

| Evidence | What the source evaluates | How MossDL should use it |
|---|---|---|
| [CamouBench, November 28](https://camoufox.com/antibot-benchmark/) | Vendor comparative study, five trials per site and browser on one connection, with site exclusions and uneven OS coverage. Includes different editions. No equivalent Clearcote control | Record sample size, exclusions and exact edition. Results cannot establish a production success probability for our packages. Do not carry forward its live targets |
| [Camoufox CI](https://github.com/daijro/camoufox/blob/main/ci/README.md) and [contribution guide](https://github.com/daijro/camoufox/blob/main/CONTRIBUTING.md) | Binary and package checks, automation compatibility, contexts, memory growth and platform coverage. Some jobs have external dependencies | Borrow the separation of smoke, package, memory and isolation suites. Recheck font-dependent rendering after slimming. Record skipped checks on forks |
| [Clearcote regression gate](https://github.com/clearcotelabs/clearcote-browser/blob/main/docs/STEALTH-COHERENCE.md) | An offline consistency regression check comparing a browser to itself. A normal reference browser can also pass | Classify this as internal engine QA. It does not show whether an external service accepts a request or whether a user can finish a challenge |
| [Clearcote public tracker](https://github.com/clearcotelabs/clearcote-tracker#benchmark-strict-rules) | Vendor-hosted cloud browser availability checks. Its site list and observed availability change over time | Separate cloud and local products. Loading a page is a different outcome from completing a download, rendering a widget or obtaining a valid server decision |
| [Clearcote project](https://github.com/clearcotelabs/clearcote-browser) and [Camoufox project](https://github.com/daijro/camoufox) | Upstream build, launcher, patch and distribution context | Pin edition, binary provenance and driver separately. Wrapper version alone cannot identify an engine |
| [Web Platform Tests](https://web-platform-tests.org/running-tests/from-local-system.html) | Standards behavior with a local test server and browser-dependent support | Pin a local subset for DOM, fetch, redirects, storage, workers, fonts and media. Record legitimate differences from full parent builds. Use as a compatibility control |

**Evidence ranking.** A reproduced controlled measurement of our pinned artifact outranks a public claim about another edition. Preserve vendor attribution, test date, version, sample count, metric, exclusions and conflicts of interest. Label missing data unknown. Do not average rankings with different denominators. The program does not assign an “undetectable” grade.

## Separate three verification environments

1. **Offline owned fixtures.** A small local site displays synthetic wait, confirmation, failure and cancellation flows and returns deterministic server decisions. Test browser rendering and MossDL behavior. Fixtures own their state and synthetic downloads. They must never change production challenge logic or produce a token valid elsewhere.
2. **Official test modes.** Optional networked suite, explicit lab configuration, owned development hostname, provider-supported test credentials, separated app and server configs, allowlisted dependencies and no production accounts. Never embed secrets in clients, source or reports. If a prerequisite is missing, record a blocked case and run the offline equivalent under a different ID.
3. **Human review.** A consenting tester works through an owned staging flow using the supported visible UI and accessible alternatives. Record whether the person could complete, decline or recover and whether MossDL resumed the correct operation. No captured challenge material, automatic solving, paid services, production target probing or attempts to defeat third-party controls.

Test modes simulate specific outcomes. A forced pass tests the handling of success. A forced denial correctly handled is also a pass. Neither estimates real-world CAPTCHA solving or anti-bot effectiveness.

## Provider coverage and limitations

| Family | Approved environment and cases | Interpretation |
|---|---|---|
| [Cloudflare Turnstile](https://developers.cloudflare.com/turnstile/troubleshooting/testing/) | Visible and invisible official success/failure modes, interactive handoff and duplicate response. Exercise [client errors](https://developers.cloudflare.com/turnstile/troubleshooting/client-side-errors/error-codes/) with synthetic timeout, configuration and blocked frame cases | Dummy validation has limitations around hostname and custom fields. Test the application's binding rules independently on the local contract server. This does not test managed site challenges |
| [hCaptcha](https://docs.hcaptcha.com/) | Test pair on a supported development hostname. Check accepted and invalid server outcomes. Model expiration, cancellation and widget load errors offline | The test pair can succeed without an actual puzzle. Avoid localhost and 127.0.0.1 for the networked integration |
| [reCAPTCHA v2](https://developers.google.com/recaptcha/docs/faq) | Documented always-pass testing configuration. Include visible checkbox and supported invisible rendering. Test denials and missing results locally | A valid test response says nothing about difficulty or real-world acceptance |
| [reCAPTCHA v3](https://developers.google.com/recaptcha/docs/faq) | Isolated test project if available. Run deterministic accept, manual review and deny responses at the owned application boundary | Staging traffic is unrepresentative. No browser score ranking or inference from numeric test scores |
| [Google Cloud reCAPTCHA](https://docs.cloud.google.com/recaptcha/docs/faq) | Dedicated test keys where available for fixed decisions and unsolvable outcomes. Confirm correct terminal state and alternate assistance | Separate cloud project and quota. Record exactly which integration was exercised |
| [Friendly Captcha v2](https://developer.friendlycaptcha.com/docs/v2/getting-started/verify) | Local contract for valid, invalid, expired, duplicate and transport-error responses. Optional owned integration after provisioning | Inspect the fixture server's semantic outcome independently of HTTP success |
| [AWS WAF CAPTCHA](https://docs.aws.amazon.com/waf/latest/developerguide/waf-js-captcha-api.html) | Offline callback and failure fixtures. Real integration only in an explicitly provisioned owned staging environment with authorized domains | Local callbacks do not validate the managed service. Record configuration and cost limits separately |
| Other proprietary or site-specific systems | Offline generic interstitial, waiting, blocked access, retry later, unsupported widget, image/audio alternative, text input, drag control, multi-step and redirect fixtures | No product-level coverage claim without a documented vendor test arrangement. No external target list |

**Fixture contract.** Each synthetic scenario has a known initial state, allowed events, deadline, expected server decision, expected app action and teardown assertion. Every invocation gets a fresh request and context. The owned server alone can release the synthetic file after a valid local decision. A browser click or widget callback is insufficient. Test change of page, duplicate event, request cancellation and delayed result after a new task begins.

### Expected transitions

| Stimulus | Observable result | Failure to catch |
|---|---|---|
| Prompt requested | Correct task or Explore request enters waiting state. User sees the reason and an accessible action | Taskless prompt attributed to another download |
| User closes, declines or times out | Explicit status, context closed, no surprise retry or hidden external submission | Background request continues after decline |
| Provider returns an error | Explain recoverable versus terminal failure. Retry only through the supported flow | Infinite loop or unconditional success on HTTP 200 |
| Server accepts | Resume exactly one original operation, validate fixture file checksum, clear prompt | Wrong file, duplicate queue entry or stale success |
| Server rejects or expires | No file released. Offer fresh authorized attempt where supported | Stale approval accepted as current |
| Network route disappears | Record route failure and stop that request | Direct traffic escaping chosen route |
| App restarted mid-prompt | Show unresolved task with a fresh user action when needed | Restoring an expired sensitive response |

### Human and accessibility checks

- Run keyboard-only traversal, screen reader, focus restoration, Escape, resize, high contrast, reduced motion, 200% zoom, RTL and CJK. A verification window must not steal focus from another active user prompt.
- Follow [WAI modal dialog behavior](https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/) and [status message guidance](https://www.w3.org/WAI/WCAG22/Understanding/status-messages.html). Announce changes once, expose recovery actions and preserve the user's place after return.
- For a synthetic non-text challenge give purpose text and alternatives across sensory modes per [WCAG 1.1.1](https://www.w3.org/WAI/WCAG22/Understanding/non-text-content.html). For authentication evaluate [accessible authentication](https://www.w3.org/WAI/WCAG22/Understanding/accessible-authentication-minimum.html). Audio transcription alone can still impose cognitive load. Record provider-imposed barriers separately and offer a supported alternative if one exists.
- Separate human wait, prompt visibility and engine work. Use counterbalanced build order and anonymous task counts. Report completion, abandonment, unexpected repeat prompts and recovery. Never retain identity, screen recordings or challenge answers.

### Data boundary and audit

Use synthetic accounts and distinct test credentials. Disable third-party solver and transcription integrations in the lab. Use an ephemeral profile per request. A request that opts out must create zero external solver traffic. Verify by destination category counters within the isolated lab. No logging of URLs with parameters, cookies, credentials, tokens, raw IPs, raw fingerprints, CAPTCHA data, HTML, HAR, screenshots or personal paths. Use categorical failure IDs, build IDs, request correlation, durations and counts. Apply [OWASP logging guidance](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html).

Before sharing a result, inject synthetic secret canaries into test inputs and fail the report if any appear. Purge ephemeral state on exit and crash recovery. Proposed retention is 14 days for sanitized trial records and versioned aggregate tables for accepted releases. Review [the app privacy disclosure](../PRIVACY.md) before any new external endpoint or distributed artifact is introduced.

## Coverage reporting

For each case and candidate, distinguish exercised offline, exercised in official test mode, exercised by a person, unsupported, blocked, invalid and unrun. Keep a separate verdict field. Publish numerator, denominator and reason for missing evidence. The case register defines **planned coverage**. A row is never proof of execution.
