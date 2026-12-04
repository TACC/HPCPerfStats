# React JS rule: dropped mentions

Historical record, 2026-12-04. Not maintained.

The Claude-only migration deleted `react-js-cursor-rule.mdc` (plan decision D6). Its project laws moved into `.claude/rules/react-next-ts-cursor-rule.md`; two file names in them no longer exist (the SPA is TypeScript) and left the rule under the dead-names policy (operator 2026-12-04). The laws stay. Original text:

- See **`frontend-naming-incremental.mdc`** for the canonical table of legacy SPA files mapped to `Page*` filenames and the guardrails for those renames. For any other short-named component (for example `ExtendedSearch.jsx`), apply the same discipline when touched: align naming and structure within the task scope (component + imports + tests), and do not perform broad repo-wide renames unless explicitly requested.
- Use **`BokehEmbed`** (`hpcperfstats/site/frontend/src/components/BokehEmbed.jsx`) for every Bokeh `json_item` from the API; do not call `Bokeh.embed.embed_item` directly from page components unless there is a documented exception.

`ExtendedSearch.jsx` is now `src/components/ExtendedSearch.tsx`; `BokehEmbed.jsx` is now `src/components/BokehEmbed.tsx`.
