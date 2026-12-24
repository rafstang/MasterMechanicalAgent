# Synthetic HVAC fixtures

These files are a **deterministic, fully synthetic** stand-in for
`mastermechanical.dev_Master_Mechanical`. They exist so analytics code and CI
can run with **zero GCP credentials** and **zero real customer data**.

- Generator: [`generate.py`](generate.py) (seed `42`)
- Schema notes: [`schema.json`](schema.json)
- Dataset metadata: [`metadata.json`](metadata.json)

Names, emails (`@example.invalid`), phones (`48055501xx`), streets, and IDs
(`SYN-…`) are invented. Amounts are stored in **cents**, matching production.
Timestamps on `customers`, `jobs`, `job_invoices`, `employees`, and `tags` are
**STRING** ISO-8601 values.

## Regenerating

From the repository root:

```bash
uv run python tests/fixtures/synthetic_hvac/generate.py
```

## Signals baked in for later phases

- **2+ years** of weekly history (`2024-01-01` through `2026-12-20`)
- **Phoenix cooling seasonality** with summer peaks (June–August)
- Invoice aging and `jobs.outstanding_balance` in cents
- Technician turnaround from `work_timestamps.started_at` → `completed_at`
- Promo intervention: tag `spring-ac-tuneup-2025` on cooling-maintenance jobs
  from `2025-03-03` through `2025-05-25`, with a volume lift on the treated
  series and no lift on cooling-repair (control) jobs
