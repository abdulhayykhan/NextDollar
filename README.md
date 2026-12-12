# NextDollar

**NextDollar - evidence-backed campaign budget decisions**

Built for HackerRank Orchestrate '26, the December-26 challenge “Are the Campaigns Working?”

A deterministic, tool-based campaign-planning agent. It retrieves the
campaign brief, case scopes, deliveries, outcome/secondary reports, ad
limits, A/B tests and video-segment evidence for each request, computes the
primary and secondary metrics from settled evidence at the request's
`as_of` cutoff, and allocates the budget to the strongest eligible
placements inside their caps.

No model is called at runtime. The core solver is Python standard
library only; still-image color checks use Pillow when available, with
ffmpeg as a brightness fallback, and simply do not score when neither
decoder is present. A run is reproducible at zero token cost. Creative and comparison
recommendations are generated from the request text plus catalog copy,
media type and video-segment engagement, never from unsupported claims.

## Setup

Python 3.10+; no required third-party dependencies. Pillow or ffmpeg,
when already present, enables still-image color scoring.

## Repository layout

```text
main.py                  solver entry point
nextdollar/              agent package (tools, metrics, decision, creative)
evaluation/              independent evaluator and its reports
```

The HackerRank submission `code.zip` contains this same layout.

## Reproduce `output.csv`

The supplied dataset is not included in this repository. With `dataset/`
placed beside this repository, run from the repository root:

```bash
python3 main.py --dataset-dir ../dataset --output ../output.csv
```

If `dataset/` is placed in the repository root instead, plain
`python3 main.py` works with the defaults. Either way the output has
500 rows, the exact required header, compact single-line JSON, and
UTF-8 with LF endings.

Useful variants:

```bash
# Worked-sample check
python3 main.py --dataset-dir ../dataset \
    --input ../dataset/sample_marketing_requests.csv \
    --output /tmp/sample_output_generated.csv

# Per-case agent traces (JSONL) alongside the CSV
python3 main.py --dataset-dir ../dataset --output ../output.csv \
    --trace-dir /tmp/nextdollar-traces
```

## Evaluate

```bash
python3 evaluation/main.py --dataset-dir ../dataset --output ../output.csv
```

Writes `evaluation/evaluation.md` (one PASS/WARN/FAIL verdict per
scored case with reasons) and `evaluation/usage_report.md`
(model calls, tokens and cost for the final run: 0 / 0 / $0).
Current evaluator result: 496 PASS, 4 WARN, 0 FAIL out of 500 cases.

## Architecture

- `nextdollar/tools.py`: evidence retrieval tools: brief lookup,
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
- `nextdollar/metrics.py`: candidate construction per eligible
  (scope, ad) pair, primary metric per objective
  (`cost_per_outcome`, `net_value`, `max_confirmed_outcomes`), secondary
  rate and limit check, binding cap (scope cap vs current ad limit).
- `nextdollar/decision.py`: allocation. Base rule: rank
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
- `nextdollar/creative.py`: completed A/B findings pooled only over
  eligible-scope arm deliveries, proposed tests with decision rules and
  budget/deadline feasibility, draft-question tests, peer-inspired ideas
  (borrowed only as tests, never as benchmarks), signed crop
  recommendations, and creative recommendations grounded in copy or the
  strongest video segment.
- `nextdollar/agent.py`: plan assembly: allocations, decision
  metrics for every candidate considered, evidence references to the
  exact records relied on, and a rationale naming the funded placements,
  exclusions, pending results and unallocated balance.
- `evaluation/main.py`: independent evaluator: header/coverage, budget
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

Against the 37 worked samples the solver reproduces all 37 allocation
sets (59 entries with ad, scope and amount), all 37 unallocated balances,
and all 270 decision-metric values (primary, secondary value/status and
limit check), so 37/37 allocation sets and 270/270 metrics match.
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

Built by [Abdul Hayy Khan](https://abdulhayykhan.dev) for HackerRank Orchestrate '26.
