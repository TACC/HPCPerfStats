# No CDN in production: dropped mentions

Historical record, 2026-12-04. Not maintained.

Two bullets of `no-cdn-in-production` cited `react-js-cursor-rule.mdc` (SPA CSP and third-party network use). The Claude-only migration deletes that rule (D6), so the citations left the rule under the dead-names policy (operator 2026-12-04); the laws in both bullets stay. Original text:

- Do not add new `script-src`, `style-src`, or `font-src` entries for arbitrary CDNs to ship a feature. If an API needs a new host, use `connect-src` (or document server-side-only calls) per `react-js-cursor-rule.mdc`, not asset CDNs.
- Complements `react-js-cursor-rule.mdc` (CSP and third-party network use): asset loads from CDNs are disallowed in production; API `connect-src` changes remain minimal and explicit.
