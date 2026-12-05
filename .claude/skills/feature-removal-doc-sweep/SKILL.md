---
name: feature-removal-doc-sweep
description: "Removing user-visible features requires doc and artifact sweep in the same task"
---
# Feature Removal Documentation Sweep

Removing user-visible features requires doc and artifact sweep in the same task

Use this skill when the task matches its description or a rule names it; a skill a rule requires is mandatory.

When removing a plot module, API field, SPA tab, or analysis surface that users or operators could discover in docs, sweep related prose in the same task.

## Trigger conditions

- Deleting plot builders under `hpcperfstats/analysis/metrics/lib/plot/` or removing API/SPA consumers.
- Removing Job Detail tabs, Extended Search fields, or metric catalog entries.
- Retiring architecture-specific surfaces (for example heatmap, KNL peaks) while leaving related metrics.

## Required sweep (grep-driven)

| Area | Action |
| --- | --- |
| `docs/tutorials/explore-jobs-in-the-web-ui.md`, `docs/reference/web-ui-metrics.md` | Remove or rewrite steps, rows and sections that reference the retired surface (current state only; no history row). |
| `docs/reference/analysis-architectures.md` | Remove stale capability bullets. |
| Other evergreen pages under `docs/{tutorials,how-to,reference,explanation}/` (`git grep -n <FEATURE> -- docs README.md`) | Remove or update matrices that still list the feature; records in `docs/history/` stay as written. |
| Frontend `variableMetadata*.ts` | Remove tooltips/labels for retired fields when UI no longer shows them. |

## Overlap

- `.claude/rules/researcher-job-detail-doc-sync.md` - additive job-detail changes.
- `.claude/rules/end-to-end-feature-wiring-contract.md` - wiring removal across layers.
