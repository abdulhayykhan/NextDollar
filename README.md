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

Python 3.10+; no required third-party dependencies. For exact
still-image color scoring reproduction, install the pinned optional
dependency with `pip install -r requirements.txt` (Pillow 10.2.0).
Without Pillow, ffmpeg is used as a brightness fallback when present;
measured across all 60 supplied stills, the two decoders differ by at
most 1.2 gray levels of mean brightness. With neither decoder, color
cues do not score and color-conditioned variant choices can differ.

## Repository layout

```text
main.py                  solver entry point
app/                     agent package (tools, metrics, decision, creative)
evaluation/              evaluator and its reports
tests/                   standard-library test suite
requirements.txt         optional pinned Pillow for exact image scoring
```

The HackerRank submission `code.zip` contains this same layout, plus
per-case agent traces under `traces/`.

## Reproduce `output.csv`

The supplied dataset is not included in this repository. With
`dataset/` placed beside this repository, run from the repository
root:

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
    --trace-dir /tmp/traces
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

- `app/tools.py`: evidence retrieval tools: brief lookup,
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
- `app/metrics.py`: candidate construction per eligible
  (scope, ad) pair, primary metric per objective
  (`cost_per_outcome`, `net_value`, `max_confirmed_outcomes`), secondary
  rate and limit check, binding cap (scope cap vs current ad limit).
- `app/decision.py`: allocation. Base rule: rank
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
- `app/creative.py`: completed A/B findings pooled only over
  eligible-scope arm deliveries, proposed tests with decision rules and
  budget/deadline feasibility, draft-question tests, peer-inspired ideas
  (borrowed only as tests, never as benchmarks), signed crop
  recommendations, and creative recommendations grounded in copy or the
  strongest video segment.
- `app/agent.py`: plan assembly: allocations, decision
  metrics for every candidate considered, evidence references to the
  exact records relied on, and a rationale naming the funded placements,
  exclusions, pending results and unallocated balance.
- `evaluation/main.py`: evaluator: header/coverage, budget
  reconciliation, eligibility and pair/scope/shared caps, secondary
  limit, metric fields and values, evidence existence, case
  relevance, duplication and cutoff, creative/comparison structure.
  Spend, outcome, and secondary totals are recomputed through a
  second aggregation path over the raw delivery and report indexes,
  separate from the solver candidate builder. It cannot verify
  hidden labels, bespoke intent interpretation, or creative truth.
- `tests/test_nextdollar.py`: standard-library test suite, see Tests.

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

## Tests

Standard library only, from the code root or repository root:

```bash
python3 -m unittest discover -s tests -v
```

The suite covers the `as_of` cutoff with synthetic future-dated
reports, pending versus measured zero, future-effective ad limits,
exact sample agreement (37 allocation sets, 270 decision metrics, 37
unallocated balances), budget reconciliation, eligibility, caps and
secondary limits over all 500 scored plans, and evaluator mutation
checks proving the evaluator catches broken budgets, future evidence,
ineligible allocations, split-allocation cap breaches, duplicate or
malformed evidence, and wrong metric values. Dataset-dependent tests
locate the supplied dataset through `NEXTDOLLAR_DATASET`, `./dataset`,
or `../dataset`, and skip with a clear message in a bare clone.

## Design decisions

- **Deterministic agent, no runtime model.** The decision rules are
  fully determined by the brief, scopes, settled reports, limits, and
  stated request terms, so a model call would add cost, latency, and
  nondeterminism without adding evidence. The agent behavior is in
  the tool use: retrieve evidence at the cutoff, build candidates,
  check the secondary limit, allocate, recommend creative and tests,
  and cite every record relied on. Coding-assistant usage during
  development is recorded in the transcript, not hidden.
- **Greedy allocation by efficiency.** Placements passing the
  secondary limit are ranked by primary efficiency and filled to the
  binding cap. This matches the worked samples exactly and keeps
  every funded dollar explainable. It is not a global optimizer: a
  knapsack-style search could occasionally fund a different mix, but
  it would break sample agreement and make rationales harder to
  defend placement by placement.
- **Leave budget unallocated when evidence does not support spend.**
  Pending secondary results, failed limits, blocked artwork, and
  non-positive projected net value all block funding. Forcing spend
  to exhaust a budget would contradict the client objective.
- **Stated terms override the base rule.** Signed finance terms,
  placement sign-offs, trafficking handoffs, fixed booking options,
  and similar client instructions in the request or limit notes are
  treated as constraints, not hints. This is the largest and most
  bespoke part of the code, and the main overfitting risk, which is
  why sample agreement and mutation tests guard it.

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
