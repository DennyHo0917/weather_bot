# Temperature Docs

This directory contains both current runtime contracts and older research/design notes.

## Current Runtime Contract

These files are intended to match the code under `src/pm_path_arb/temperature/`:

1. `product-scope.md`
2. `strategy-spec.md`
3. `execution-policy.md`
4. `risk-policy.md`
5. `config-contract.md`
6. `runtime-modes.md`
7. `profit-engine.md`

## Key Truths

- Discovery is global-scan first; configured cities are an optional filter.
- Only same-day local events participate in the active runtime.
- The scheduler currently submits only risk-approved `buy_no` entry intents.
- Execution is not a strict maker-only system.
- Share-count sizing is the active position-size control.
- Reconciliation refreshes local state from venue observations and does not auto-pause trading.

## Research / Reference Docs

The remaining docs are useful for model design, alpha planning, architecture history, or migration context, but they are not the authoritative runtime contract.

Examples:

- `temperature-alpha-*`
- `architecture.md`
- `source-tree.md`
- `migration-plan.md`
- `adr/*`

Use them as reference, not as a source of truth when they conflict with the runtime-contract set above.
