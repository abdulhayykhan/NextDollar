# NextDollar

**Evidence-backed campaign budget decisions — built for HackerRank Orchestrate '26.**

NextDollar is an AI agent built for the HackerRank Orchestrate December '26 challenge, **"Are the Campaigns Working?"** It decides where a marketing agency's next dollar should go across 30 client campaigns and 500 decision cases: which ads to fund, for which audiences and placements, and how to split each case budget.

## How it decides

- Retrieves the campaign brief, case scopes, ad catalog, delivery, outcome, and secondary-metric evidence for each case
- Uses only evidence available at or before each case's `as_of` cutoff
- Funds only in-scope, eligible ad/placement pairs and respects scope and ad spend limits
- Optimizes the client's primary objective while checking the secondary metric limit
- Leaves budget unallocated when no eligible option is supported by the evidence
- Cites the exact records behind every allocation, metric, creative recommendation, and comparison

## Deliverables

- A runnable agent with evidence-retrieval tools
- `output.csv` with one evidence-backed plan for each of the 500 scored cases
- An evaluator that checks evidence retrieval, reasoning, eligibility, budget reconciliation, and secondary limits for every case
- A development transcript and token/cost usage report

## Status

In active development during the Orchestrate '26 hackathon (12–13 December 2026). Code, evaluation results, and reproduction instructions will be added here as the solution is validated.

Built by [Abdul Hayy Khan (ABDI)](https://github.com/abdulhayykhan) for HackerRank Orchestrate '26.
