#!/usr/bin/env python3
"""Generate output.csv for the Orchestrate December-26 challenge.

From the repository root:

    python3 main.py --dataset-dir ../dataset --output ../output.csv

Optional arguments support the sample set and a clean code.zip extract:

    python3 main.py --dataset-dir ../dataset \
        --input ../dataset/sample_marketing_requests.csv \
        --output /tmp/sample_output_generated.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from nextdollar import OUTPUT_COLUMNS, Dataset, plan_case, read_requests


def _compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-dir", default="dataset",
                        help="directory containing the supplied dataset")
    parser.add_argument("--input", default=None,
                        help="requests CSV (default: <dataset-dir>/marketing_requests.csv)")
    parser.add_argument("--output", default="output.csv",
                        help="output CSV path (default: output.csv)")
    parser.add_argument("--trace-dir", default=None,
                        help="optional directory for per-case agent traces")
    args = parser.parse_args(argv)

    input_path = args.input or os.path.join(
        args.dataset_dir, "marketing_requests.csv")
    started = time.time()
    ds = Dataset(args.dataset_dir)
    requests = read_requests(input_path)
    plans = [plan_case(ds, req) for req in requests]

    with open(args.output, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(OUTPUT_COLUMNS)
        for plan in plans:
            writer.writerow([
                plan["case_id"],
                _compact(plan["allocations"]),
                plan["unallocated_budget_usd"],
                _compact(plan["decision_metrics"]),
                _compact(plan["creative_recommendations"]),
                _compact(plan["comparisons"]),
                _compact(plan["evidence_refs"]),
                plan["rationale"],
            ])

    if args.trace_dir:
        os.makedirs(args.trace_dir, exist_ok=True)
        trace_path = os.path.join(args.trace_dir, "agent_traces.jsonl")
        with open(trace_path, "w", encoding="utf-8") as fh:
            for req, plan in zip(requests, plans):
                fh.write(json.dumps({
                    "case_id": req["case_id"],
                    "campaign_id": req["campaign_id"],
                    "as_of": req["as_of"],
                    "objective": req["objective"],
                    "allocations": plan["allocations"],
                    "unallocated_budget_usd": plan["unallocated_budget_usd"],
                    "trace": plan["_trace"],
                    "evidence_source_ids": [
                        e["source_id"] for e in plan["evidence_refs"]],
                }, ensure_ascii=False) + "\n")

    elapsed = time.time() - started
    print(f"Wrote {len(plans)} plans to {args.output} "
          f"in {elapsed:.2f}s (deterministic, 0 model calls).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
