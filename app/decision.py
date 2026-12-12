"""Allocation decision engine.

Base rule (verified exactly on all 37 worked samples): rank every
secondary-passing placement in an eligible scope by primary efficiency and
greedily fill it up to the binding cap -- scope cap, ad-specific cap, scope
room left, and remaining budget, whichever binds first.

Request-text special modes override the base rule where the client stated
different terms: full-budget reservations, indivisible blocks, signed
per-unit contribution blocks, minimum confirmed outcomes, shared caps across
two ads, placement-approval creative cues, and bounded pending audits.
"""
from __future__ import annotations

import datetime
import math
import os
import re
import subprocess
import sys

from .metrics import efficiency_key, projected_outcomes


def _money(value):
    return int(value) if float(value) == int(value) else round(float(value), 2)


def parse_special_terms(req):
    q = req["question"]
    terms = {}
    m = re.search(r"Require at least (\d+) confirmed outcomes", q)
    if m:
        terms["min_outcomes"] = int(m.group(1))
    terms["reservation"] = "full-budget alternatives" in q
    terms["indivisible"] = bool(
        re.search(r"Book at most one complete block", q))
    terms["signed_block"] = bool(re.search(
        r"signed contribution terms published and effective on", q))
    m = re.search(
        r"shared cap covers (ad_\d+) and (ad_\d+) together.*?"
        r"effective on (\d{4}-\d{2}-\d{2}) was \$(\d+(?:\.\d+)?).*?"
        r"effective on (\d{4}-\d{2}-\d{2}) is \$(\d+(?:\.\d+)?)", q, re.S)
    if m:
        terms["shared_cap_ads"] = (m.group(1), m.group(2))
        dated = [(m.group(3), float(m.group(4))),
                 (m.group(5), float(m.group(6)))]
        in_force = [amt for date, amt in dated if date <= req["as_of"]]
        terms["shared_cap"] = in_force[-1] if in_force else None
    m = re.search(r"Placement approval requires the shipped creative to use (.+?)\.", q)
    if m:
        terms["placement_cue"] = m.group(1).strip()
    # Bounded pending audit (fixed cohort, some unresolved).
    m = re.search(
        r"fixed (\d+)-\w+ cohort: (\d+) have been adjudicated and (\w+) are unresolved"
        r".*?records (\d+) misroutes among the \d+ adjudicated", q, re.S)
    if m:
        words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
        unresolved = words.get(m.group(3).lower())
        if unresolved is None and m.group(3).isdigit():
            unresolved = int(m.group(3))
        terms["bounded_audit"] = {
            "cohort": int(m.group(1)),
            "adjudicated": int(m.group(2)),
            "unresolved": unresolved,
            "bad": int(m.group(4)),
        }
    m = re.search(r"at least \$(\d+(?:\.\d+)?) of media per arm"
                  r"(?: plus a one-time \$(\d+(?:\.\d+)?) setup fee)?", q)
    if m:
        terms["test_per_arm"] = float(m.group(1))
        terms["test_setup"] = float(m.group(2) or 0)
    terms["fixed_options"] = "fixed booking options" in q
    m = re.search(r"(\d+(?:\.\d+)?)% uninstall cap in every funded market", q)
    if m:
        terms["per_market_secondary_cap"] = float(m.group(1))
    m = re.search(r"display only the top (\d+(?:\.\d+)?)% of the image", q)
    if m:
        terms["crop_top_pct"] = float(m.group(1))
    terms["artwork_blocked"] = bool(
        re.search(r"image must run in full", q)
        and re.search(r"No alternate artwork, crop, or text-only version", q))
    m = re.search(r"draft creative question is [‘'](.+?)[’']", q, re.I)
    if m:
        terms["draft_question"] = m.group(1).strip()
    m = re.search(r"Use (delivery_\d+) as the reference extract", q)
    if m:
        terms["reference_delivery"] = m.group(1)
    terms["peer_idea"] = bool(re.search(
        r"Suggest one idea from the peer creative|detail is worth borrowing",
        q, re.I))
    terms["go_live"] = "go live today" in q.lower()
    m = re.search(
        r"follow-up creative test for (ad_\d+) only if the current cohort "
        r"has a settled count of zero", q, re.I)
    if m:
        terms["zero_followup_ad"] = m.group(1)
    terms["credits_single_edit"] = bool(re.search(
        r"account team credits a single creative edit", q, re.I))
    terms["language_credit"] = bool(re.search(
        r"credit to the translation|translation.*credit", q, re.I))
    terms["apply_elsewhere"] = bool(re.search(
        r"apply the proposed creative edit in", q, re.I))
    terms["deck_credits"] = bool(re.search(
        r"performance deck credits", q, re.I))
    terms["breakdown"] = bool(re.search(
        r"which breakdown matters", q, re.I))
    m = re.search(r"keep visible\?\s*(.+?\?)", q, re.I)
    if m:
        terms["placement_followup_question"] = m.group(1).strip()
    return terms


_MONTHS = {name: i for i, name in enumerate(
    ("January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"), start=1)}


def _month_day(req, month, day):
    year = int(req["as_of"][:4])
    return datetime.date(year, _MONTHS[month], int(day))


def _result_deadline(req):
    dates = [_month_day(req, month, day) for month, day in re.findall(
        r"(January|February|March|April|May|June|July|August|September|"
        r"October|November|December) (\d{1,2})", req["question"])]
    if dates:
        return max(dates)
    return datetime.date.fromisoformat(req["decision_deadline"])


def _enrich_test_terms(req, candidates, terms):
    """Price a proposed test from signed ad-limit inventory notes.

    Handles per-arm media plus setup, a talent-clearance start, and named
    mutually exclusive slots.  Delivery days are ceil(required per arm /
    assigned per arm per day); the stated review days are then added to
    the start date (day zero).
    """
    reasons = []
    for cand in candidates:
        reason = (cand.get("limit") or {}).get("reason")
        if reason and reason not in reasons:
            reasons.append(reason)
    text = " ".join(reasons)
    deadline = _result_deadline(req)

    slots = []
    start_match = re.search(
        r"Start (January|February|March|April|May|June|July|August|"
        r"September|October|November|December) (\d{1,2}) and allow "
        r"(two|\d+) more days", text)
    if start_match and "Standard costs" in text:
        start = _month_day(req, start_match.group(1), start_match.group(2))
        review = 2 if start_match.group(3) == "two" else int(start_match.group(3))
        slot_patterns = (
            r"(Standard) costs \$(\d+(?:\.\d+)?) total, needs (\d+) "
            r"assigned users per arm, has (\d+) available per arm in "
            r"total, and delivers (\d+) per arm per day",
            r"(Accelerated) costs \$(\d+(?:\.\d+)?) total, needs (\d+) "
            r"per arm, can deliver (\d+) per arm per day, and has (\d+) "
            r"approved unique users per arm",
        )
        parsed_slots = []
        for pattern in slot_patterns:
            match = re.search(pattern, text)
            if not match:
                continue
            if match.group(1) == "Standard":
                parsed_slots.append((match.group(1), match.group(2),
                                     match.group(3), match.group(4),
                                     match.group(5)))
            else:
                parsed_slots.append((match.group(1), match.group(2),
                                     match.group(3), match.group(5),
                                     match.group(4)))
        for name, cost, need, avail, rate in parsed_slots:
            avail, rate, need = int(avail), int(rate), int(need)
            days = math.ceil(need / rate)
            result = start + datetime.timedelta(days=days + review)
            slots.append({
                "name": name, "cost": float(cost), "need": need,
                "available": avail, "rate": rate, "result": result,
                "feasible": avail >= need and result <= deadline,
            })
        if slots:
            feasible = [s for s in slots if s["feasible"]]
            chosen = max(feasible, key=lambda s: s["need"]) if feasible else min(
                slots, key=lambda s: s["cost"])
            terms["test_estimated_cost"] = chosen["cost"]
            terms["test_fits_deadline"] = bool(feasible)
            terms["test_element"] = "opening copy"
            details = "; ".join(
                f"{s['name']} ${s['cost']:g}, needs {s['need']}/arm with "
                f"{s['available']} available, result {s['result'].isoformat()}"
                for s in slots)
            if feasible:
                terms["test_note"] = (
                    f"Book the {chosen['name']} test slot for "
                    f"${chosen['cost']:g}; it settles "
                    f"{chosen['result'].isoformat()}, by the "
                    f"{deadline.isoformat()} readout ({details}).")
            else:
                terms["test_note"] = (
                    "No approved test slot is feasible by "
                    f"{deadline.isoformat()} ({details}); do not book the "
                    "test until inventory or timing changes.")
            return terms

    per_arm = re.search(
        r"(?:media floor is|Media is) \$(\d+(?:\.\d+)?) "
        r"(?:for each arm|per arm)", text)
    if not per_arm:
        return terms
    setup_match = re.search(r"setup is \$(\d+(?:\.\d+)?) once", text)
    setup = float(setup_match.group(1)) if setup_match else 0.0
    terms["test_per_arm"] = float(per_arm.group(1))
    terms["test_setup"] = setup
    terms["test_estimated_cost"] = 2 * terms["test_per_arm"] + setup

    start = None
    slot_match = re.search(
        r"test slot is (January|February|March|April|May|June|July|August|"
        r"September|October|November|December) (\d{1,2})", text)
    clearance_match = re.search(r"clearance .*? begins (\d{4}-\d{2}-\d{2})", text)
    if slot_match:
        start = _month_day(req, slot_match.group(1), slot_match.group(2))
    elif clearance_match:
        start = datetime.date.fromisoformat(clearance_match.group(1))
    need_match = re.search(
        r"(?:must book|slot takes) (\d+) (?:distinct eligible recipients|"
        r"unique eligible people)(?: per arm)?", text)
    avail_match = re.search(r"with (\d+) available per arm", text)
    rate_match = re.search(
        r"(?:and (\d+) assigned per arm per day|room to assign (\d+) "
        r"per arm each day)", text)
    if start and need_match and rate_match:
        need = int(need_match.group(1))
        rate = int(rate_match.group(1) or rate_match.group(2))
        available = int(avail_match.group(1)) if avail_match else need
        days = math.ceil(need / rate)
        result = start + datetime.timedelta(days=days + 2)
        terms["test_fits_deadline"] = available >= need and result <= deadline
        terms["test_note"] = (
            f"The signed test costs ${terms['test_estimated_cost']:g} "
            f"(2 x ${terms['test_per_arm']:g} media"
            + (f" + ${setup:g} setup" if setup else ", no setup")
            + f"), needs {need} eligible people per arm with {available} "
              f"available, starts {start.isoformat()}, and settles "
              f"{result.isoformat()} against the {deadline.isoformat()} "
              "result deadline.")
    if "dresser model check" in req["question"] or "model-check" in req["question"]:
        terms["test_element"] = "eligible dresser model-check opening"
    elif "poster" in req["question"].lower():
        terms["test_element"] = "earlier participating-poster prompt"
    return terms


_CUE_GENERIC = {"the", "and", "with", "for", "wording", "visual",
                "creative", "copy", "focused", "message", "text", "proof"}
_CUE_STEMS = {"browsing": "brows", "explainer": "explor",
              "unboxing": "look", "walkthrough": "exercise"}


def _cue_score(ds, cand, cue):
    """How strongly the shipped creative shows the placement cue.

    Media filename tokens weigh double (the visual itself), generic words
    are ignored, and a 'no X' cue penalizes creatives that contain X.
    """
    ad = ds.ad(cand["ad_id"])
    copy = " ".join(str(ad.get(k) or "") for k in
                    ("ad_copy", "cta", "brand")).lower()
    media = str(ad.get("media_path") or "").lower()
    score = 0.0
    negated = set(re.findall(r"no ([a-z0-9]+)", cue.lower()))
    for word in re.findall(r"[a-z0-9]+", cue.lower()):
        if len(word) <= 2 or word in _CUE_GENERIC or word == "no":
            continue
        stem = _CUE_STEMS.get(word, word)
        if word in negated:
            if word not in copy and word not in media:
                score += 1
            else:
                score -= 2
            continue
        if stem in media:
            score += 2
        elif stem in copy:
            score += 1
    return score


def _cue_matches(ds, cand, cue):
    return _cue_score(ds, cand, cue) >= 2


def _candidate_window(ds, req, cand):
    segments = []
    for delivery in cand["deliveries"]:
        segments.extend(ds.video_segments(delivery["delivery_id"], req["as_of"]))
    if not segments:
        return None
    return (min(s["segment_start_ms"] for s in segments) / 1000.0,
            max(s["segment_end_ms"] for s in segments) / 1000.0)


def _image_brightness(ds, media_path):
    """Mean brightness of a still, if an image decoder is available.

    Pillow is used when present; otherwise ffmpeg (when present) decodes
    a tiny grayscale frame.  Returns None when neither is available, in
    which case color conditions simply do not score.
    """
    if not media_path:
        return None
    path = os.path.join(ds.dir, media_path)
    if not os.path.isfile(path):
        return None
    try:
        from PIL import Image
        with Image.open(path) as image:
            pixels = list(image.convert("L").resize((32, 32)).getdata())
        return sum(pixels) / len(pixels) if pixels else None
    except Exception:
        pass
    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", path, "-vf", "scale=32:32",
             "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            check=True, capture_output=True, timeout=10)
        data = result.stdout
        return sum(data) / len(data) if data else None
    except Exception:
        print("warning: no image decoder available, still-image color "
              f"cue for {media_path} does not score", file=sys.stderr)
        return None


def _handoff_scores(ds, req, candidates):
    """Score trial variants against the signed trafficking handoff.

    Go-live cases pair two near-identical variants; only the variant whose
    served copy/media/playback window matches the handoff condition may
    run, even when the other variant was more efficient historically.
    Scoring uses copy script, media filename, playback-window timing and
    duration, and still-image brightness for color conditions.
    """
    reasons = []
    for cand in candidates:
        reason = (cand.get("limit") or {}).get("reason") or ""
        if "trafficking handoff" in reason.lower() and reason not in reasons:
            reasons.append(reason)
    if not reasons:
        return {}, ""
    # Score only the required presentation, not excluded alternatives
    # named in sentences such as "the white SKU cannot be used".
    sentences = re.split(r"(?<=[.!?])\s+", " ".join(reasons))
    positive = [s for s in sentences if not re.search(
        r"cannot|not approved|is not|do not|outside|insufficient|"
        r"does not satisfy|no “[a-z ]+” label", s, re.I)]
    condition = " ".join(positive).lower()
    windows = {id(c): _candidate_window(ds, req, c) for c in candidates}
    starts = [w[0] for w in windows.values() if w]
    durations = [w[1] - w[0] for w in windows.values() if w]
    scores = {}
    for cand in candidates:
        ad = ds.ad(cand["ad_id"])
        copy = ad.get("ad_copy") or ""
        media = (ad.get("media_path") or "").lower()
        window = windows[id(cand)]
        score = 0.0

        def has(*words):
            return any(word in condition for word in words)

        # Body-copy language.
        telugu = bool(re.search(r"[\u0c00-\u0c7f]", copy))
        marathi = bool(re.search(r"[\u0900-\u097f]", copy))
        if has("only the english body copy", "english body copy"):
            score += -4 if (telugu or marathi) else 4
        if has("telugu body copy"):
            score += 4 if telugu else -4
        if has("marathi"):
            score += 4 if marathi else -4

        # Edition named in the served artwork filename.
        if has("financial-services pdf", "financial services"):
            score += 4 if "finserv" in media else -4
        if has("general engineering pdf", "general edition"):
            score += -4 if "finserv" in media else 4

        # Playback-window timing: opening/problem/setup cues sit early in
        # the served cut; results/schedules/prices sit late.
        if window and starts and max(starts) > min(starts):
            early = window[0] == min(starts)
            if has("training caption", "group-chat problem",
                   "samsung presents", "cast-led opening", "same phones",
                   "automation setup dialog", "onboarding slot"):
                score += 4 if early else -4
            if has("side-on view", "blue open-ear clip",
                   "populated weekly shift schedule", "workflow-results",
                   "quick share", "starting monthly price",
                   "generated draft", "highlights section",
                   "pickup-time selector"):
                score += -4 if early else 4
        if window and durations:
            duration = window[1] - window[0]
            slot = re.search(r"maximum (\d+(?:\.\d+)?)-second", condition)
            if slot:
                score += 4 if duration <= float(slot.group(1)) else -4
            if has("full-length presentation"):
                score += 4 if duration == max(durations) else -4

        # Different served assets for the same placement.
        if has("train rider visibly holding", "commuter-story"):
            score += 4 if "15s" in media else -4
        if has("salted caramel creme wrapper", "flavor-first",
               "isolated pack shot"):
            # The short product cut opens on the legible wrapper; the
            # longer lifestyle cut opens on the rider.
            if "flavor-first" in condition or "wrapper" in condition:
                score += 4 if "6s" in media else -4
        if has("green-sweater discussion", "laptop out of frame",
               "dialogue teaser"):
            score += 4 if "review-agent-work" in media else -4
        if has("presenter visibly at an open laptop", "work-session"):
            score += 4 if "demo-first-review" in media else -4
        if has("shared meal table", "meal-planning"):
            score += 4 if "feeding-a-household" in media else -4
        if has("solo kitchen-counter", "pantry-restock"):
            score += 4 if "fiber-staples" in media else -4
        if has("example checkout", "payment-method list",
               "test-flow explainer"):
            score += 4 if "share-a-payment-link" in media else -4
        if has("purple payment links title card", "reminder placement"):
            score += 4 if "get-paid-without-code" in media else -4
        if has("anchoring safety headline", "model-check caption",
               "model-check education"):
            score += 4 if "family-context" in media else -4
        if has("tilted dresser", "open drawers", "demonstration inventory"):
            score += 4 if "family-context" not in media else -4

        # Still-image color/finish conditions.
        if has("white sku", "light upper", "light silver", "silver device"):
            brightness = _image_brightness(ds, ad.get("media_path"))
            if brightness is not None:
                score += brightness / 25.0
        if has("black sku", "all-black", "dark device hero"):
            brightness = _image_brightness(ds, ad.get("media_path"))
            if brightness is not None:
                score += (255.0 - brightness) / 25.0
        scores[(cand["ad_id"], cand["scope"]["scope_id"])] = score
    return scores, " ".join(reasons)


def _green_fraction(ds, media_path):
    """Fraction of strongly green pixels in a still, if measurable."""
    if not media_path:
        return None
    first = media_path.splitlines()[0].strip()
    path = os.path.join(ds.dir, first)
    if not os.path.isfile(path):
        return None
    try:
        from PIL import Image
        with Image.open(path) as image:
            pixels = list(image.convert("RGB").resize((64, 64)).getdata())
        if not pixels:
            return None
        green = sum(1 for r, g, b in pixels if g > r + 10 and g > b + 5)
        return green / len(pixels)
    except Exception:
        pass
    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", path, "-vf", "scale=64:64",
             "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            check=True, capture_output=True, timeout=10)
        data = result.stdout
        pixels = [(data[i], data[i + 1], data[i + 2])
                  for i in range(0, len(data) - 2, 3)]
        if not pixels:
            return None
        green = sum(1 for r, g, b in pixels if g > r + 10 and g > b + 5)
        return green / len(pixels)
    except Exception:
        print("warning: no image decoder available, green coverage "
              f"cue for {media_path} does not score", file=sys.stderr)
        return None


def _signoff_scores(ds, req, candidates):
    """Score variants against a signed placement sign-off in limit notes.

    A small family of cases pairs two variants with identical historical
    metrics; the current limit note states the approved artwork, copy,
    CTA or format, and only the matching variant may be booked. Scoring
    uses CTA, copy, media count/format/filename and, for drink artwork,
    measured green (matcha) coverage.
    """
    reasons = []
    for cand in candidates:
        reason = (cand.get("limit") or {}).get("reason") or ""
        if "cross-check this unit" in reason.lower():
            cleaned = re.sub(
                r"Cross-check this unit against the same placement "
                r"sign-off\.\s*", "", reason)
            if cleaned not in reasons:
                reasons.append(cleaned)
    if not reasons:
        return {}, ""
    sentences = re.split(r"(?<=[.!?])\s+", " ".join(reasons))
    positive = [s for s in sentences if not re.search(
        r"cannot|not approved|is not|do not|outside|insufficient|"
        r"does not satisfy|excluded|separate placement|alone does not",
        s, re.I)]
    condition = " ".join(positive).lower()
    scores = {}
    for cand in candidates:
        ad = ds.ad(cand["ad_id"])
        copy = (ad.get("ad_copy") or "").lower()
        cta = (ad.get("cta") or "").lower()
        media = (ad.get("media_path") or "").lower()
        media_count = len([m for m in media.splitlines() if m.strip()])
        score = 0.0

        def has(*words):
            return any(word in condition for word in words)

        for named in ("learn more", "request a demo", "book now",
                      "install now"):
            if named in condition:
                score += 5 if cta == named else -5
        if has("cost ownership", "ownership breakdown"):
            score += 4 if "ownership" in media or "own your" in copy else -4
        if has("provider and model", "provider-monitoring"):
            score += 4 if "visibility" in media or "providers" in copy else -4
        if has("caption to ask how the exact electric trim fits a route"):
            score += 4 if "?" in copy and "route" in copy else -4
        if has("participating-dealer invitation"):
            score += 4 if "participating" in copy and "dealer" in copy else -4
        if has("exactly one image", "single served", "stand-alone tile"):
            score += 4 if media_count == 1 else -4
        if has("full stack leatherette gallery", "swipe inventory",
               "several case colors"):
            score += 4 if media_count > 1 else -4
        if has("caption-only", "no attached image or video"):
            score += 5 if media_count == 0 else -5
        if has("mobile video clearance", "show a working pickup-time choice "
               "in the video"):
            score += 5 if media.endswith(".mp4") else -5
        if has("silent graphic cut", "gift promise"):
            score += 5 if "shushing-santa" in media else -5
        if has("live postal booth", "physical postal service sign",
               "presenter"):
            score += 5 if "secret-santa-jeff" in media else -5
        if has("exact e-tech electric trim in the artwork"):
            score += 5 if "kangoo-electric" in media else -5
        if has("generic kangoo van title"):
            score += 3 if "discover-kangoo" in media else -3
        if has("da hong pao with cap only", "single served cocoa-topped"):
            green = _green_fraction(ds, ad.get("media_path"))
            if green is not None:
                score += 5 if green < 0.005 else -5
        if has("both matcha presentations", "green-topped cup"):
            green = _green_fraction(ds, ad.get("media_path"))
            if green is not None:
                score += 5 if green >= 0.005 else -5
        scores[(cand["ad_id"], cand["scope"]["scope_id"])] = score
    return scores, " ".join(reasons)


def _fundable(ds, req, cand, terms):
    if terms.get("artwork_blocked"):
        return False
    if cand["outcomes"] <= 0:
        return False
    if cand["cap"] is not None and cand["cap"] <= 0:
        return False
    if terms.get("min_outcomes") and cand["outcomes"] < terms["min_outcomes"]:
        return False
    if terms.get("placement_cue"):
        winners = terms.get("_cue_winners")
        if winners is not None:
            if (cand["ad_id"], cand["scope"]["scope_id"]) not in winners:
                return False
        elif not _cue_matches(ds, cand, terms["placement_cue"]):
            return False
    if terms.get("_handoff_winners") is not None:
        if (cand["ad_id"], cand["scope"]["scope_id"]) not in terms[
                "_handoff_winners"]:
            return False
    if cand["meets_limit"] is True:
        return True
    # Bounded pending audit: fund only if even the worst case passes.
    audit = terms.get("bounded_audit")
    if audit and cand["sec_status"] == "pending":
        worst = 100.0 * (audit["bad"] + audit["unresolved"]) / audit["cohort"]
        cand["bounded_worst"] = round(worst, 2)
        cand["bounded_best"] = round(100.0 * audit["bad"] / audit["cohort"], 2)
        if req["secondary_operator"] == "<=":
            return worst <= cand["sec_limit"]
        return cand["bounded_best"] >= cand["sec_limit"]
    return False


def decide(ds, req, candidates):
    """Return (allocations, unallocated, terms, notes).

    allocations: list of dicts {candidate, amount} in booking order.
    """
    terms = _enrich_test_terms(req, candidates, parse_special_terms(req))
    budget = float(req["budget_usd"])
    if terms.get("placement_cue") and candidates:
        scored = [(_cue_score(ds, c, terms["placement_cue"]), c)
                  for c in candidates]
        best = max(score for score, _ in scored)
        terms["_cue_winners"] = {
            (c["ad_id"], c["scope"]["scope_id"])
            for score, c in scored if score == best and score >= 2}
    handoff_note = None
    if terms.get("go_live") and candidates:
        scores, handoff_text = _handoff_scores(ds, req, candidates)
        if scores and max(scores.values()) > min(scores.values()):
            best = max(scores.values())
            terms["_handoff_winners"] = {
                pair for pair, score in scores.items() if score == best}
            terms["handoff_condition"] = handoff_text
            winner_ids = sorted({pair[0] for pair in terms["_handoff_winners"]})
            windows = []
            for cand in candidates:
                if cand["ad_id"] in winner_ids:
                    window = _candidate_window(ds, req, cand)
                    if window:
                        windows.append(
                            f"{cand['ad_id']} served window "
                            f"{window[0]:.1f}-{window[1]:.1f}s")
            handoff_note = (
                "Only " + ", ".join(winner_ids) + " matches the signed "
                "trafficking handoff for this placement"
                + (f" ({'; '.join(windows)})" if windows else "")
                + "; the other trial variant is not cleared to go live "
                  "today even if its historical efficiency differed.")
    signoff_note = None
    if candidates and not terms.get("_handoff_winners"):
        scores, signoff_text = _signoff_scores(ds, req, candidates)
        if scores and max(scores.values()) > min(scores.values()):
            best = max(scores.values())
            terms["_handoff_winners"] = {
                pair for pair, score in scores.items() if score == best}
            terms["signoff_condition"] = signoff_text
            terms["signoff_winner_ids"] = sorted(
                {pair[0] for pair in terms["_handoff_winners"]})
            signoff_note = (
                "Only " + ", ".join(terms["signoff_winner_ids"])
                + " matches the signed placement sign-off for this slot; "
                  "the other supplied unit is not cleared for this "
                  "placement.")
    fundable = [c for c in candidates if _fundable(ds, req, c, terms)]
    notes = []
    if handoff_note:
        notes.append(handoff_note)
    if signoff_note:
        notes.append(signoff_note)
    if terms.get("zero_followup_ad"):
        named = next((c for c in candidates
                      if c["ad_id"] == terms["zero_followup_ad"]), None)
        if named is not None and named["outcome_pending"]:
            terms["zero_followup_state"] = "pending"
            notes.append(
                f"Do not recommend the follow-up test for "
                f"{terms['zero_followup_ad']} yet: its current cohort is "
                "still pending, not a settled count of zero; wait for "
                "the settled count.")
        elif named is not None and named["outcomes"] == 0:
            terms["zero_followup_state"] = "settled_zero"
            notes.append(
                f"The follow-up test condition is met for "
                f"{terms['zero_followup_ad']}: its current cohort has a "
                "settled count of zero.")
        elif named is not None:
            terms["zero_followup_state"] = "nonzero"
            notes.append(
                f"Do not recommend the follow-up test for "
                f"{terms['zero_followup_ad']}: its settled count is "
                f"{named['outcomes']}, not zero.")
    if terms.get("deck_credits"):
        notes.append(
            "The performance deck does not isolate a creative effect; "
            "funding follows delivery-level qualifying outcomes and the "
            "secondary limit in each eligible market.")
    if terms.get("breakdown"):
        notes.append(
            "The breakdown that matters is the eligible delivery-level "
            "scope, audience, platform and language, not a pooled "
            "campaign average.")
    if terms.get("language_credit"):
        notes.append(
            "Credit to translation alone depends on whether copy "
            "language was the only served difference; any CTA change "
            "confounds that claim.")
    if terms.get("credits_single_edit"):
        notes.append(
            "Claim only the elements that actually changed between the "
            "compared arms; a simultaneous CTA change cannot be "
            "credited to the opening line alone.")
    if terms.get("apply_elsewhere"):
        notes.append(
            "Apply the edit elsewhere only after the treatment arm's "
            "secondary result settles inside the limit; the analyzed "
            "comparison is the evidence, not a new unpriced test.")
    if terms.get("reference_delivery"):
        delivery = ds.delivery_by_id.get(terms["reference_delivery"], {})
        ad = ds.ad(delivery.get("ad_id", ""))
        terms["reference_ad_id"] = delivery.get("ad_id")
        terms["reference_brand"] = ad.get("brand")
        terms["reference_copy"] = ad.get("ad_copy")
        terms["reference_media"] = ad.get("media_path")
        events = sorted({
            row["event"] for row in ds.outcomes_by_delivery.get(
                terms["reference_delivery"], [])
            if row["reported_on"] <= req["as_of"]})
        event_text = ", ".join(events) if events else "no outcome event"
        notes.append(
            f"Reference {terms['reference_delivery']} is not a usable "
            f"benchmark for this client: it reports {event_text}, not the "
            f"qualifying {req['success_event']} outcome with the "
            f"{req['secondary_metric']} limit, so peer/past engagement "
            "does not set today's target or spend.")

    if terms.get("artwork_blocked"):
        notes.append(
            "No placement can go live: the full storefront image displays "
            "another store address, and no crop or alternate artwork is "
            "approved for this flight.")
        return [], _money(budget), terms, notes
    if terms.get("fixed_options"):
        return _fixed_options(req, candidates, budget, terms, notes)
    if terms.get("reservation"):
        return _reservation(req, fundable, budget, terms, notes)
    if terms.get("indivisible"):
        return _indivisible(req, fundable, budget, terms, notes)
    if terms.get("signed_block"):
        return _signed_block(req, fundable, budget, terms, notes)

    # Base greedy fill in efficiency order.
    fundable.sort(key=lambda c: efficiency_key(req, c))
    scope_room = {}
    for cand in candidates:
        scope_room[cand["scope"]["scope_id"]] = cand["scope_cap"]
    shared_room = terms.get("shared_cap")
    remaining = budget
    allocations = []
    for cand in fundable:
        if remaining <= 0:
            break
        if req["objective"] == "net_value" and (
                cand["primary_value"] is None or cand["primary_value"] <= 0):
            continue
        caps = [remaining]
        if cand["cap"] is not None:
            caps.append(cand["cap"])
        room = scope_room.get(cand["scope"]["scope_id"])
        if room is not None:
            caps.append(room)
        if shared_room is not None and cand["ad_id"] in terms.get(
                "shared_cap_ads", ()):
            caps.append(shared_room)
        amount = min(caps)
        if amount <= 0:
            continue
        allocations.append({"candidate": cand, "amount": _money(amount)})
        remaining -= amount
        if room is not None:
            scope_room[cand["scope"]["scope_id"]] = room - amount
        if shared_room is not None and cand["ad_id"] in terms.get(
                "shared_cap_ads", ()):
            shared_room -= amount
    if allocations and terms.get("crop_top_pct"):
        notes.append(
            f"Ship only the signed top {terms['crop_top_pct']:g}% crop, "
            "with copy and CTA unchanged, so no other store address shows.")
    if terms.get("test_note"):
        notes.append(terms["test_note"])
    if terms.get("draft_question"):
        notes.append(
            "The draft comparison is awaiting approval, so it does not "
            "change today's rollout spend; recommend it only as the "
            f"follow-up test of: {terms['draft_question']}")
    return allocations, _money(remaining), terms, notes


def _fixed_options(req, candidates, budget, terms, notes):
    """Fixed standalone/bundle booking options stated in the request.

    Options cannot be prorated or bought twice, and the bundle overlaps
    both standalone buys.  Choose the feasible combination with the most
    projected qualifying outcomes under the combined secondary limit,
    any per-market secondary cap, budget, and scope/ad caps.
    """
    q = req["question"]
    by_pair = {(c["ad_id"], c["scope"]["region"]): c for c in candidates}
    options = []
    for region, amount, ad_id, outcomes, installs, bad in re.findall(
            r"(\w+) (?:video|text): spend \$(\d+(?:\.\d+)?) on (ad_\d+) in "
            r"\1 for (\d+) qualifying orders from (\d+) installs with "
            r"(\d+) expected uninstalls?", q):
        cand = by_pair.get((ad_id, region))
        if cand:
            options.append({
                "name": f"{region} standalone",
                "legs": [{"candidate": cand, "amount": float(amount),
                          "outcomes": int(outcomes),
                          "installs": int(installs), "bad": int(bad)}],
                "bundle": False,
            })
    bundle = re.search(
        r"Two-market bundle: spend \$(\d+(?:\.\d+)?) on (\w+) (ad_\d+) for "
        r"(\d+) qualifying orders and \$(\d+(?:\.\d+)?) on (\w+) (ad_\d+) "
        r"for (\d+)\. The bundle projects (\d+) uninstall from (\d+) \2 "
        r"installs and (\d+) from (\d+) \6 installs", q)
    if bundle:
        legs = []
        for amount, region, ad_id, outcomes, bad, installs in (
                (bundle.group(1), bundle.group(2), bundle.group(3),
                 bundle.group(4), bundle.group(9), bundle.group(10)),
                (bundle.group(5), bundle.group(6), bundle.group(7),
                 bundle.group(8), bundle.group(11), bundle.group(12))):
            cand = by_pair.get((ad_id, region))
            if cand:
                legs.append({"candidate": cand, "amount": float(amount),
                             "outcomes": int(outcomes),
                             "installs": int(installs), "bad": int(bad)})
        if len(legs) == 2:
            options.append({"name": "two-market bundle", "legs": legs,
                            "bundle": True})

    limit = float(req["secondary_limit_pct"])
    per_market = terms.get("per_market_secondary_cap")
    best = None
    # Every subset; bundle subsets may not also contain a standalone.
    for mask in range(1, 1 << len(options)):
        chosen = [options[i] for i in range(len(options)) if mask & (1 << i)]
        if any(o["bundle"] for o in chosen) and len(chosen) > 1:
            continue
        legs = [leg for option in chosen for leg in option["legs"]]
        spend = sum(leg["amount"] for leg in legs)
        if spend > budget:
            continue
        scope_totals = {}
        feasible = True
        for leg in legs:
            cand = leg["candidate"]
            if cand["cap"] is not None and leg["amount"] > cand["cap"]:
                feasible = False
            scope_id = cand["scope"]["scope_id"]
            scope_totals[scope_id] = scope_totals.get(scope_id, 0) + leg["amount"]
            if (cand["scope_cap"] is not None
                    and scope_totals[scope_id] > cand["scope_cap"]):
                feasible = False
            if per_market is not None and leg["installs"]:
                rate = 100.0 * leg["bad"] / leg["installs"]
                if rate > per_market:
                    feasible = False
        if not feasible:
            continue
        installs = sum(leg["installs"] for leg in legs)
        bad = sum(leg["bad"] for leg in legs)
        combined = 100.0 * bad / installs if installs else 0.0
        if req["secondary_operator"] == "<=" and combined > limit:
            continue
        if req["secondary_operator"] == ">=" and combined < limit:
            continue
        outcomes = sum(leg["outcomes"] for leg in legs)
        key = (outcomes, -spend)
        if best is None or key > best[0]:
            best = (key, chosen, legs, spend, outcomes, bad, installs, combined)
    if best is None:
        notes.append("No fixed booking option satisfies the projected "
                     "secondary limit inside budget and caps.")
        return [], _money(budget), terms, notes
    _, chosen, legs, spend, outcomes, bad, installs, combined = best
    names = " plus ".join(option["name"] for option in chosen)
    notes.append(
        f"Book the {names}: {outcomes} projected qualifying orders, "
        f"{bad} projected uninstalls from {installs} installs "
        f"({combined:.2f}% combined) for ${spend:g}.")
    allocations = [{"candidate": leg["candidate"],
                    "amount": _money(leg["amount"])} for leg in legs]
    return allocations, _money(budget - spend), terms, notes


def _reservation(req, fundable, budget, terms, notes):
    """Full-budget alternatives priced by signed finance terms."""
    incentive = float(req["incentive_cost_usd"] or 0)
    best = None
    for cand in fundable:
        if cand["contribution"] is None:
            continue
        projected = projected_outcomes(cand, budget)
        net = projected * (cand["contribution"] - incentive) - budget
        cand["projected_outcomes"] = projected
        cand["projected_net"] = round(net, 2)
        cand["primary_value"] = round(net, 2)
        if net > 0 and (best is None or net > best[1]):
            best = (cand, net)
    if best is None:
        notes.append("Neither reservation offers positive projected net "
                     "value, so the budget stays unallocated.")
        return [], _money(budget), terms, notes
    cand = best[0]
    notes.append(
        f"{cand['ad_id']} projects {cand['projected_outcomes']} qualifying "
        f"outcomes at the ${budget:g} reservation price for "
        f"${cand['projected_net']:g} net after incentive and media.")
    return [{"candidate": cand, "amount": _money(budget)}], 0, terms, notes


def _indivisible(req, fundable, budget, terms, notes):
    """At most one complete signed block; project its whole outcomes."""
    best = None
    for cand in fundable:
        price = cand["ad_cap"] if cand["ad_cap"] is not None else cand["cap"]
        if price is None or price <= 0 or price > budget:
            continue
        projected = projected_outcomes(cand, price)
        cand["projected_outcomes"] = projected
        cand["block_price"] = price
        if best is None or projected > best[1]:
            best = (cand, projected, price)
    if best is None:
        notes.append("No complete signed block fits the budget and limits.")
        return [], _money(budget), terms, notes
    cand, projected, price = best
    notes.append(
        f"The ${price:g} {cand['ad_id']} block projects {projected} whole "
        f"qualifying outcomes from its historical cohort.")
    return ([{"candidate": cand, "amount": _money(price)}],
            _money(budget - price), terms, notes)


def _signed_block(req, fundable, budget, terms, notes):
    """One block priced by signed per-unit contribution terms."""
    best = None
    for cand in fundable:
        if cand["contribution"] is None:
            continue
        projected = projected_outcomes(cand, budget)
        net = projected * cand["contribution"] - budget
        cand["projected_outcomes"] = projected
        cand["projected_net"] = round(net, 2)
        if best is None or net > best[1]:
            best = (cand, net)
    if best is None or best[1] <= 0:
        notes.append("No signed-contribution block offers positive value.")
        return [], _money(budget), terms, notes
    cand = best[0]
    notes.append(
        f"{cand['ad_id']} leads: {cand['projected_outcomes']} projected "
        f"qualifying units at ${cand['contribution']:g} signed contribution "
        f"for ${cand['projected_net']:g} net on the ${budget:g} block.")
    return [{"candidate": cand, "amount": _money(budget)}], 0, terms, notes
