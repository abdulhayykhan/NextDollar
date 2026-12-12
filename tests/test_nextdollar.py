"""NextDollar test suite, standard library only.

Run from the submission code root or the public repository root:

    python3 -m unittest discover -s tests -v

The supplied dataset is located through NEXTDOLLAR_DATASET when set,
otherwise as ./dataset or ../dataset relative to the code root, which
covers the starter checkout, the public repository beside a dataset
checkout, and a clean code.zip extract with the dataset beside it.
Dataset-dependent tests skip with a clear message when no dataset is
present, so the suite still runs in a bare clone.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import os
import sys
import unittest
from collections import defaultdict

CODE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, CODE_ROOT)

from app import Dataset, plan_case, read_requests  # noqa: E402
from app.metrics import build_candidates, decision_metric  # noqa: E402
from app.tools import Dataset as ToolsDataset  # noqa: E402


def find_dataset():
    candidates = [os.environ.get("NEXTDOLLAR_DATASET"),
                  os.path.join(CODE_ROOT, "dataset"),
                  os.path.join(CODE_ROOT, "..", "dataset"),
                  os.path.join(os.getcwd(), "dataset")]
    for path in candidates:
        if path and os.path.isfile(
                os.path.join(path, "marketing_requests.csv")):
            return os.path.abspath(path)
    return None


DATASET_DIR = find_dataset()


def load_evaluator():
    path = os.path.join(CODE_ROOT, "evaluation", "main.py")
    spec = importlib.util.spec_from_file_location("nextdollar_evaluator", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def plan_to_row(plan):
    def compact(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return {
        "case_id": plan["case_id"],
        "allocations_json": compact(plan["allocations"]),
        "unallocated_budget_usd": str(plan["unallocated_budget_usd"]),
        "decision_metrics_json": compact(plan["decision_metrics"]),
        "creative_recommendations_json": compact(
            plan["creative_recommendations"]),
        "comparisons_json": compact(plan["comparisons"]),
        "evidence_refs_json": compact(plan["evidence_refs"]),
        "rationale": plan["rationale"],
    }


class CutoffAndPendingTests(unittest.TestCase):
    """Synthetic evidence checks that need no supplied dataset."""

    def fake_dataset(self):
        ds = ToolsDataset.__new__(ToolsDataset)
        ds.dir = "."
        ds.outcomes_by_delivery = defaultdict(list, {"d1": [
            {"report_id": "outcome-report-1", "event": "order",
             "count": 10, "reported_on": "2026-01-01",
             "measurement_definition": "signed final"},
            {"report_id": "outcome-report-2", "event": "order",
             "count": 99, "reported_on": "2026-02-01",
             "measurement_definition": "signed final"},
        ]})
        ds.secondary_by_delivery = defaultdict(list, {"d1": [
            {"report_id": "secondary-report-1", "metric": "refund_rate",
             "numerator": None, "denominator": 50,
             "reported_on": "2026-01-01", "settles_on": "2026-01-20",
             "window_days": 7},
        ]})
        ds.limits_by_pair = defaultdict(list, {("s1", "ad_01"): [
            {"limit_id": "ad-limit-1", "max_spend_usd": 100,
             "reported_on": "2026-01-01", "effective_on": "2026-01-01",
             "reason": "signed"},
            {"limit_id": "ad-limit-2", "max_spend_usd": 500,
             "reported_on": "2026-01-05", "effective_on": "2026-03-01",
             "reason": "next release"},
        ]})
        ds.deliveries_by_scope = defaultdict(list)
        ds.video_by_delivery = defaultdict(list)
        ds.ab_by_delivery = defaultdict(list)
        ds.ab_rows = []
        return ds

    def test_future_outcome_report_is_never_read(self):
        ds = self.fake_dataset()
        latest = ds.latest_outcome("d1", "order", "2026-01-15")
        self.assertEqual(latest["count"], 10)

    def test_pending_secondary_is_null_not_zero(self):
        ds = self.fake_dataset()
        latest = ds.latest_secondary("d1", "refund_rate", "2026-01-15")
        self.assertIsNone(latest["numerator"])

    def test_future_effective_limit_does_not_authorize_spend(self):
        ds = self.fake_dataset()
        current = ds.current_limit("s1", "ad_01", "2026-01-15")
        self.assertEqual(current["max_spend_usd"], 100)

    def test_pending_metric_reports_null_value_and_unknown_limit(self):
        req = {"secondary_metric": "refund_rate",
               "secondary_operator": "<="}
        cand = {"ad_id": "ad_01", "scope": {"scope_id": "s1"},
                "spend": 50.0, "outcomes": 0, "outcome_pending": True,
                "primary_name": "cost_per_outcome", "primary_unit": "USD",
                "primary_value": None, "primary_status": "pending",
                "sec_value": None, "sec_status": "pending",
                "sec_limit": 5.0, "meets_limit": None,
                "sec_num": 0, "sec_den": 0}
        metric = decision_metric(req, cand)
        self.assertIsNone(metric["qualifying_outcomes"])
        self.assertIsNone(metric["secondary"]["value"])
        self.assertIsNone(metric["secondary"]["meets_limit"])


@unittest.skipUnless(DATASET_DIR, "supplied dataset not found")
class SampleAgreementTests(unittest.TestCase):
    """The worked samples are the contract: exact agreement required."""

    @classmethod
    def setUpClass(cls):
        cls.ds = Dataset(DATASET_DIR)
        cls.requests = read_requests(os.path.join(
            DATASET_DIR, "sample_marketing_requests.csv"))
        with open(os.path.join(DATASET_DIR, "sample_output.csv"),
                  newline="", encoding="utf-8") as fh:
            cls.expected = {r["case_id"]: r for r in csv.DictReader(fh)}
        cls.plans = {req["case_id"]: plan_case(cls.ds, req)
                     for req in cls.requests}

    def test_allocation_sets_exact(self):
        for case_id, plan in self.plans.items():
            got = sorted(
                (a["ad_variant_id"], a["scope"]["scope_id"],
                 float(a["allocation_usd"])) for a in plan["allocations"])
            want = sorted(
                (a["ad_variant_id"], a["scope"]["scope_id"],
                 float(a["allocation_usd"]))
                for a in json.loads(
                    self.expected[case_id]["allocations_json"]))
            self.assertEqual(got, want, case_id)

    def test_unallocated_balances_exact(self):
        for case_id, plan in self.plans.items():
            self.assertEqual(
                float(plan["unallocated_budget_usd"]),
                float(self.expected[case_id]["unallocated_budget_usd"]),
                case_id)

    def test_decision_metrics_exact(self):
        checked = 0
        for case_id, plan in self.plans.items():
            got = {(m["ad_variant_id"], m["scope"]["scope_id"]): m
                   for m in plan["decision_metrics"]}
            for want in json.loads(
                    self.expected[case_id]["decision_metrics_json"]):
                pair = (want["ad_variant_id"], want["scope"]["scope_id"])
                self.assertIn(pair, got, f"{case_id} {pair}")
                metric = got[pair]
                self.assertEqual(metric["primary"]["value"],
                                 want["primary"]["value"],
                                 f"{case_id} {pair} primary")
                self.assertEqual(metric["secondary"]["value"],
                                 want["secondary"]["value"],
                                 f"{case_id} {pair} secondary")
                self.assertEqual(metric["secondary"]["meets_limit"],
                                 want["secondary"]["meets_limit"],
                                 f"{case_id} {pair} limit check")
                checked += 1
        self.assertEqual(checked, 270)


@unittest.skipUnless(DATASET_DIR, "supplied dataset not found")
class RawSqlOracleTests(unittest.TestCase):
    """Recompute sample metrics with direct SQL, bypassing solver code.

    This is the suite independence oracle: spend, qualifying outcomes,
    and secondary totals come from the SQLite records through queries
    written here, not through app.tools or app.metrics.
    """

    def test_sample_metrics_match_raw_sql(self):
        import sqlite3
        ds = Dataset(DATASET_DIR)
        requests = read_requests(os.path.join(
            DATASET_DIR, "sample_marketing_requests.csv"))[:6]
        checked = 0
        for req in requests:
            plan = plan_case(ds, req)
            for metric in plan["decision_metrics"]:
                scope_id = metric["scope"]["scope_id"]
                ad_id = metric["ad_variant_id"]
                con = sqlite3.connect(os.path.join(
                    DATASET_DIR, "delivery_report.sqlite"))
                try:
                    deliveries = con.execute(
                        "SELECT delivery_id, spend_usd FROM delivery_report "
                        "WHERE scope_id = ? AND ad_id = ? "
                        "AND delivery_date <= ?",
                        (scope_id, ad_id, req["as_of"])).fetchall()
                finally:
                    con.close()
                spend = round(sum(row[1] or 0 for row in deliveries), 2)
                self.assertEqual(float(metric["spend_usd"]), spend,
                                 f"{req['case_id']} {ad_id} spend")
                outcomes = 0
                pending = False
                sec_num = 0
                sec_den = 0
                for delivery_id, _spend in deliveries:
                    con = sqlite3.connect(os.path.join(
                        DATASET_DIR, "outcome_reports.sqlite"))
                    try:
                        row = con.execute(
                            "SELECT count, measurement_definition FROM "
                            "outcome_reports WHERE delivery_id = ? "
                            "AND event = ? AND reported_on <= ? "
                            "ORDER BY reported_on DESC, report_id DESC "
                            "LIMIT 1",
                            (delivery_id, req["success_event"],
                             req["as_of"])).fetchone()
                    finally:
                        con.close()
                    if row is not None and "dashboard" not in \
                            (row[1] or "").lower() and \
                            "planning" not in (row[1] or "").lower() and \
                            "provisional" not in (row[1] or "").lower() and \
                            "peer exercise" not in (row[1] or "").lower():
                        if row[0] is None:
                            pending = True
                        else:
                            outcomes += row[0]
                    con = sqlite3.connect(os.path.join(
                        DATASET_DIR, "secondary_reports.sqlite"))
                    try:
                        row = con.execute(
                            "SELECT numerator, denominator FROM "
                            "secondary_reports WHERE delivery_id = ? "
                            "AND metric = ? AND reported_on <= ? "
                            "ORDER BY reported_on DESC, report_id DESC "
                            "LIMIT 1",
                            (delivery_id, req["secondary_metric"],
                             req["as_of"])).fetchone()
                    finally:
                        con.close()
                    if row is not None and row[0] is not None:
                        sec_num += row[0]
                        sec_den += row[1] or 0
                expected_outcomes = None if pending else outcomes
                self.assertEqual(metric["qualifying_outcomes"],
                                 expected_outcomes,
                                 f"{req['case_id']} {ad_id} outcomes")
                if sec_den:
                    self.assertEqual(
                        metric["secondary"]["value"],
                        round(100.0 * sec_num / sec_den, 2),
                        f"{req['case_id']} {ad_id} secondary")
                checked += 1
        self.assertGreater(checked, 20)


@unittest.skipUnless(DATASET_DIR, "supplied dataset not found")
class ScoredRunInvariantTests(unittest.TestCase):
    """Invariants over all 500 scored plans, recomputed from source."""

    @classmethod
    def setUpClass(cls):
        cls.ds = Dataset(DATASET_DIR)
        cls.requests = read_requests(os.path.join(
            DATASET_DIR, "marketing_requests.csv"))
        cls.plans = [plan_case(cls.ds, req) for req in cls.requests]

    def test_budget_reconciliation_exact(self):
        for req, plan in zip(self.requests, self.plans):
            allocated = sum(float(a["allocation_usd"])
                            for a in plan["allocations"])
            self.assertAlmostEqual(
                allocated + float(plan["unallocated_budget_usd"]),
                float(req["budget_usd"]), places=2, msg=req["case_id"])

    def test_allocations_eligible_capped_and_secondary_passing(self):
        for req, plan in zip(self.requests, self.plans):
            candidates, scopes = build_candidates(self.ds, req)
            by_pair = {(c["ad_id"], c["scope"]["scope_id"]): c
                       for c in candidates}
            eligible = {s["scope_id"] for s in scopes if s["eligible"]}
            for alloc in plan["allocations"]:
                pair = (alloc["ad_variant_id"], alloc["scope"]["scope_id"])
                self.assertIn(pair[1], eligible, req["case_id"])
                cand = by_pair[pair]
                if cand["cap"] is not None:
                    self.assertLessEqual(
                        float(alloc["allocation_usd"]), cand["cap"] + 0.01,
                        req["case_id"])
                self.assertIsNot(cand["meets_limit"], False, req["case_id"])

    def test_no_evidence_after_cutoff(self):
        evaluator = load_evaluator()
        report_dates = evaluator._report_dates(self.ds)
        for req, plan in zip(self.requests, self.plans):
            for ref in plan["evidence_refs"]:
                reported = report_dates.get(ref["source_id"])
                if reported:
                    self.assertLessEqual(reported, req["as_of"],
                                         req["case_id"])


@unittest.skipUnless(DATASET_DIR, "supplied dataset not found")
class EvaluatorMutationTests(unittest.TestCase):
    """Negative checks: the evaluator must catch deliberately broken plans."""

    @classmethod
    def setUpClass(cls):
        cls.ds = Dataset(DATASET_DIR)
        cls.evaluator = load_evaluator()
        cls.requests = read_requests(os.path.join(
            DATASET_DIR, "marketing_requests.csv"))
        # One funded case with a secondary-passing candidate to mutate.
        for req in cls.requests:
            plan = plan_case(cls.ds, req)
            if plan["allocations"]:
                cls.req, cls.plan = req, plan
                break

    def verdict_for(self, row):
        verdicts = self.evaluator.evaluate(self.ds, [self.req], [row])
        return verdicts[0][1], verdicts[0][2]

    def test_clean_plan_passes(self):
        verdict, reasons = self.verdict_for(plan_to_row(self.plan))
        self.assertEqual(verdict, "PASS", reasons)

    def test_broken_budget_fails(self):
        row = plan_to_row(self.plan)
        row["unallocated_budget_usd"] = str(
            float(row["unallocated_budget_usd"]) + 25)
        verdict, reasons = self.verdict_for(row)
        self.assertEqual(verdict, "FAIL")
        self.assertTrue(any("budget" in r for r in reasons), reasons)

    def test_future_evidence_fails(self):
        row = plan_to_row(self.plan)
        refs = json.loads(row["evidence_refs_json"])
        report_dates = self.evaluator._report_dates(self.ds)
        future = [sid for sid, date in report_dates.items()
                  if date > self.req["as_of"]]
        self.assertTrue(future, "need a future report to cite")
        refs.append({"source_id": future[0], "detail": "mutated"})
        row["evidence_refs_json"] = json.dumps(refs)
        verdict, reasons = self.verdict_for(row)
        self.assertEqual(verdict, "FAIL")
        self.assertTrue(any("after cutoff" in r for r in reasons), reasons)

    def test_ineligible_scope_allocation_fails(self):
        # Find a funded case that also has an ineligible scope to mutate.
        req = plan = ineligible = None
        for candidate_req in self.requests:
            scopes = self.ds.scopes_for(candidate_req["case_id"])
            bad = [s for s in scopes if not s["eligible"]]
            if not bad:
                continue
            candidate_plan = plan_case(self.ds, candidate_req)
            if candidate_plan["allocations"]:
                req, plan, ineligible = candidate_req, candidate_plan, bad
                break
        self.assertIsNotNone(req, "no funded case with an ineligible scope")
        row = plan_to_row(plan)
        allocs = json.loads(row["allocations_json"])
        allocs[0]["scope"]["scope_id"] = ineligible[0]["scope_id"]
        row["allocations_json"] = json.dumps(allocs)
        _, verdict, reasons = self.evaluator.evaluate(
            self.ds, [req], [row])[0]
        self.assertEqual(verdict, "FAIL")
        self.assertTrue(any("ineligible" in r for r in reasons), reasons)

    def test_cap_breach_fails(self):
        row = plan_to_row(self.plan)
        allocs = json.loads(row["allocations_json"])
        allocs[0]["allocation_usd"] = float(allocs[0]["allocation_usd"]) + 10000
        row["allocations_json"] = json.dumps(allocs)
        row["unallocated_budget_usd"] = str(
            float(self.req["budget_usd"])
            - sum(float(a["allocation_usd"]) for a in allocs))
        verdict, reasons = self.verdict_for(row)
        self.assertEqual(verdict, "FAIL")
        self.assertTrue(
            any("cap" in r or "budget" in r for r in reasons), reasons)

    def test_split_allocation_pair_cap_fails(self):
        # Two entries for one pair, each under the cap, total over it.
        for req in self.requests:
            candidates, _scopes = build_candidates(self.ds, req)
            by_pair = {(c["ad_id"], c["scope"]["scope_id"]): c
                       for c in candidates}
            plan = plan_case(self.ds, req)
            for alloc in plan["allocations"]:
                pair = (alloc["ad_variant_id"], alloc["scope"]["scope_id"])
                cand = by_pair[pair]
                if cand["cap"] is not None and \
                        float(plan["unallocated_budget_usd"]) >= 5 and \
                        float(alloc["allocation_usd"]) + 5 > cand["cap"]:
                    row = plan_to_row(plan)
                    allocs = json.loads(row["allocations_json"])
                    allocs.append({
                        "ad_variant_id": pair[0],
                        "scope": {"scope_id": pair[1]},
                        "allocation_usd": 5})
                    row["allocations_json"] = json.dumps(allocs)
                    row["unallocated_budget_usd"] = str(
                        float(row["unallocated_budget_usd"]) - 5)
                    _case, verdict, reasons = self.evaluator.evaluate(
                        self.ds, [req], [row])[0]
                    self.assertEqual(verdict, "FAIL", reasons)
                    self.assertTrue(
                        any("exceeds its cap" in r for r in reasons), reasons)
                    return
        self.fail("no split-cap mutation fixture found")

    def test_empty_metrics_and_malformed_rows_fail(self):
        row = plan_to_row(self.plan)
        row["decision_metrics_json"] = "[]"
        verdict, reasons = self.verdict_for(row)
        self.assertEqual(verdict, "FAIL")
        self.assertTrue(any("metric" in r for r in reasons), reasons)
        row = plan_to_row(self.plan)
        row["allocations_json"] = json.dumps([{"ad_variant_id": "ad_01"}])
        verdict, reasons = self.verdict_for(row)
        self.assertEqual(verdict, "FAIL")
        self.assertTrue(any("malformed" in r for r in reasons), reasons)
        row = plan_to_row(self.plan)
        row["rationale"] = "  "
        verdict, reasons = self.verdict_for(row)
        self.assertEqual(verdict, "FAIL")

    def test_duplicate_evidence_fails(self):
        row = plan_to_row(self.plan)
        refs = json.loads(row["evidence_refs_json"])
        refs.append(dict(refs[0]))
        row["evidence_refs_json"] = json.dumps(refs)
        verdict, reasons = self.verdict_for(row)
        self.assertEqual(verdict, "FAIL")
        self.assertTrue(any("duplicate" in r for r in reasons), reasons)

    def test_wrong_metric_value_fails(self):
        row = plan_to_row(self.plan)
        metrics = json.loads(row["decision_metrics_json"])
        metrics[0]["secondary"]["value"] = 99.99
        row["decision_metrics_json"] = json.dumps(metrics)
        verdict, reasons = self.verdict_for(row)
        self.assertEqual(verdict, "FAIL")
        self.assertTrue(any("secondary" in r for r in reasons), reasons)


if __name__ == "__main__":
    unittest.main()
