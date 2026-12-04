# Monitor and analysis architecture sync: measurement notes

Historical record, 2026-12-04. Not maintained.

These notes moved out of the rule `.claude/rules/monitor-analysis-architecture-sync.md` (ARM / Grace bullet) during the Claude-only rule condensing.
The rule keeps the figure and points here for the canary details.

- ARM / Grace, monitor 3.1 upgrade: instr/cycle rates step up at the upgrade (scaling fix for counter sharing).
  The step was measured about 3.3x on GB200 with `nvidia-powerd` in the Phase 1 canary, on node c122-018.
  GH200 / Grace-Grace were not measured.
