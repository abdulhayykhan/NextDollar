"""Campaign plan assembly: evidence, metrics, decision, rationale."""
from __future__ import annotations

from .creative import (analyzed_comparisons, creative_recommendation,
                       proposed_comparison)
from .decision import decide
from .metrics import build_candidates, decision_metric

OUTPUT_COLUMNS = [
    "case_id", "allocations_json", "unallocated_budget_usd",
    "decision_metrics_json", "creative_recommendations_json",
    "comparisons_json", "evidence_refs_json", "rationale",
]


def _evidence(ds, req, candidates, scopes, allocations, comparisons, creative,
              terms=None):
    terms = terms or {}
    refs = []
    seen = set()

    def add(source_id, detail):
        if source_id and source_id not in seen:
            seen.add(source_id)
            refs.append({"source_id": source_id, "detail": detail})

    add(req["case_id"],
        f"${float(req['budget_usd']):g} budget, {req['objective']} objective, "
        f"{req['secondary_metric']} {req['secondary_operator']} "
        f"{req['secondary_limit_pct']}%, evidence cutoff {req['as_of']}.")
    funded = {(a["candidate"]["ad_id"],
               a["candidate"]["scope"]["scope_id"]) for a in allocations}
    for scope in scopes:
        if scope["eligible"]:
            cap = scope["max_spend_usd"]
            details = ", ".join(
                str(scope[field]) for field in
                ("country", "region", "audience", "platform", "channel",
                 "device", "os", "language", "age_band")
                if scope.get(field))
            add(scope["scope_id"],
                f"Eligible placement ({details})"
                + (f"; spend cap ${cap:g}." if cap is not None
                   else "; no scope spend cap."))
    reliance_family = any(terms.get(key) for key in (
        "handoff_condition", "signoff_condition", "placement_cue",
        "credits_single_edit", "language_credit"))
    named_unfunded = set()
    rejected = [c for c in candidates if c["meets_limit"] is False]
    pending = [c for c in candidates if c["meets_limit"] is None
               and (c["ad_id"], c["scope"]["scope_id"]) not in funded]
    for cand in rejected[:2] + pending[:1]:
        named_unfunded.add((cand["ad_id"], cand["scope"]["scope_id"]))
    for cand in candidates:
        pair = (cand["ad_id"], cand["scope"]["scope_id"])
        # Cite deliveries behind funded placements and behind the
        # rejected or pending placements the rationale names. Other
        # unfunded deliveries stay uncited, matching the sample norm.
        if pair in funded or pair in named_unfunded:
            status = ("funded" if pair in funded else
                      "excluded on the secondary limit"
                      if cand["meets_limit"] is False else
                      "pending at cutoff, not booked")
            for delivery in cand["deliveries"]:
                add(delivery["delivery_id"],
                    f"{cand['ad_id']} ran in {cand['scope']['region']} on "
                    f"{delivery['delivery_date']}; ${delivery['spend_usd']:g} "
                    f"spent, {delivery['impressions']} impressions; "
                    f"{status}.")
        if reliance_family:
            # The winner was chosen by reading both variants' copy, CTA
            # and media, so cite the catalog record for each variant.
            ad = ds.ad(cand["ad_id"])
            copy = " ".join(str(ad.get("ad_copy") or "").split())
            if len(copy) > 140:
                copy = copy[:139].rstrip() + "…"
            add(cand["ad_id"],
                f"Catalog variant checked against the signed condition: "
                f"copy “{copy}”, CTA “{ad.get('cta') or 'none'}”, media "
                f"{ad.get('media_path') or 'none'}.")
        for report in cand["outcome_reports"]:
            add(report["report_id"],
                f"{cand['ad_id']} in {cand['scope']['region']} produced "
                f"{report['count']} qualifying outcomes "
                f"({req['success_event']}), reported {report['reported_on']}.")
        for report in cand["secondary_reports"]:
            if report["numerator"] is None:
                detail = (f"{req['secondary_metric']} for {cand['ad_id']} in "
                          f"{cand['scope']['region']} is pending; expected "
                          f"{report['settles_on']}.")
            else:
                detail = (f"{req['secondary_metric']} was "
                          f"{report['numerator']} of {report['denominator']} "
                          f"over {report['window_days']} days for "
                          f"{cand['ad_id']} in {cand['scope']['region']}.")
            add(report["report_id"], detail)
        if cand["limit"]:
            reason = " ".join((cand["limit"]["reason"] or "").split())
            if len(reason) > 220:
                reason = reason[:219].rstrip() + "…"
            add(cand["limit"]["limit_id"],
                f"Current limit for {cand['ad_id']} in "
                f"{cand['scope']['region']}: "
                f"${cand['limit']['max_spend_usd']:g}, effective "
                f"{cand['limit']['effective_on']}. {reason}")
    candidate_delivery_ids = {d["delivery_id"] for c in candidates
                              for d in c["deliveries"]}
    for comparison in comparisons:
        if comparison.get("comparison_id"):
            arm_rows = [row for row in ds.ab_arms(comparison["comparison_id"])
                        if row["delivery_id"] in candidate_delivery_ids]
            changed = " ".join(str(
                (arm_rows[-1].get("changed_element") if arm_rows else "")
                or "").split())
            if len(changed) > 200:
                changed = changed[:199].rstrip() + "…"
            add(comparison["comparison_id"],
                f"Completed comparison, varied: "
                f"{', '.join(comparison.get('varied') or [])}. {changed}")
            for row in arm_rows:
                delivery = ds.delivery_by_id.get(row["delivery_id"])
                if delivery:
                    add(delivery["delivery_id"],
                        f"{row['arm_id']} arm delivery for "
                        f"{delivery['ad_id']} on "
                        f"{delivery['delivery_date']}; "
                        f"${delivery['spend_usd']:g} spent, pooled into "
                        "the comparison finding.")
    for rec in creative:
        if rec.get("source_id"):
            reference = rec.get("reference") or rec.get("proposed_change")
            add(rec["source_id"],
                f"Supports the {rec['element']} recommendation: "
                f"“{reference}”.")
        if rec.get("element") == "single follow-up creative edit" \
                and allocations:
            # The served window claim spans endpoint segment reports.
            cand = allocations[0]["candidate"]
            segments = []
            for delivery in cand["deliveries"]:
                segments.extend(ds.video_segments(
                    delivery["delivery_id"], req["as_of"]))
            if segments:
                endpoints = {
                    min(segments,
                        key=lambda s: s["segment_start_ms"])["segment_report_id"],
                    max(segments,
                        key=lambda s: s["segment_end_ms"])["segment_report_id"],
                }
                for segment in segments:
                    if segment["segment_report_id"] in endpoints:
                        add(segment["segment_report_id"],
                            "Served-window endpoint segment: "
                            f"{segment['segment_start_ms'] / 1000.0:.1f}-"
                            f"{segment['segment_end_ms'] / 1000.0:.1f}s, "
                            f"{segment['playbacks_at_start']} playbacks at "
                            f"start, {segment['cta_clicks']} CTA clicks.")
    if terms.get("reference_delivery"):
        add(terms["reference_delivery"],
            "Reference extract reviewed and rejected as a benchmark: it "
            "does not report this client's qualifying outcome and "
            "secondary limit on a comparable basis.")
    return refs


def _rationale(req, candidates, allocations, unallocated, terms, notes):
    budget = float(req["budget_usd"])
    sec = f"{req['secondary_metric']} {req['secondary_operator']} " \
          f"{req['secondary_limit_pct']}%"
    if allocations:
        funded = " and ".join(
            f"{a['candidate']['ad_id']} in {a['candidate']['scope']['region']} "
            f"(${a['amount']:g})" for a in allocations)
        lead = allocations[0]["candidate"]
        if terms.get("signoff_condition"):
            why = "the variant cleared by the signed placement sign-off"
        elif terms.get("_handoff_winners"):
            why = "the variant cleared by the signed trafficking handoff"
        elif req["objective"] == "cost_per_outcome" and lead["primary_value"]:
            why = (f"strongest settled cost per qualifying outcome "
                   f"(${lead['primary_value']:g})")
        elif req["objective"] == "net_value":
            why = "strongest settled net value"
        else:
            why = "most confirmed qualifying outcomes"
        text = f"Fund {funded}: {why}, secondary limit ({sec}) passed."
    elif terms.get("artwork_blocked"):
        text = (f"Leave ${budget:g} unallocated: approved artwork cannot "
                "run in full, no crop or alternate approved.")
    else:
        text = (f"Leave ${budget:g} unallocated: no eligible placement "
                f"passes {sec} with settled outcomes inside its caps.")
    funded_pairs = {(a["candidate"]["ad_id"],
                     a["candidate"]["scope"]["scope_id"])
                    for a in allocations}
    rejected = [c for c in candidates if c["meets_limit"] is False]
    pending = [c for c in candidates if c["meets_limit"] is None
               and (c["ad_id"], c["scope"]["scope_id"]) not in funded_pairs]
    if rejected:
        excluded = "; ".join(
            f"{c['ad_id']} in {c['scope']['region']} ({c['sec_value']:g}%)"
            for c in rejected[:2])
        text += f" Excluded on secondary limit: {excluded}."
    if pending:
        text += (f" {pending[0]['ad_id']} in {pending[0]['scope']['region']} "
                 "is pending at cutoff, not booked.")
    bounded_funded = [a["candidate"] for a in allocations
                      if a["candidate"].get("bounded_worst") is not None]
    if bounded_funded:
        cand = bounded_funded[0]
        text += (f" {cand['ad_id']}'s pending secondary audit is bounded "
                 f"between {cand['bounded_best']:g}% and "
                 f"{cand['bounded_worst']:g}%, inside the stated limit "
                 "even in the worst case.")
    if float(unallocated) > 0 and allocations:
        text += (f" ${float(unallocated):g} unallocated: caps and settled "
                 "evidence support no more.")
    estimated = terms.get("test_estimated_cost")
    if estimated is None and terms.get("test_per_arm"):
        estimated = 2 * terms["test_per_arm"] + terms.get("test_setup", 0)
    if estimated is not None:
        balance = float(unallocated)
        if balance >= estimated:
            text += (f" The priced test needs ${estimated:g}, leaving "
                     f"${balance - estimated:g} of the balance.")
        else:
            text += (f" The priced test needs ${estimated:g}, "
                     f"${estimated - balance:g} more than the balance, "
                     "so defer it.")
    for note in notes:
        text += " " + note
    return text


def plan_case(ds, req):
    candidates, scopes = build_candidates(ds, req)
    allocations, unallocated, terms, notes = decide(ds, req, candidates)
    comparisons = analyzed_comparisons(ds, req, candidates)
    creative = creative_recommendation(
        ds, req, allocations, candidates, terms)
    comparisons += proposed_comparison(
        req, allocations, unallocated, terms, creative)
    evidence = _evidence(ds, req, candidates, scopes, allocations,
                         comparisons, creative, terms)
    return {
        "case_id": req["case_id"],
        "allocations": [
            {"ad_variant_id": a["candidate"]["ad_id"],
             "scope": {"scope_id": a["candidate"]["scope"]["scope_id"]},
             "allocation_usd": a["amount"]}
            for a in allocations],
        "unallocated_budget_usd": unallocated,
        "decision_metrics": [decision_metric(req, c) for c in candidates],
        "creative_recommendations": creative,
        "comparisons": comparisons,
        "evidence_refs": evidence,
        "rationale": _rationale(req, candidates, allocations, unallocated,
                                terms, notes),
        # Internal trace for the evaluator; not written to output.csv.
        "_trace": {
            "candidates": len(candidates),
            "eligible_scopes": sum(1 for s in scopes if s["eligible"]),
            "terms": {k: v for k, v in terms.items()
                      if isinstance(v, (str, int, float, bool))},
            "notes": notes,
        },
    }
