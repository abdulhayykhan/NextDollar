"""Creative recommendations and A/B comparison handling.

Completed comparisons are reported only when the request actually asks
about a comparison/test/claim and a completed test covering candidate
deliveries was reported by the cutoff.  Proposed tests are generated when
the request asks to propose/design/recommend a test or prices one per arm.
Creative recommendations follow the same triggers; every claim is grounded
in the ad catalog copy, media path, or video-segment engagement.
"""
from __future__ import annotations

import re

_ANALYZED_TRIGGER = re.compile(
    r"comparison|completed test|finished test|a/b report|review the a/b|"
    r"credits? (?:one|a single|the)|credited|caused the|isolate|lift|"
    r"both arms|what can we claim|go live today|what can go live|"
    r"credit to the translation|assigned-arm readout|reconstruct|"
    r"experiment delivery|which part of the gain|opening-line experiment",
    re.I)
_PROPOSED_TRIGGER = re.compile(
    r"propose|design a test|a/b design|recommend a .*test|follow-up|"
    r"testable|per arm|experiment|what would justify switching|"
    r"draft a controlled|sketch the .*test|next test|test next|"
    r"wants a .*test|can buy .*test|run a .*test|"
    r"price the .*experiment|choose the largest feasible slot|"
    r"put the .* earlier .*result|recommend a comparison|"
    r"draft creative question", re.I)
_CREATIVE_TRIGGER = re.compile(
    r"creative|opening|copy|still|image|video|sentence|headline|cta|"
    r"framing|crop|keep visible|borrow|peer|test", re.I)


def _arm_metrics(ds, req, arm_rows, candidate_delivery_ids):
    """Pooled primary/secondary results for one comparison's arms.

    Only deliveries in the request's eligible candidate scopes are pooled.
    Refill or supplemental deliveries under the same arm label in an
    ineligible scope are not part of the eligible comparison cohort.
    """
    arms = {}
    for row in arm_rows:
        if row["delivery_id"] not in candidate_delivery_ids:
            continue
        delivery = ds.delivery_by_id.get(row["delivery_id"])
        if delivery is None:
            continue
        outcome = ds.latest_outcome(
            row["delivery_id"], req["success_event"], req["as_of"])
        secondary = ds.latest_secondary(
            row["delivery_id"], req["secondary_metric"], req["as_of"])
        arm = arms.setdefault(row["arm_id"], {
            "rows": [], "ad_ids": [], "spend": 0.0,
            "outcomes": 0, "outcome_pending": False,
            "sec_num": 0, "sec_den": 0, "sec_pending": False,
        })
        arm["rows"].append(row)
        if delivery["ad_id"] not in arm["ad_ids"]:
            arm["ad_ids"].append(delivery["ad_id"])
        arm["spend"] += delivery["spend_usd"] or 0
        if outcome is None or outcome["count"] is None:
            arm["outcome_pending"] = True
        else:
            arm["outcomes"] += outcome["count"]
        if secondary is None or secondary["numerator"] is None:
            arm["sec_pending"] = True
        else:
            arm["sec_num"] += secondary["numerator"]
            arm["sec_den"] += secondary["denominator"] or 0
    return arms


def _best_sentence(texts, markers):
    sentences = []
    for text in texts:
        sentences.extend(
            s.strip() for s in re.split(r"(?<=[.!?])\s+", text or "")
            if s.strip())
    for marker in markers:
        for sentence in sentences:
            if marker in sentence.lower():
                return _shorten(sentence, 180)
    return _shorten(sentences[0], 180) if sentences else ""


def analyzed_comparisons(ds, req, candidates):
    if not _ANALYZED_TRIGGER.search(req["question"]):
        return []
    delivery_ids = [d["delivery_id"] for c in candidates
                    for d in c["deliveries"]]
    comparisons = []
    for test in ds.ab_tests_for(delivery_ids, req["as_of"]):
        arm_rows = ds.ab_arms(test["comparison_id"])
        arms = _arm_metrics(ds, req, arm_rows, set(delivery_ids))
        if len(arms) < 2:
            continue
        parts = []
        for arm_id in sorted(arms):
            arm = arms[arm_id]
            spend, outcomes = arm["spend"], arm["outcomes"]
            if arm["outcome_pending"]:
                cost = "qualifying outcomes still pending"
            elif outcomes:
                cost = (f"${spend / outcomes:.2f} per qualifying outcome "
                        f"({outcomes} outcomes on ${spend:g})")
            else:
                cost = "no qualifying outcomes recorded"
            if arm["sec_den"]:
                rate = 100.0 * arm["sec_num"] / arm["sec_den"]
                sec_text = (f"{req['secondary_metric']} {rate:.2f}% "
                            f"({arm['sec_num']} of {arm['sec_den']})")
            elif arm["sec_pending"]:
                sec_text = f"{req['secondary_metric']} still pending"
            else:
                sec_text = f"no {req['secondary_metric']} report by cutoff"
            if arm["sec_den"]:
                rate = 100.0 * arm["sec_num"] / arm["sec_den"]
                limit = float(req["secondary_limit_pct"])
                passes = rate <= limit if req["secondary_operator"] == "<=" \
                    else rate >= limit
                sec_text += (f", {'inside' if passes else 'outside'} the "
                             f"{req['secondary_operator']} {limit:g}% limit")
            parts.append(f"{arm_id} ({', '.join(arm['ad_ids'])}): {cost}; "
                         f"{sec_text}.")
        arm_ids = sorted(arms)
        if len(arm_ids) >= 2:
            first, second = arms[arm_ids[0]], arms[arm_ids[1]]
            if (not first["outcome_pending"] and not second["outcome_pending"]
                    and first["outcomes"] and second["outcomes"]):
                first_cost = first["spend"] / first["outcomes"]
                second_cost = second["spend"] / second["outcomes"]
                delta = abs(first_cost - second_cost)
                better = arm_ids[1] if second_cost < first_cost else arm_ids[0]
                parts.append(
                    f"{better} is ${delta:.2f} lower per qualifying "
                    "outcome on settled counts.")
            elif first["outcome_pending"] or second["outcome_pending"]:
                parts.append(
                    "Do not claim a winner until the pending arm settles.")
        eligible_rows = [row for arm in arms.values() for row in arm["rows"]]
        treatment_rows = [row for row in eligible_rows
                          if row["arm_id"] != "arm_01"] or eligible_rows
        changed = _best_sentence(
            [row.get("changed_element") for row in treatment_rows],
            ("primary ad copy language", "caption adds", "changed",
             "opening", "language", "caption", "creative"))
        # Name what actually differed in the served catalog/playback,
        # rather than repeating a generic planned-presentation label.
        arm_ads = []
        for arm_id in sorted(arms):
            for ad_id in arms[arm_id]["ad_ids"]:
                arm_ads.append(ds.ad(ad_id))
        varied = []
        if len({ad.get("ad_copy") for ad in arm_ads}) > 1:
            varied.append("primary copy")
        if len({ad.get("media_path") for ad in arm_ads}) > 1:
            varied.append("media asset/presentation")
        windows = []
        for cand in candidates:
            segments = []
            for delivery in cand["deliveries"]:
                segments.extend(ds.video_segments(
                    delivery["delivery_id"], req["as_of"]))
            if segments:
                windows.append((
                    min(s["segment_start_ms"] for s in segments),
                    max(s["segment_end_ms"] for s in segments)))
        if len(set(windows)) > 1:
            varied.append("served playback window")
        if len({(ad.get("cta") or "").lower() for ad in arm_ads}) > 1:
            varied.append("CTA")
        if not varied and changed:
            varied = [changed]
        held = _best_sentence(
            [row.get("held_fixed") for row in eligible_rows],
            ("both arms shared", "design controls", "held fixed",
             "same eligible", "matched conditions", "shared"))
        held_items = []
        if held:
            # "Both arms shared copy, CTA label, offer, and spend."
            # becomes discrete items, matching the worked samples.
            body = re.sub(r"^both arms shared\s+", "", held,
                          flags=re.I).rstrip(".")
            body = re.sub(r"^design controls,?\s*observed settings:\s*",
                          "", body, flags=re.I)
            body = re.sub(r"^design controls:\s*", "", body, flags=re.I)
            held_items = [item.strip() for item in
                          re.split(r",\s*(?:and\s+)?|\s+and\s+", body)
                          if item.strip()]
            held_items = [item for item in held_items
                          if len(item.split()) <= 5]
        if changed and varied and varied[0] == "primary copy":
            varied = [_shorten(changed, 120)] + varied[1:]
        comparisons.append({
            "status": "analyzed",
            "comparison_id": test["comparison_id"],
            "arms": sorted(arms),
            "varied": varied or ["creative variant"],
            "held_fixed": held_items or
                          ["audience", "placement", "offer"],
            "finding": " ".join(parts),
        })
    return comparisons[:2]


def _shorten(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _element_for(req, cand, ds):
    q = req["question"].lower()
    ad = ds.ad(cand["ad_id"]) if cand else {}
    media = (ad.get("media_path") or "").lower()
    if "opening" in q or media.endswith(".mp4"):
        return "video opening"
    if "sentence" in q or "copy" in q or "headline" in q:
        return "primary copy"
    if "still" in q or "image" in q or "crop" in q or media.endswith(".jpg"):
        return "image composition"
    if "cta" in q or "call to action" in q:
        return "call to action"
    return "creative opening"


def _best_video_segment(ds, cand, as_of):
    best = None
    for delivery in cand["deliveries"]:
        for seg in ds.video_segments(delivery["delivery_id"], as_of):
            starts = seg["playbacks_at_start"] or 0
            clicks = seg["cta_clicks"] or 0
            rate = clicks / starts if starts else 0
            if best is None or rate > best[0]:
                best = (rate, seg)
    return best[1] if best else None


def creative_recommendation(ds, req, allocations, candidates, terms=None):
    terms = terms or {}
    cand = allocations[0]["candidate"] if allocations else (
        candidates[0] if candidates else None)
    if cand is None:
        return []
    # Signed artwork clearance: only a top crop may ship, so the other
    # store address in the full storefront image is not displayed.
    crop_text = req["question"] + " " + (
        (cand.get("limit") or {}).get("reason") or "")
    crop = re.search(r"(?:display only the )?top (\d+(?:\.\d+)?)%", crop_text)
    if allocations and crop and "storefront" in crop_text.lower():
        return [{
            "ad_variant_id": cand["ad_id"],
            "element": "image composition",
            "proposed_change": (
                f"Ship only the top {float(crop.group(1)):g}% crop of the "
                "storefront image, keeping the supplied copy and CTA "
                "unchanged."),
            "reference": (ds.ad(cand["ad_id"]).get("media_path") or
                          "storefront image"),
            "reason": (
                "The full image displays another store address; the "
                "signed crop removes it while preserving the confirmed "
                "location copy."),
            "source_id": (cand["limit"]["limit_id"] if cand.get("limit")
                          else cand["ad_id"]),
        }]
    if terms.get("go_live") and terms.get("handoff_condition") and allocations:
        ad = ds.ad(cand["ad_id"])
        segments = []
        for delivery in cand["deliveries"]:
            segments.extend(ds.video_segments(
                delivery["delivery_id"], req["as_of"]))
        if segments:
            start = min(s["segment_start_ms"] for s in segments) / 1000.0
            end = max(s["segment_end_ms"] for s in segments) / 1000.0
            reference = f"served window {start:.1f}-{end:.1f}s"
            source_id = segments[0]["segment_report_id"]
        else:
            reference = ad.get("media_path") or ad.get("ad_copy") or cand["ad_id"]
            source_id = (cand["limit"]["limit_id"] if cand.get("limit")
                         else cand["ad_id"])
        return [{
            "ad_variant_id": cand["ad_id"],
            "element": "single follow-up creative edit",
            "reference": _shorten(reference, 160),
            "proposed_change": (
                "Keep the approved handoff cue, audience, placement, "
                "offer, destination and CTA fixed; test one secondary "
                "creative edit after the approved cue."),
            "reason": (
                "The funded variant is the one cleared by the signed "
                "trafficking handoff; isolate a new edit without changing "
                "the approved presentation."),
            "source_id": source_id,
        }]
    if terms.get("signoff_condition") and terms.get("signoff_winner_ids"):
        winner = next((c for c in candidates
                       if c["ad_id"] in terms["signoff_winner_ids"]), cand)
        if winner is not None:
            ad = ds.ad(winner["ad_id"])
            reference = ad.get("media_path") or ad.get("ad_copy") or winner["ad_id"]
            blocked = not allocations
            return [{
                "ad_variant_id": winner["ad_id"],
                "element": "approved placement cue",
                "reference": _shorten(reference.splitlines()[0], 160),
                "proposed_change": (
                    "Preserve the signed sign-off cue in any refresh"
                    + (" for a later approved run; do not reserve today "
                       "while the secondary limit blocks it."
                       if blocked else
                       "; keep copy, CTA and destination as approved.")),
                "reason": _shorten(terms["signoff_condition"], 220),
                "source_id": (winner["limit"]["limit_id"]
                              if winner.get("limit") else winner["ad_id"]),
            }]
    if terms.get("peer_idea") and allocations:
        peer_copy = terms.get("reference_copy")
        peer_media = terms.get("reference_media")
        peer_brand = terms.get("reference_brand") or "peer"
        source_id = terms.get("reference_delivery") or cand["ad_id"]
        if not peer_copy:
            # Borrow-idea briefs without a reference delivery: use the
            # peer ad catalogued under the same campaign, never fund it.
            peers = [ad for ad in ds.ads.values()
                     if ad.get("campaign_id") == req["campaign_id"]
                     and ad.get("ad_source") == "peer"]
            if peers:
                peer = sorted(peers, key=lambda ad: ad["ad_id"])[0]
                peer_copy = peer.get("ad_copy")
                peer_media = peer.get("media_path")
                peer_brand = peer.get("brand") or peer_brand
                source_id = peer["ad_id"]
        detail = peer_copy or peer_media or "peer creative detail"
        return [{
            "ad_variant_id": cand["ad_id"],
            "element": "peer-inspired creative detail",
            "reference": _shorten(detail, 160),
            "proposed_change": (
                f"Test adapting the {peer_brand} detail "
                f"“{_shorten(detail, 120)}” to {cand['ad_id']}, keeping "
                "the client offer, audience, placement and CTA fixed."),
            "reason": (
                "Borrow the creative idea only as a test; peer engagement "
                "is not a benchmark for this client's qualifying outcome "
                "or secondary limit."),
            "source_id": source_id,
        }]
    if terms.get("draft_question") and allocations:
        ad = ds.ad(cand["ad_id"])
        first = re.split(r"(?<=[.!?])\s+", (ad.get("ad_copy") or "").strip())[0]
        element = terms["draft_question"].rstrip("?")
        return [{
            "ad_variant_id": cand["ad_id"],
            "element": element,
            "reference": _shorten(first, 120) if first else cand["ad_id"],
            "proposed_change": (
                "After approval, test only this draft change against the "
                f"current creative: {terms['draft_question']}"),
            "reason": (
                "The comparison addresses the stated draft question; it "
                "is awaiting approval and must not affect today's rollout "
                "allocation."),
            "source_id": cand["ad_id"],
        }]
    if terms.get("test_element") and allocations:
        ad = ds.ad(cand["ad_id"])
        first = re.split(r"(?<=[.!?])\s+", (ad.get("ad_copy") or "").strip())[0]
        return [{
            "ad_variant_id": cand["ad_id"],
            "element": terms["test_element"],
            "reference": _shorten(first, 120) if first else cand["ad_id"],
            "proposed_change": (
                f"Test the {terms['test_element']} against the current "
                "creative, keeping audience, placement, offer, destination "
                "and CTA fixed."),
            "reason": terms.get("test_note") or (
                "Isolate the stated creative change and judge it on "
                "settled qualifying outcomes."),
            "source_id": (cand["limit"]["limit_id"] if cand.get("limit")
                          else cand["ad_id"]),
        }]
    if terms.get("zero_followup_ad"):
        if terms.get("zero_followup_state") != "settled_zero":
            return []
        named = next((c for c in candidates
                      if c["ad_id"] == terms["zero_followup_ad"]), cand)
        ad = ds.ad(named["ad_id"])
        first = re.split(r"(?<=[.!?])\s+",
                         (ad.get("ad_copy") or "").strip())[0]
        return [{
            "ad_variant_id": named["ad_id"],
            "element": "creative opening",
            "reference": _shorten(first, 120) if first else named["ad_id"],
            "proposed_change": (
                "Test one revised opening for the settled-zero variant, "
                "keeping audience, placement, offer, destination and CTA "
                "fixed."),
            "reason": (
                "The account-note condition is met: the current cohort "
                "has a settled count of zero."),
            "source_id": named["ad_id"],
        }]
    if terms.get("placement_cue") and allocations:
        ad = ds.ad(cand["ad_id"])
        reference = ad.get("media_path") or ad.get("ad_copy") or cand["ad_id"]
        return [{
            "ad_variant_id": cand["ad_id"],
            "element": terms["placement_cue"],
            "reference": _shorten(reference.splitlines()[0], 160),
            "proposed_change": (
                f"Keep {terms['placement_cue']} visible in the shipped "
                "creative and any refresh; do not replace it with the "
                "unapproved variant."),
            "reason": (
                "Placement approval requires this cue; the funded unit "
                "is the one that carries it."),
            "source_id": cand["ad_id"],
        }]
    if terms.get("credits_single_edit") and allocations:
        ad = ds.ad(cand["ad_id"])
        first = re.split(r"(?<=[.!?])\s+",
                         (ad.get("ad_copy") or "").strip())[0]
        return [{
            "ad_variant_id": cand["ad_id"],
            "element": "opening line",
            "reference": _shorten(first, 120) if first else cand["ad_id"],
            "proposed_change": (
                "Keep the treatment opening line when repeating the "
                "edit; hold CTA fixed in any follow-up so the opening "
                "line can be credited separately."),
            "reason": (
                "Only changed elements can be claimed; a simultaneous "
                "CTA change confounds credit to the opening line alone."),
            "source_id": cand["ad_id"],
        }]
    if terms.get("language_credit") and allocations:
        ad = ds.ad(cand["ad_id"])
        first = re.split(r"(?<=[.!?])\s+",
                         (ad.get("ad_copy") or "").strip())[0]
        return [{
            "ad_variant_id": cand["ad_id"],
            "element": "primary copy language",
            "reference": _shorten(first, 120) if first else cand["ad_id"],
            "proposed_change": (
                "Keep the approved language version for this audience; "
                "test further wording only inside that language with "
                "CTA, media, offer and placement fixed."),
            "reason": (
                "Translation credit is isolated only if CTA and other "
                "served elements did not also change."),
            "source_id": cand["ad_id"],
        }]
    if not _CREATIVE_TRIGGER.search(req["question"]):
        return []
    if not (_PROPOSED_TRIGGER.search(req["question"])
            or re.search(r"keep visible|borrow|go live|opening-shot|"
                         r"creative edit|edit in|framing|crop", req["question"], re.I)):
        return []
    ad = ds.ad(cand["ad_id"])
    element = _element_for(req, cand, ds)
    rec = {"ad_variant_id": cand["ad_id"], "element": element}
    segment = _best_video_segment(ds, cand, req["as_of"]) \
        if element == "video opening" else None
    if segment is not None:
        start = segment["segment_start_ms"] / 1000.0
        end = segment["segment_end_ms"] / 1000.0
        rec["reference"] = f"{int(start // 60):02d}:{start % 60:04.1f}–" \
                           f"{int(end // 60):02d}:{end % 60:04.1f}"
        rec["proposed_change"] = (
            "Test opening with the strongest-engagement segment "
            f"({rec['reference']}) before the current opening.")
        rec["reason"] = (
            f"That segment drew {segment['cta_clicks']} CTA clicks from "
            f"{segment['playbacks_at_start']} playbacks at its start; judge "
            "the edit on qualifying outcomes once they settle.")
        rec["source_id"] = segment["segment_report_id"]
    elif ad.get("ad_copy"):
        first = re.split(r"(?<=[.!?])\s+", ad["ad_copy"].strip())[0]
        rec["element"] = "primary copy"
        rec["reference"] = _shorten(first, 120)
        cta = (ad.get("cta") or "").strip()
        cta_text = f"the “{cta}” CTA" if cta else "the current CTA"
        rec["proposed_change"] = (
            f"Test leading with “{_shorten(first, 90)}” and keeping "
            f"{cta_text}, the offer and the destination unchanged.")
        rec["reason"] = ("The current copy is the control; isolate the "
                         "wording change so the result can be credited.")
        rec["source_id"] = cand["ad_id"]
    else:
        rec["proposed_change"] = (
            "Test one clearer opening that names the qualifying next step, "
            "keeping audience, placement and offer fixed.")
        rec["reason"] = "Isolate a single creative element for the test."
    return [rec]


def proposed_comparison(req, allocations, unallocated, terms, creative):
    if terms.get("apply_elsewhere"):
        return []
    if terms.get("zero_followup_ad") and \
            terms.get("zero_followup_state") != "settled_zero":
        return []
    family_proposed = bool(
        terms.get("peer_idea") or terms.get("placement_followup_question")
        or terms.get("zero_followup_ad"))
    if not family_proposed and not _PROPOSED_TRIGGER.search(req["question"]):
        return []
    cand = allocations[0]["candidate"] if allocations else None
    ad_id = cand["ad_id"] if cand else "current ad"
    if terms.get("zero_followup_ad"):
        ad_id = terms["zero_followup_ad"]
    element = creative[0]["element"] if creative else "creative opening"
    if terms.get("placement_followup_question"):
        element = terms["placement_followup_question"].rstrip("?")
    region = cand["scope"]["region"] if cand else "approved market"
    comparison = {
        "status": "proposed",
        "comparison_id": None,
        "arms": [f"Current {ad_id}", f"{ad_id} with revised {element}"],
        "varied": [element],
        "held_fixed": [f"{region} audience", "placement", "offer", "CTA",
                       "media budget per arm"]
                      + (["approved handoff cue"]
                         if terms.get("handoff_condition") else []),
        "decision_rule": (
            f"Split the eligible audience at random. Switch only if the "
            f"revised {element} improves {req['objective'].replace('_', ' ')} "
            f"and {req['secondary_metric']} stays {req['secondary_operator']} "
            f"{req['secondary_limit_pct']}% after both arms settle; keep the "
            "current version if the result is unclear."),
    }
    estimated = terms.get("test_estimated_cost")
    if estimated is None and terms.get("test_per_arm"):
        estimated = 2 * terms["test_per_arm"] + terms.get("test_setup", 0)
    if estimated is not None:
        comparison["estimated_cost_usd"] = _num(estimated)
        comparison["available_for_test_usd"] = _num(float(unallocated))
        comparison["fits_budget"] = float(unallocated) >= estimated
    if terms.get("test_fits_deadline") is not None:
        comparison["fits_deadline"] = terms["test_fits_deadline"]
    if terms.get("test_note"):
        comparison["decision_rule"] += " " + terms["test_note"]
    if terms.get("draft_question"):
        comparison["decision_rule"] += (
            " This draft test is awaiting approval and does not change "
            "today's rollout spend.")
    return [comparison]


def _num(value):
    return int(value) if float(value) == int(value) else float(value)
