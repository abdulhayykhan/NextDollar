"""Candidate construction and primary/secondary metric computation."""
from __future__ import annotations

import math
import re
from collections import defaultdict


def _f(value, default=None):
    if value is None or value == "":
        return default
    return float(value)


def signed_contribution_from_question(question):
    """Per-ad signed contribution terms stated in the request text.

    Returns {ad_id: contribution_usd} for the template
    '... are $22 per qualifying unit for ad_09 and $25 for ad_11'.
    """
    out = {}
    for amount, ad in re.findall(
            r"\$(\d+(?:\.\d+)?)\s+(?:per qualifying \w+\s+)?for\s+(ad_\d+)",
            question):
        out[ad] = float(amount)
    return out


def contribution_from_limit_reason(reason):
    """Signed finance-terms contribution in an ad_limits reason, if any."""
    if not reason:
        return None
    m = re.search(r"Contribution is \$(\d+(?:\.\d+)?) per qualifying", reason)
    return float(m.group(1)) if m else None


def is_indivisible(limit):
    return bool(limit and limit.get("reason")
                and "indivisible booking" in limit["reason"].lower())


def build_candidates(ds, req):
    """One candidate per (eligible scope, ad) with settled evidence pooled
    across that pair's deliveries in the scope."""
    as_of = req["as_of"]
    grouped = {}
    scopes = ds.scopes_for(req["case_id"])
    for scope in scopes:
        if not scope["eligible"]:
            continue
        for delivery in ds.deliveries_for_scope(scope["scope_id"], as_of):
            key = (scope["scope_id"], delivery["ad_id"])
            cand = grouped.setdefault(key, {
                "scope": scope, "ad_id": delivery["ad_id"],
                "deliveries": [], "spend": 0.0,
                "outcomes": 0, "outcome_reports": [],
                "sec_num": 0, "sec_den": 0, "secondary_reports": [],
                "sec_pending_reports": [],
            })
            cand["deliveries"].append(delivery)
            cand["spend"] += delivery["spend_usd"] or 0.0
            outcome = ds.latest_outcome(
                delivery["delivery_id"], req["success_event"], as_of)
            if outcome is not None:
                cand["outcome_reports"].append(outcome)
                if outcome["count"] is not None:
                    cand["outcomes"] += outcome["count"]
            secondary = ds.latest_secondary(
                delivery["delivery_id"], req["secondary_metric"], as_of)
            if secondary is not None:
                cand["secondary_reports"].append(secondary)
                if secondary["numerator"] is None:
                    cand["sec_pending_reports"].append(secondary)
                else:
                    cand["sec_num"] += secondary["numerator"]
                    cand["sec_den"] += secondary["denominator"] or 0
    candidates = list(grouped.values())
    for cand in candidates:
        _finish_candidate(ds, req, cand)
    candidates.sort(key=lambda c: (c["scope"]["region"] or "",
                                   c["scope"]["scope_id"], c["ad_id"]))
    return candidates, scopes


def _finish_candidate(ds, req, cand):
    as_of = req["as_of"]
    limit = ds.current_limit(cand["scope"]["scope_id"], cand["ad_id"], as_of)
    cand["limit"] = limit
    cand["all_limits"] = ds.limits_for(
        cand["scope"]["scope_id"], cand["ad_id"], as_of)
    scope_cap = cand["scope"]["max_spend_usd"]
    ad_cap = limit["max_spend_usd"] if limit else None
    caps = [c for c in (scope_cap, ad_cap) if c is not None]
    cand["cap"] = min(caps) if caps else None
    cand["scope_cap"] = scope_cap
    cand["ad_cap"] = ad_cap
    cand["indivisible"] = is_indivisible(limit)
    cand["contribution"] = contribution_from_limit_reason(
        limit["reason"] if limit else None)

    # Secondary metric: confirmed when a settled numerator is visible,
    # pending when only a null-numerator snapshot has been reported.
    if cand["sec_den"] > 0:
        cand["sec_value"] = round(100.0 * cand["sec_num"] / cand["sec_den"], 2)
        cand["sec_status"] = "confirmed"
    elif cand["sec_pending_reports"]:
        cand["sec_value"] = None
        cand["sec_status"] = "pending"
    else:
        cand["sec_value"] = None
        cand["sec_status"] = "unavailable"
    limit_pct = _f(req["secondary_limit_pct"])
    cand["sec_limit"] = limit_pct
    if cand["sec_value"] is None or limit_pct is None:
        cand["meets_limit"] = None
    elif req["secondary_operator"] == ">=":
        cand["meets_limit"] = cand["sec_value"] >= limit_pct
    else:
        cand["meets_limit"] = cand["sec_value"] <= limit_pct

    # A null outcome count is pending, not a confirmed zero.  Keep the
    # numeric cohort total for internal eligibility (it cannot be funded),
    # but report null/pending rather than inventing a settled metric.
    cand["outcome_pending"] = bool(cand["outcome_reports"]) and any(
        report["count"] is None for report in cand["outcome_reports"])

    # Primary metric exactly as the worked samples report it.
    objective = req["objective"]
    spend, outcomes = cand["spend"], cand["outcomes"]
    if objective == "cost_per_outcome":
        cand["primary_name"] = "cost_per_outcome"
        cand["primary_unit"] = "USD"
        cand["primary_value"] = round(spend / outcomes, 2) if outcomes else None
    elif objective == "max_confirmed_outcomes":
        cand["primary_name"] = "max_confirmed_outcomes"
        cand["primary_unit"] = "count"
        cand["primary_value"] = outcomes
    else:  # net_value, historical cohort
        cand["primary_name"] = "net_value"
        cand["primary_unit"] = "USD"
        value = _f(req["outcome_value_usd"])
        incentive = _f(req["incentive_cost_usd"], 0.0) or 0.0
        question_terms = signed_contribution_from_question(req["question"])
        if cand["ad_id"] in question_terms:
            # Signed contribution already reflects returns/credits; the
            # historical net is contribution minus observed spend.
            cand["primary_value"] = round(
                outcomes * question_terms[cand["ad_id"]] - spend, 2)
            cand["contribution"] = question_terms[cand["ad_id"]]
        elif cand["contribution"] is not None:
            cand["primary_value"] = round(
                outcomes * (cand["contribution"] - incentive) - spend, 2)
        elif value is not None:
            cand["primary_value"] = round(
                outcomes * value - spend - outcomes * incentive, 2)
        else:
            cand["primary_value"] = None
    if cand["outcome_pending"]:
        cand["primary_value"] = None
        cand["primary_status"] = "pending"
    else:
        cand["primary_status"] = (
            "confirmed" if cand["outcome_reports"] else "unavailable")


def projected_outcomes(cand, amount):
    """Whole outcomes projected by scaling the historical cohort."""
    if not cand["spend"]:
        return 0
    return math.floor(amount * cand["outcomes"] / cand["spend"])


def efficiency_key(req, cand):
    """Allocation ranking: best primary efficiency first.

    Cost cases rank by cost per outcome; net-value cases by net value per
    historical spend dollar (the worked sample's stated order); confirmed-
    outcome cases by outcomes per spend dollar.
    """
    objective = req["objective"]
    if objective == "cost_per_outcome":
        primary = cand["primary_value"]
        return (primary if primary is not None else float("inf"),
                -cand["outcomes"], cand["ad_id"], cand["scope"]["scope_id"])
    if objective == "net_value":
        per_dollar = (cand["primary_value"] / cand["spend"]
                      if cand["primary_value"] is not None and cand["spend"]
                      else float("-inf"))
        return (-per_dollar, cand["ad_id"], cand["scope"]["scope_id"])
    per_dollar = cand["outcomes"] / cand["spend"] if cand["spend"] else 0.0
    return (-per_dollar, -cand["outcomes"], cand["ad_id"],
            cand["scope"]["scope_id"])


def decision_metric(req, cand):
    secondary = {
        "name": req["secondary_metric"],
        "value": cand["sec_value"],
        "unit": "percent",
        "status": cand["sec_status"],
        "operator": req["secondary_operator"],
        "limit": _num(cand["sec_limit"]),
        "meets_limit": cand["meets_limit"],
    }
    if cand["sec_den"]:
        secondary["numerator"] = cand["sec_num"]
        secondary["denominator"] = cand["sec_den"]
    return {
        "ad_variant_id": cand["ad_id"],
        "scope": {"scope_id": cand["scope"]["scope_id"]},
        "spend_usd": _num(round(cand["spend"], 2)),
        "qualifying_outcomes": (
            None if cand.get("outcome_pending") else cand["outcomes"]),
        "primary": {
            "name": cand["primary_name"],
            "value": cand["primary_value"],
            "unit": cand["primary_unit"],
            "status": cand["primary_status"],
        },
        "secondary": secondary,
    }


def _num(value):
    if value is None:
        return None
    if float(value) == int(value):
        return int(value)
    return float(value)
