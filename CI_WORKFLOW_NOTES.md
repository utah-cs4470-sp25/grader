# Grader CI Workflow Notes

## Current Contract (Must Keep Working)
- Student workflows call the grader from CI after `make compile`.
- Existing shape is matrix by `part` and runs each part separately.
- Grader must provide an interface that exits nonzero on failures.

## Interface Direction
- Prefer Python CLI as primary interface, not Makefile.
- Keep a tiny Makefile shim only if backward compatibility is needed.

## Config Direction
- Use `homeworks.toml` as source of truth.
- Keep schema easy to edit mid-semester by instructors.
- Current schema:
  - `current = "hw2"`
  - homework key like `[hw2]`
  - parts as repeated `[[hw2.parts]]`

## Test Discovery Direction
- Resolve tests from config dynamically.
- Part path in config is folder name only (e.g., `lexer-tests1`).
- Runtime resolution is `<tests-root>/<homework>/<part-path>`.
- Only `*.jpl` files are test inputs.
- `diff` mode infers expected file as `<test>.expected`.

## Reporting Direction
- Primary CI success/failure signal: process exit code.
- Student-facing feedback: write concise summary to `GITHUB_STEP_SUMMARY`.
- Do not parse scores from Step Summary programmatically.

## Programmatic Score Collection
- Preferred for machine reads: `GITHUB_OUTPUT` (single-job case).
- For matrix aggregation, artifacts are the usual method.
- If avoiding artifacts, either:
  - keep matrix and accept human-only per-part summaries, or
  - use a single grading job to compute overall machine-readable totals.

## Deferred
- Final decision on matrix aggregation strategy without artifacts.
- Full runner implementation and mode coverage beyond current dry-run.
