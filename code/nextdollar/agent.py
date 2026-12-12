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
    for cand in candidates:
        if (cand["ad_id"], cand["scope"]["scope_id"]) in funded:
            for delivery in cand["deliveries"]:
                add(delivery["delivery_id"],
                    f"{cand['ad_id']} ran in {cand['scope']['region']} on "
                    f"{delivery['delivery_date']}; ${delivery['spend_usd']:g} "
                    f"spent, {delivery['impressions']} impressions.")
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
    for comparison in comparisons:
        if comparison.get("comparison_id"):
            add(comparison["comparison_id"],
                "Completed comparison covering candidate deliveries.")
    for rec in creative:
        if rec.get("source_id"):
            add(rec["source_id"],
                f"Creative evidence for the {rec['element']} recommendation.")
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
        funded = "; ".join(
            f"{a['candidate']['ad_id']} in {a['candidate']['scope']['region']} "
            f"gets ${a['amount']:g}" for a in allocations)
        lead = allocations[0]["candidate"]
        if terms.get("signoff_condition"):
            why = (f"it is the variant cleared by the signed placement "
                   f"sign-off and passes {sec}")
        elif terms.get("_handoff_winners"):
            why = (f"it is the variant cleared by the signed trafficking "
                   f"handoff and passes {sec}")
        elif req["objective"] == "cost_per_outcome" and lead["primary_value"]:
            why = (f"it has the strongest settled cost per qualifying "
                   f"outcome (${lead['primary_value']:g}) among placements "
                   f"passing {sec}")
        elif req["objective"] == "net_value":
            why = f"it offers the strongest settled net value while passing {sec}"
        else:
            why = (f"it supports the most confirmed qualifying outcomes "
                   f"while passing {sec}")
        text = f"Fund {funded} because {why}."
    elif terms.get("artwork_blocked"):
        text = (f"Leave the ${budget:g} unallocated: the approved artwork "
                "cannot run in full and no crop or alternate is approved.")
    else:
        text = (f"Leave the ${budget:g} unallocated: no eligible placement "
                f"passes {sec} with settled qualifying outcomes inside its caps.")
    funded_pairs = {(a["candidate"]["ad_id"],
                     a["candidate"]["scope"]["scope_id"])
                    for a in allocations}
    rejected = [c for c in candidates if c["meets_limit"] is False]
    pending = [c for c in candidates if c["meets_limit"] is None
               and (c["ad_id"], c["scope"]["scope_id"]) not in funded_pairs]
    if rejected:
        excluded = "; ".join(
            f"{c['ad_id']} in {c['scope']['region']} at {c['sec_value']:g}%"
            for c in rejected[:2])
        text += f" Excluded on the secondary limit: {excluded}."
    if pending:
        text += (f" {pending[0]['ad_id']} in {pending[0]['scope']['region']} "
                 "cannot be booked today because its secondary result is "
                 "still pending at the cutoff.")
    bounded_funded = [a["candidate"] for a in allocations
                      if a["candidate"].get("bounded_worst") is not None]
    if bounded_funded:
        cand = bounded_funded[0]
        text += (f" {cand['ad_id']}'s pending secondary audit is bounded "
                 f"between {cand['bounded_best']:g}% and "
                 f"{cand['bounded_worst']:g}%, inside the stated limit "
                 "even in the worst case.")
    if float(unallocated) > 0 and allocations:
        text += (f" ${float(unallocated):g} stays unallocated because the "
                 "approved caps and settled evidence do not support more spend.")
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
