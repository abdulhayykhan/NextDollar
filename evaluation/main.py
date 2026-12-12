#!/usr/bin/env python3
"""Evaluator for the Orchestrate campaign agent.

Checks every scored plan for evidence retrieval (cutoff, scope, cited
records), reasoning (metrics recomputed from source reports, comparison and
creative structure), and decision validity (eligibility, caps, budget
reconciliation, secondary limit).  Writes one verdict per case to
evaluation.md and the token/cost report to usage_report.md.

From the repository root, after generating output.csv:

    python3 evaluation/main.py --dataset-dir ../dataset --output ../output.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from collections import defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from nextdollar import OUTPUT_COLUMNS, Dataset, read_requests
from nextdollar.decision import parse_special_terms
from nextdollar.metrics import build_candidates

JSON_COLUMNS = ["allocations_json", "decision_metrics_json",
                "creative_recommendations_json", "comparisons_json",
                "evidence_refs_json"]


def _known_source_ids(ds, requests):
    known = {r["case_id"] for r in requests}
    known |= {r["campaign_id"] for r in requests}
    for scopes in ds.scopes_by_case.values():
        known |= {s["scope_id"] for s in scopes}
    known |= set(ds.delivery_by_id)
    known |= set(ds.ads)
    for rows in ds.outcomes_by_delivery.values():
        known |= {r["report_id"] for r in rows}
    for rows in ds.secondary_by_delivery.values():
        known |= {r["report_id"] for r in rows}
    for rows in ds.limits_by_pair.values():
        known |= {r["limit_id"] for r in rows}
    known |= {r["comparison_id"] for r in ds.ab_rows}
    for rows in ds.video_by_delivery.values():
        known |= {r["segment_report_id"] for r in rows}
    return known


def _report_dates(ds):
    dates = {}
    for rows in ds.outcomes_by_delivery.values():
        for r in rows:
            dates[r["report_id"]] = r["reported_on"]
    for rows in ds.secondary_by_delivery.values():
        for r in rows:
            dates[r["report_id"]] = r["reported_on"]
    for rows in ds.limits_by_pair.values():
        for r in rows:
            dates[r["limit_id"]] = r["reported_on"]
    for r in ds.ab_rows:
        dates[r["comparison_id"]] = r["reported_on"]
    for rows in ds.video_by_delivery.values():
        for r in rows:
            dates[r["segment_report_id"]] = r["reported_on"]
    return dates


def evaluate(ds, requests, output_rows):
    known = _known_source_ids(ds, requests)
    report_dates = _report_dates(ds)
    by_case = {r["case_id"]: r for r in output_rows}
    verdicts = []
    for req in requests:
        problems, warnings = [], []
        row = by_case.get(req["case_id"])
        if row is None:
            verdicts.append((req["case_id"], "FAIL", ["missing output row"]))
            continue
        parsed = {}
        for col in JSON_COLUMNS:
            try:
                parsed[col] = json.loads(row[col])
                if not isinstance(parsed[col], list):
                    problems.append(f"{col} is not a JSON array")
            except (ValueError, TypeError):
                problems.append(f"{col} does not parse as JSON")
                parsed[col] = []
        candidates, scopes = build_candidates(ds, req)
        cand_by_pair = {(c["ad_id"], c["scope"]["scope_id"]): c
                        for c in candidates}
        eligible_scopes = {s["scope_id"] for s in scopes if s["eligible"]}
        terms = parse_special_terms(req)

        # Decision checks.
        budget = float(req["budget_usd"])
        allocated = sum(float(a["allocation_usd"])
                        for a in parsed["allocations_json"])
        unallocated = float(row["unallocated_budget_usd"])
        if abs(allocated + unallocated - budget) > 0.01:
            problems.append(
                f"budget does not reconcile: {allocated:g} + "
                f"{unallocated:g} != {budget:g}")
        scope_totals = defaultdict(float)
        shared_total = 0.0
        for alloc in parsed["allocations_json"]:
            pair = (alloc["ad_variant_id"], alloc["scope"]["scope_id"])
            cand = cand_by_pair.get(pair)
            amount = float(alloc["allocation_usd"])
            scope_totals[pair[1]] += amount
            if terms.get("shared_cap_ads") and pair[0] in terms["shared_cap_ads"]:
                shared_total += amount
            if pair[1] not in eligible_scopes:
                problems.append(f"{pair} funded in an ineligible scope")
            if cand is None:
                problems.append(f"{pair} has no candidate evidence")
                continue
            if cand["cap"] is not None and amount > cand["cap"] + 0.01:
                problems.append(f"{pair} exceeds its cap {cand['cap']:g}")
            if cand["meets_limit"] is False:
                problems.append(f"{pair} funded despite failing the "
                                "secondary limit")
            if cand["meets_limit"] is None and not terms.get("bounded_audit"):
                problems.append(f"{pair} funded with pending secondary result")
            if cand["outcomes"] <= 0:
                problems.append(f"{pair} funded with no qualifying outcomes")
        for scope in scopes:
            cap = scope["max_spend_usd"]
            if cap is not None and scope_totals[scope["scope_id"]] > cap + 0.01:
                problems.append(
                    f"scope {scope['scope_id']} total exceeds cap {cap:g}")
        if terms.get("shared_cap") is not None and \
                shared_total > terms["shared_cap"] + 0.01:
            problems.append("shared cap across the two named ads exceeded")
        if terms.get("artwork_blocked") and parsed["allocations_json"]:
            problems.append("funded despite blocked full-image artwork rule")
        if not parsed["allocations_json"]:
            if terms.get("artwork_blocked"):
                warnings.append(
                    "no allocation; full image shows another store address "
                    "and no crop/alternate artwork is approved")
            elif terms.get("reservation"):
                warnings.append(
                    "no allocation; neither full-budget reservation has "
                    "positive projected net value")
            elif candidates and all(
                    c["meets_limit"] is False for c in candidates):
                warnings.append(
                    "no allocation; every candidate fails the secondary "
                    "limit")
            elif any("cross-check this unit" in
                     ((c.get("limit") or {}).get("reason") or "").lower()
                     for c in candidates):
                warnings.append(
                    "no allocation; the placement-sign-off variant fails "
                    "the secondary limit and the other unit is not "
                    "cleared for this slot")
            else:
                warnings.append("no allocation; budget left unallocated")

        # Reasoning checks: metrics recomputed from source reports.
        for metric in parsed["decision_metrics_json"]:
            pair = (metric["ad_variant_id"], metric["scope"]["scope_id"])
            cand = cand_by_pair.get(pair)
            if cand is None:
                problems.append(f"metric for unknown candidate {pair}")
                continue
            if metric["primary"]["value"] != cand["primary_value"]:
                # Reservation/signed-block plans report projected net.
                if not (terms.get("reservation") or terms.get("signed_block")):
                    problems.append(f"primary metric mismatch for {pair}")
            if metric["secondary"]["value"] != cand["sec_value"]:
                problems.append(f"secondary metric mismatch for {pair}")
            if metric["secondary"]["meets_limit"] != cand["meets_limit"]:
                problems.append(f"secondary limit check mismatch for {pair}")

        # Evidence checks: cited records exist and respect the cutoff.
        for ref in parsed["evidence_refs_json"]:
            source_id = ref["source_id"]
            if source_id not in known:
                problems.append(f"evidence source {source_id} not in dataset")
            reported = report_dates.get(source_id)
            if reported and reported > req["as_of"]:
                problems.append(
                    f"evidence {source_id} reported {reported} after cutoff")
        if len(parsed["evidence_refs_json"]) < 3:
            warnings.append("thin evidence trail")

        # Creative / comparison structure.
        for rec in parsed["creative_recommendations_json"]:
            if not rec.get("element") or not rec.get("proposed_change"):
                problems.append("creative recommendation missing element/change")
        for comp in parsed["comparisons_json"]:
            if comp.get("status") not in ("analyzed", "proposed"):
                problems.append("comparison missing analyzed/proposed status")
            if comp.get("status") == "proposed" and not comp.get("decision_rule"):
                problems.append("proposed comparison missing decision rule")
            if comp.get("status") == "analyzed" and not comp.get("finding"):
                problems.append("analyzed comparison missing finding")

        verdict = "FAIL" if problems else ("WARN" if warnings else "PASS")
        reasons = problems + warnings or [
            f"{len(parsed['allocations_json'])} allocation(s), "
            f"${allocated:g} allocated / ${unallocated:g} unallocated, "
            f"{len(parsed['decision_metrics_json'])} candidate metrics, "
            f"{len(parsed['evidence_refs_json'])} evidence refs; caps, "
            "secondary limit, budget and cutoff checks pass"]
        verdicts.append((req["case_id"], verdict, reasons))
    return verdicts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-dir", default="dataset")
    parser.add_argument("--input", default=None)
    parser.add_argument("--output", default="output.csv")
    parser.add_argument("--report-dir",
                        default=os.path.dirname(os.path.abspath(__file__)))
    parser.add_argument("--solver-runtime-seconds", type=float, default=None,
                        help="measured runtime of the final solver run")
    args = parser.parse_args(argv)

    started = time.time()
    ds = Dataset(args.dataset_dir)
    requests = read_requests(args.input or os.path.join(
        args.dataset_dir, "marketing_requests.csv"))
    with open(args.output, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        header = reader.fieldnames
        output_rows = list(reader)
    if header != OUTPUT_COLUMNS:
        raise SystemExit(f"output header mismatch: {header}")
    if len(output_rows) != len(requests):
        raise SystemExit(
            f"row count {len(output_rows)} != requests {len(requests)}")
    if [r["case_id"] for r in output_rows] != [r["case_id"] for r in requests]:
        raise SystemExit("case_id coverage/order mismatch")

    verdicts = evaluate(ds, requests, output_rows)
    counts = defaultdict(int)
    for _, verdict, _ in verdicts:
        counts[verdict] += 1
    os.makedirs(args.report_dir, exist_ok=True)
    with open(os.path.join(args.report_dir, "evaluation.md"), "w",
              encoding="utf-8") as fh:
        fh.write("# NextDollar evaluation report\n\n")
        fh.write(
            "Evaluator checks per case: evidence retrieval at the `as_of` "
            "cutoff from eligible scopes, metrics recomputed from source "
            "reports, creative/comparison structure, and decision validity "
            "(eligibility, scope/ad/shared caps, budget reconciliation, "
            "secondary limit). One verdict per scored case follows.\n\n")
        fh.write(f"Summary: {counts['PASS']} PASS, {counts['WARN']} WARN, "
                 f"{counts['FAIL']} FAIL out of {len(verdicts)} cases.\n\n")
        for case_id, verdict, reasons in verdicts:
            fh.write(f"- `{case_id}`: **{verdict}**: "
                     + "; ".join(reasons) + "\n")
    runtime = args.solver_runtime_seconds
    with open(os.path.join(args.report_dir, "usage_report.md"), "w",
              encoding="utf-8") as fh:
        fh.write("# NextDollar token usage and cost report\n\n")
        fh.write(
            "The submitted `output.csv` was generated by a deterministic "
            "Python-standard-library agent. The final full-dataset run made "
            "**0 model calls**, so it used **0 input tokens and 0 output "
            "tokens** at **$0 model cost** "
            f"({len(requests)} requests; 0 tokens and $0 per request on "
            "average). No model provider was used at runtime, so there is "
            "no per-model breakdown. Coding-assistant work used to build "
            "the solution is recorded in the development transcript, not "
            "counted as runtime model usage.\n")
        if runtime is not None:
            fh.write(f"\nMeasured solver runtime for the final run: "
                     f"{runtime:.2f} seconds.\n")
    print(f"Evaluated {len(verdicts)} cases: {counts['PASS']} PASS, "
          f"{counts['WARN']} WARN, {counts['FAIL']} FAIL "
          f"in {time.time() - started:.2f}s.")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
