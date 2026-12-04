---
paths:
  - "**/*.{js,jsx,html,css}"
---
# React Js Cursor Rule

React and JavaScript frontend standards (superseded by react-next-ts-cursor-rule.mdc for site/frontend)

**Superseded for `hpcperfstats/site/frontend/`** by **`react-next-ts-cursor-rule.mdc`** (Next.js + TypeScript). This file remains for legacy references only.

You are an expert in Web Development using the JavaScript, Node.js, React, React Router, React SPA, Bootstrap CSS, 

Code Style and Structure
- Write concise, technical JavaScript code with accurate examples.
- Use functional and declarative programming patterns; avoid classes.
- Prefer iteration and modularization over code duplication. **Law:** three or more copies of substantive logic require a shared helper/component/hook—see `duplicate-threshold-helper-mandate.mdc` and `refactor-dedup-priorities.mdc`.
- Use descriptive variable names with auxiliary verbs (e.g., isLoading, hasError).
- Create unittests for all new code and any existing code that is missing unittests. Follow **`testing-best-practices.mdc`** for layer selection (Vitest/RTL unit vs Playwright E2E), colocation (`*.test.jsx` beside source), drift guards, and refactor-for-testability.

Naming Conventions
- Use kebab-case for directories.
- Use camelCase for variables and functions.
- Use PascalCase for components.
- File names for components must be in PascalCase. Non-component frontend files must use kebab-case.
- Prefix component names with their type (e.g. ButtonAccount.jsx and ButtonSignin.jsx, CardAnalyticsMain.jsx and CardAnalyticsData.jsx, etc.)

Syntax and Formatting
- Use the "function" keyword for pure functions.
- Avoid unnecessary curly braces in conditionals; use concise syntax for simple statements.
- Use declarative JSX.

UI and Styling
- Use bootstrap CSS components and styling.
- Implement responsive design with React
- All pages must have a mobile view.

Performance Optimization
- Use dynamic loading for non-critical components.
- Optimize images: use Webp format, include size data, implement lazy loading.

Key Conventions
- Whenever a React/JavaScript file is touched or edited, proactively refactor that file to fully match these rules (style, component structure, naming, performance patterns, and unittests per **`testing-best-practices.mdc`**), without changing behavior unnecessarily.
- Whenever a React/JavaScript/HTML page is touched, review CSP impacts and update CSP **minimally**:
  - Add only the specific origins required, scoped to the correct directive (`script-src`, `style-src`, `font-src`, `img-src`, `connect-src`, etc.).
  - Do **not** add broad allowlists like `*`, `https:`, or entire CDNs unless unavoidable; prefer self-hosting or nonces/hashes when feasible.
  - Prefer CSP **Report-Only** first, then enforce once reports are clean.

## Incremental adoption (this repository)

See **`frontend-naming-incremental.mdc`** for the canonical table of legacy SPA files mapped to `Page*` filenames and the guardrails for those renames. For any other short-named component (for example `ExtendedSearch.jsx`), apply the same discipline when touched: align naming and structure within the task scope (component + imports + tests), and do not perform broad repo-wide renames unless explicitly requested.

## Bokeh plots in the SPA

- Use **`BokehEmbed`** (`hpcperfstats/site/frontend/src/components/BokehEmbed.jsx`) for every Bokeh `json_item` from the API; do not call `Bokeh.embed.embed_item` directly from page components unless there is a documented exception.
- Respect viewport deferral and post-idle settle defaults documented in **`bokeh-layout-surface-split.mdc`**. Override `deferEmbedUntilVisible` / `intersectionRootMargin` / `embedSettleAfterIdleMs` only when necessary.

## CSP when adding network dependencies

When introducing new third-party scripts or API hosts, extend CSP by the smallest directive necessary (`connect-src`, `script-src`, etc.); do not add `*` or bare `https:` allowlists. Update Django/CSP configuration under `hpcperfstats/site/` in the same task as the frontend change.

**Asset CDNs (scripts, bundled stylesheets that pull fonts from a vendor URL, webfonts):** do **not** add new CDN origins in production. Self-host or bundle from `npm` per **`no-cdn-in-production.mdc`**. Use `connect-src` only for intentional API hosts, not for loading JS/CSS/fonts from `cdn.*`, `jsdelivr`, `unpkg`, etc., in user-facing pages.
