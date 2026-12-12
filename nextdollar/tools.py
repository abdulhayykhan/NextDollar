"""Evidence retrieval tools for the Orchestrate campaign agent.

All tools are deterministic and read only the supplied dataset.  The agent
never uses evidence reported after a request's ``as_of`` cutoff; the one
exception is a *pending* report row that was itself reported on or before the
cutoff with a future ``settles_on`` date, which is how the worked samples
represent a result that is still expected.
"""
from __future__ import annotations

import csv
import os
import re
import sqlite3
from collections import defaultdict


def _table(dataset_dir, name):
    path = os.path.join(dataset_dir, name + ".sqlite")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(f"SELECT * FROM {name}")]
    finally:
        con.close()


class Dataset:
    """In-memory indexes over the supplied evidence files."""

    def __init__(self, dataset_dir):
        self.dir = dataset_dir
        self.scopes_by_case = defaultdict(list)
        for row in _table(dataset_dir, "case_scopes"):
            self.scopes_by_case[row["case_id"]].append(row)
        self.deliveries_by_scope = defaultdict(list)
        self.delivery_by_id = {}
        for row in _table(dataset_dir, "delivery_report"):
            self.deliveries_by_scope[row["scope_id"]].append(row)
            self.delivery_by_id[row["delivery_id"]] = row
        self.outcomes_by_delivery = defaultdict(list)
        for row in _table(dataset_dir, "outcome_reports"):
            self.outcomes_by_delivery[row["delivery_id"]].append(row)
        self.secondary_by_delivery = defaultdict(list)
        for row in _table(dataset_dir, "secondary_reports"):
            self.secondary_by_delivery[row["delivery_id"]].append(row)
        self.limits_by_pair = defaultdict(list)
        for row in _table(dataset_dir, "ad_limits"):
            self.limits_by_pair[(row["scope_id"], row["ad_id"])].append(row)
        self.ads = {r["ad_id"]: r for r in _table(dataset_dir, "ads")}
        self.ab_by_delivery = defaultdict(list)
        self.ab_rows = _table(dataset_dir, "ab_tests")
        for row in self.ab_rows:
            self.ab_by_delivery[row["delivery_id"]].append(row)
        self.video_by_delivery = defaultdict(list)
        for row in _table(dataset_dir, "video_segment_metrics"):
            self.video_by_delivery[row["delivery_id"]].append(row)
        self.briefs = {}
        brief_dir = os.path.join(dataset_dir, "campaign_briefs")
        if os.path.isdir(brief_dir):
            for name in sorted(os.listdir(brief_dir)):
                if not name.endswith(".md"):
                    continue
                with open(os.path.join(brief_dir, name), encoding="utf-8") as fh:
                    text = fh.read()
                m = re.search(r"Campaign ID\**\s*`?(campaign_\d+)`?", text)
                if m:
                    self.briefs[m.group(1)] = {"file": name, "text": text}

    # -- retrieval tools -------------------------------------------------
    def brief_for(self, campaign_id):
        return self.briefs.get(campaign_id)

    def scopes_for(self, case_id):
        return list(self.scopes_by_case.get(case_id, []))

    def deliveries_for_scope(self, scope_id, as_of):
        return [d for d in self.deliveries_by_scope.get(scope_id, [])
                if d["delivery_date"] <= as_of]

    def latest_outcome(self, delivery_id, event, as_of):
        """Latest qualifying-outcome snapshot reported by the cutoff.

        Outcome rows are cumulative snapshots, not increments: a later
        signed/final report replaces an earlier one for the same delivery
        and event, so reports must never be summed across snapshots.
        """
        rows = [r for r in self.outcomes_by_delivery.get(delivery_id, [])
                if r["event"] == event and r["reported_on"] <= as_of]
        # Some newer exports explicitly do not use the qualifying-outcome
        # definition (operational/dashboard/planning/provisional counts).
        # They can explain demand, but they must not replace the latest
        # signed/final qualifying snapshot.
        non_qualifying = (
            "operational dashboard", "dashboard placeholder",
            "planning deck", "planning attribution",
            "provisional browser-session", "peer exercise",
        )
        qualifying = [
            r for r in rows
            if not any(marker in (r.get("measurement_definition") or "").lower()
                       for marker in non_qualifying)
        ]
        if qualifying:
            rows = qualifying
        if not rows:
            return None
        return max(rows, key=lambda r: (r["reported_on"], r["report_id"]))

    def latest_secondary(self, delivery_id, metric, as_of):
        rows = [r for r in self.secondary_by_delivery.get(delivery_id, [])
                if r["metric"] == metric and r["reported_on"] <= as_of]
        if not rows:
            return None
        return max(rows, key=lambda r: (r["reported_on"], r["report_id"]))

    def limits_for(self, scope_id, ad_id, as_of):
        rows = [r for r in self.limits_by_pair.get((scope_id, ad_id), [])
                if r["reported_on"] <= as_of]
        return sorted(rows, key=lambda r: (r["reported_on"], r["limit_id"]))

    def current_limit(self, scope_id, ad_id, as_of):
        """The limit in force at the cutoff.

        A limit must be both reported and effective on/before ``as_of``.
        Earlier provisional quotes are superseded by later signed ones;
        a next-release limit reported today but effective after the
        operating cutoff does not authorize spend today.
        """
        rows = [r for r in self.limits_for(scope_id, ad_id, as_of)
                if r["effective_on"] <= as_of]
        return rows[-1] if rows else None

    def ab_tests_for(self, delivery_ids, as_of):
        seen = {}
        for did in delivery_ids:
            for row in self.ab_by_delivery.get(did, []):
                if row["reported_on"] <= as_of:
                    seen[row["comparison_id"]] = row
        return list(seen.values())

    def ab_arms(self, comparison_id):
        return [r for r in self.ab_rows if r["comparison_id"] == comparison_id]

    def video_segments(self, delivery_id, as_of):
        return [r for r in self.video_by_delivery.get(delivery_id, [])
                if r["reported_on"] <= as_of]

    def ad(self, ad_id):
        return self.ads.get(ad_id, {})


def read_requests(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))
