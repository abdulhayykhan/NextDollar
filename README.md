# NextDollar

**Evidence-backed campaign budget decisions — built for HackerRank Orchestrate '26.**

NextDollar is an AI agent built for the HackerRank Orchestrate December '26 challenge, **"Are the Campaigns Working?"** It decides where a marketing agency's next dollar should go across 30 client campaigns and 500 decision cases: which ads to fund, for which audiences and placements, and how to split each case budget.

## Status

Validated local submission package prepared during Orchestrate '26. Nothing has been uploaded to HackerRank from this repository.

- Sample validation: 37/37 allocation sets, 36/37 booking order, 37/37 unallocated balances, 270/270 decision metrics.
- Scored run: 500 plans, 496 funded cases, 4 correctly unallocated cases, 584 allocation entries.
- Evaluator: 496 PASS, 4 WARN, 0 FAIL.
- Runtime: deterministic, 0 model calls, 0 tokens, $0 model cost.

The supplied challenge dataset, generated submission CSV, development transcript, and scored traces are intentionally not published in this repository.

## Setup

Python 3.10+; no required third-party dependencies. Pillow or ffmpeg,
when already present, enables still-image color scoring.

## Reproduce `output.csv`

From the repository root, with the supplied `dataset/` in place:

```bash
python3 code/main.py
```

This writes `output.csv` at the repository root (500 rows, exact required
header, compact single-line JSON, UTF-8 with LF endings).

Useful variants:

```bash
# Worked-sample check
python3 code/main.py --input dataset/sample_marketing_requests.csv \
    --output /tmp/sample_output_generated.csv

# Clean code.zip extract, dataset beside the extract
python3 main.py --dataset-dir ../dataset --output ../output.csv

# Per-case agent traces (JSONL) alongside the CSV
python3 code/main.py --trace-dir traces
```

## Evaluate

```bash
python3 code/evaluation/main.py
```

Writes `code/evaluation/evaluation.md` (one PASS/WARN/FAIL verdict per
scored case with reasons) and `code/evaluation/usage_report.md`
(model calls, tokens and cost for the final run: 0 / 0 / $0).

## Architecture

- `nextdollar/tools.py` — evidence retrieval tools: brief lookup,
  scopes, deliveries, latest outcome/secondary snapshots at the cutoff,
  current ad limits, A/B arms, video segments. Outcome and secondary rows
  are cumulative snapshots, so the latest qualifying report on or before
  `as_of` wins; operational-dashboard, planning-attribution and other
  explicitly non-qualifying exports do not replace a signed/final
  snapshot. A null count or numerator reported by the cutoff is
  *pending*, never zero, and future final reports are never read. An
  ad limit must be both reported and effective on or before `as_of`;
  a next-release limit effective after the cutoff does not authorize
  spend today.
- `nextdollar/metrics.py` — candidate construction per eligible
  (scope, ad) pair, primary metric per objective
  (`cost_per_outcome`, `net_value`, `max_confirmed_outcomes`), secondary
  rate and limit check, binding cap (scope cap vs current ad limit).
- `nextdollar/decision.py` — allocation. Base rule: rank
  secondary-passing placements by primary efficiency and greedily fill to
  the binding cap. Request-stated special terms override it: full-budget
  reservations priced by signed finance terms, indivisible signed blocks,
  signed per-unit contribution blocks, minimum confirmed outcomes, shared
  caps across two ads, placement-approval creative cues, bounded pending
  audits (fund only if the worst case still passes), fixed
  standalone/bundle booking options with combined and per-market
  secondary limits, signed artwork crop/blocking rules, peer/reference
  benchmark rejection, draft comparisons awaiting approval, and signed
  test-slot pricing/capacity/deadline feasibility from ad-limit notes,
  signed trafficking-handoff conditions for go-live variants, and
  signed placement sign-offs (artwork, copy, CTA and format) that clear
  only one supplied unit for a slot.
- `nextdollar/creative.py` — completed A/B findings pooled only over
  eligible-scope arm deliveries, proposed tests with decision rules and
  budget/deadline feasibility, draft-question tests, peer-inspired ideas
  (borrowed only as tests, never as benchmarks), signed crop
  recommendations, and creative recommendations grounded in copy or the
  strongest video segment.
- `nextdollar/agent.py` — plan assembly: allocations, decision
  metrics for every candidate considered, evidence references to the
  exact records relied on, and a rationale naming the funded placements,
  exclusions, pending results and unallocated balance.
- `evaluation/main.py` — independent evaluator: header/coverage, budget
  reconciliation, eligibility and caps, secondary limit, metrics
  recomputed from source reports, evidence existence and cutoff,
  creative/comparison structure.

## Comparisons

Completed comparisons are reported when the request asks about a test or
claim and a test covering candidate deliveries was reported by the cutoff;
arm findings report spend, qualifying outcomes, cost per outcome and the
secondary rate per arm. Proposed tests name the arms, the single varied
element, what stays fixed, and the decision rule; when the request prices
the test per arm (plus any setup fee), the plan reports the estimated
cost, the balance available after rollout, and whether it fits. Test
spend is never deducted from `unallocated_budget_usd`, which reflects
rollout allocations alone.

## Sample validation

Against the 37 worked samples the solver reproduces all 59 allocation
entries (ad, scope and amount), all 37 unallocated balances, and all 270
decision-metric values (primary, secondary value/status and limit check).
Allocation booking order matches in 36/37 cases; in the remaining case the
same two placements are funded for the same amounts in efficiency order.

## Costs and nondeterminism

None at runtime: 0 model calls, 0 tokens, $0, and byte-identical output
for identical inputs. See `evaluation/usage_report.md`.

## Limitations

- Request-text nuance is handled for the recurring stated terms above;
  one-off bespoke phrasing falls back to the base efficiency rule with
  settled evidence, which can miss a client-specific instruction.
- Creative recommendations use catalog copy, media type, playback
  windows and segment engagement. Still-image color conditions use
  measured brightness/green coverage when Pillow or ffmpeg is present;
  without an image decoder those color cues do not score.
- Peer ads are never funded and peer performance is not used as a
  benchmark; peer creative ideas are only suggested as tests.
- Secondary results still pending at the cutoff block funding unless the
  request itself bounds the worst case inside the limit.
