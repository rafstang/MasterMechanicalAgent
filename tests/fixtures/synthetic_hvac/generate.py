#!/usr/bin/env python3
"""Generate deterministic synthetic HVAC fixtures matching dev_Master_Mechanical.

All names, emails, phones, addresses, and IDs are invented. Amounts are cents.
"""

from __future__ import annotations

import json
import math
import random
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

SEED = 42
START_DATE = date(2024, 1, 1)
END_DATE = date(2026, 12, 20)
PROMO_START = date(2025, 3, 3)
PROMO_END = date(2025, 5, 25)
PROMO_TAG = "spring-ac-tuneup-2025"
PROMO_LIFT = 0.22
COMPANY_NAME = "Master Mechanical"
COMPANY_ID = "SYN-CO-001"
OUT_DIR = Path(__file__).resolve().parent

FIRST_NAMES = [
    "Avery",
    "Blake",
    "Casey",
    "Drew",
    "Eden",
    "Finley",
    "Gray",
    "Harper",
    "Indigo",
    "Jules",
    "Kai",
    "Logan",
    "Marley",
    "Noel",
    "Oakley",
    "Parker",
    "Quinn",
    "Reese",
    "Sage",
    "Tatum",
    "Umber",
    "Vesper",
    "Winter",
    "Yael",
]
LAST_NAMES = [
    "Sample",
    "Fixture",
    "Placeholder",
    "Synthetic",
    "Example",
    "Demo",
    "Mock",
    "Standin",
    "Prototype",
    "Dummy",
    "Invented",
    "Fabricated",
]
CITIES = [
    ("Phoenix", "85001"),
    ("Phoenix", "85016"),
    ("Scottsdale", "85251"),
    ("Tempe", "85281"),
    ("Mesa", "85201"),
    ("Chandler", "85224"),
    ("Glendale", "85301"),
    ("Gilbert", "85233"),
]
STREETS = [
    "100 Example Ave",
    "200 Fixture Rd",
    "300 Sample St",
    "400 Placeholder Blvd",
    "500 Synthetic Way",
    "600 Demo Ln",
]
LEAD_SOURCES = ["web", "referral", "repeat", "google", "membership"]
TECH_FIRST = ["Riley", "Morgan", "Shawn", "Pat", "Alex", "Jordan", "Cameron", "Taylor"]
TECH_LAST = ["Techson", "Wrench", "Gauge", "Coil", "Duct", "Volt", "Filter", "Fan"]

JOB_CATALOG = {
    "cooling_repair": {
        "name": "AC Repair",
        "business_unit": "service",
        "tags": ["ac-repair"],
        "amount_cents": (18000, 92000),
        "duration_min": (70, 210),
    },
    "cooling_maintenance": {
        "name": "AC Maintenance",
        "business_unit": "maintenance",
        "tags": ["ac-maintenance"],
        "amount_cents": (8900, 18900),
        "duration_min": (45, 110),
    },
    "heating": {
        "name": "Heating Service",
        "business_unit": "service",
        "tags": ["heating"],
        "amount_cents": (14000, 64000),
        "duration_min": (60, 180),
    },
    "install": {
        "name": "System Install",
        "business_unit": "install",
        "tags": ["install"],
        "amount_cents": (280000, 860000),
        "duration_min": (240, 480),
    },
}


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _seasonal_cooling_factor(d: date) -> float:
    """Phoenix cooling demand: winter trough, summer peak."""
    day = d.timetuple().tm_yday
    # Peak near day 200 (mid-July); trough near January.
    return 0.55 + 0.70 * (0.5 + 0.5 * math.sin(2 * math.pi * (day - 110) / 365.25))


def _heating_factor(d: date) -> float:
    day = d.timetuple().tm_yday
    return 0.35 + 0.55 * (0.5 + 0.5 * math.cos(2 * math.pi * (day - 15) / 365.25))


def _in_promo(d: date) -> bool:
    return PROMO_START <= d <= PROMO_END


def _dump(name: str, rows: list[dict[str, Any]]) -> None:
    """Write synthetic fixture rows. Contact fields are invented, not real PII."""
    path = OUT_DIR / name
    path.write_text(json.dumps(rows, separators=(",", ":"), ensure_ascii=True) + "\n")


def _build_customers(rng: random.Random) -> list[dict[str, Any]]:
    customers: list[dict[str, Any]] = []
    created = datetime(2023, 6, 1, 16, 0, tzinfo=UTC)
    for i in range(48):
        first = FIRST_NAMES[i % len(FIRST_NAMES)]
        last = LAST_NAMES[i % len(LAST_NAMES)]
        if i >= 40:
            # Commercial-style accounts with only first_name, matching live data notes.
            first = f"Site{i - 39:02d} Holdings"
            last = ""
        city, zip_code = CITIES[i % len(CITIES)]
        cust_id = f"SYN-CUST-{i + 1:03d}"
        addr_id = f"SYN-ADDR-{i + 1:03d}"
        ts = _iso(created + timedelta(days=i * 3))
        customers.append(
            {
                "id": cust_id,
                "first_name": first,
                "last_name": last,
                "email": f"customer{i + 1:03d}@example.invalid",
                "company_name": COMPANY_NAME,
                "company_id": COMPANY_ID,
                "company": COMPANY_NAME,
                "notifications_enabled": True,
                "phones": {
                    "mobile_number": f"480555{1000 + i:04d}",
                    "home_number": None,
                    "work_number": f"480555{2000 + i:04d}" if i >= 40 else None,
                },
                "lead_source": LEAD_SOURCES[i % len(LEAD_SOURCES)],
                "notes": "Synthetic fixture customer. Not a real person.",
                "created_at": ts,
                "updated_at": ts,
                "addresses": [
                    {
                        "id": addr_id,
                        "type": "service",
                        "street": STREETS[i % len(STREETS)],
                        "street_line_2": f"Unit {i + 1}",
                        "city": city,
                        "state": "AZ",
                        "zip": zip_code,
                        "country": "US",
                    }
                ],
            }
        )
        _ = rng.random()  # keep stream aligned if catalog sizes change later
    return customers


def _build_employees() -> list[dict[str, Any]]:
    employees: list[dict[str, Any]] = []
    created = "2023-01-15T17:00:00Z"
    for i, (first, last) in enumerate(zip(TECH_FIRST, TECH_LAST, strict=True)):
        emp_id = f"SYN-EMP-{i + 1:03d}"
        employees.append(
            {
                "id": emp_id,
                "first_name": first,
                "last_name": last,
                "name": f"{first} {last}",
                "email": f"tech{i + 1:03d}@example.invalid",
                "mobile_number": f"480555{3000 + i:04d}",
                "home_number": None,
                "office_number": None,
                "role": "technician",
                "active": True,
                "created_at": created,
                "updated_at": created,
            }
        )
    employees.append(
        {
            "id": "SYN-EMP-OFFICE",
            "first_name": "Office",
            "last_name": "Desk",
            "name": "Office Desk",
            "email": "office@example.invalid",
            "mobile_number": None,
            "home_number": None,
            "office_number": "4805553999",
            "role": "office",
            "active": True,
            "created_at": created,
            "updated_at": created,
        }
    )
    return employees


def _build_tags() -> list[dict[str, Any]]:
    names = [
        "ac-repair",
        "ac-maintenance",
        "heating",
        "install",
        "warranty",
        "membership",
        PROMO_TAG,
    ]
    created = "2023-01-15T17:00:00Z"
    return [
        {
            "id": f"SYN-TAG-{i + 1:03d}",
            "name": name,
            "created_at": created,
            "updated_at": created,
        }
        for i, name in enumerate(names)
    ]


def _job_mix(d: date, rng: random.Random) -> str:
    cooling = _seasonal_cooling_factor(d)
    heating = _heating_factor(d)
    weights = {
        "cooling_repair": 0.34 * cooling,
        "cooling_maintenance": 0.30 * cooling,
        "heating": 0.22 * heating,
        "install": 0.14,
    }
    labels = list(weights)
    total = sum(weights.values())
    pick = rng.random() * total
    acc = 0.0
    for label in labels:
        acc += weights[label]
        if pick <= acc:
            return label
    return labels[-1]


def _weekly_target(week: date, rng: random.Random) -> int:
    cooling = _seasonal_cooling_factor(week)
    years = (week - START_DATE).days / 365.25
    trend = 1.0 + 0.08 * years
    noise = rng.uniform(0.90, 1.10)
    base = 11.0 + 26.0 * cooling
    return max(6, int(round(base * trend * noise)))


def _invoice_status(
    rng: random.Random, job_day: date, as_of: date
) -> tuple[str, float, int]:
    """Return status, outstanding fraction, and days until paid (or age)."""
    age = (as_of - job_day).days
    roll = rng.random()
    if age < 7:
        if roll < 0.35:
            return "paid", 0.0, rng.randint(0, max(age, 0))
        return "open", 1.0, age
    if roll < 0.78:
        return "paid", 0.0, rng.randint(3, 21)
    if roll < 0.90:
        return "open" if age < 30 else "past_due", 1.0, age
    if roll < 0.96:
        return "past_due", 1.0, age
    # Partial payment still outstanding.
    return "open", rng.choice([0.25, 0.5, 0.75]), age


def generate() -> dict[str, Any]:
    rng = random.Random(SEED)  # noqa: S311  # deterministic fixtures, not crypto
    customers = _build_customers(rng)
    employees = _build_employees()
    tags = _build_tags()
    techs = [e for e in employees if e["role"] == "technician"]

    jobs: list[dict[str, Any]] = []
    invoices: list[dict[str, Any]] = []
    appointments: list[dict[str, Any]] = []
    checklists: list[dict[str, Any]] = []

    job_seq = 0
    week = _week_start(START_DATE)
    last_week = _week_start(END_DATE)
    as_of = END_DATE

    while week <= last_week:
        target = _weekly_target(week, rng)
        promo_extra = 0
        if _in_promo(week):
            promo_extra = max(1, int(round(target * PROMO_LIFT * 0.45)))
        for n in range(target + promo_extra):
            day_offset = rng.randint(0, 6)
            job_day = week + timedelta(days=day_offset)
            if job_day < START_DATE or job_day > END_DATE:
                continue
            job_type = _job_mix(job_day, rng)
            if n >= target:
                job_type = "cooling_maintenance"
            catalog = JOB_CATALOG[job_type]
            customer = customers[rng.randrange(len(customers))]
            tech = techs[rng.randrange(len(techs))]
            # Slight technician-specific turnaround bias.
            tech_index = techs.index(tech)
            duration = rng.randint(*catalog["duration_min"]) + tech_index * 4
            start_hour = rng.randint(7, 15)
            start_minute = rng.choice([0, 15, 30, 45])
            started = datetime(
                job_day.year,
                job_day.month,
                job_day.day,
                start_hour,
                start_minute,
                tzinfo=UTC,
            ) + timedelta(hours=7)  # Phoenix is UTC-7 year-round (no DST)
            on_my_way = started - timedelta(minutes=rng.randint(15, 40))
            completed = started + timedelta(minutes=duration)
            amount = float(rng.randint(*catalog["amount_cents"]))
            status, outstanding_frac, pay_days = _invoice_status(rng, job_day, as_of)
            outstanding = round(amount * outstanding_frac, 1)
            work_status = "complete" if completed.date() <= as_of else "in_progress"
            if work_status != "complete":
                outstanding = amount
                status = "open"

            job_seq += 1
            job_id = f"SYN-JOB-{job_seq:05d}"
            invoice_number = f"SYN-INV-{job_seq:05d}"
            appt_id = f"SYN-APPT-{job_seq:05d}"
            job_tags = list(catalog["tags"])
            if rng.random() < 0.18:
                job_tags.append("membership")
            if (
                job_type == "cooling_maintenance"
                and _in_promo(job_day)
            ):
                job_tags.append(PROMO_TAG)

            created_dt = on_my_way - timedelta(days=rng.randint(0, 4), hours=2)
            start_floor = datetime(
                START_DATE.year, START_DATE.month, START_DATE.day, tzinfo=UTC
            )
            if created_dt < start_floor:
                created_dt = start_floor
            created_ts = _iso(created_dt)
            updated_ts = _iso(completed + timedelta(hours=1))
            jobs.append(
                {
                    "id": job_id,
                    "invoice_number": invoice_number,
                    "name": catalog["name"],
                    "description": f"Synthetic {catalog['name'].lower()} visit",
                    "company_name": COMPANY_NAME,
                    "company_id": COMPANY_ID,
                    "work_status": work_status,
                    "total_amount": amount,
                    "outstanding_balance": outstanding,
                    "lead_source": customer["lead_source"],
                    "created_at": created_ts,
                    "updated_at": updated_ts,
                    "original_estimate_id": (
                        f"SYN-EST-{job_seq:05d}" if job_type == "install" else None
                    ),
                    "job_fields": {
                        "job_type": job_type,
                        "business_unit": catalog["business_unit"],
                    },
                    "customer": {"id": customer["id"]},
                    "address": {"id": customer["addresses"][0]["id"]},
                    "notes": [
                        {
                            "id": f"SYN-NOTE-{job_seq:05d}",
                            "content": "Synthetic job note. No customer PII.",
                        }
                    ],
                    "work_timestamps": {
                        "started_at": _iso(started),
                        "completed_at": _iso(completed)
                        if work_status == "complete"
                        else None,
                        "on_my_way_at": _iso(on_my_way),
                    },
                    "schedule": {
                        "scheduled_start": _iso(started),
                        "scheduled_end": _iso(completed),
                        "arrival_window": "2h",
                        "appointments": [appt_id],
                    },
                    "assigned_employees": [{"id": tech["id"]}],
                    "tags": job_tags,
                }
            )

            invoice_created = completed + timedelta(hours=2)
            paid_at = invoice_created + timedelta(days=pay_days)
            invoices.append(
                {
                    "id": f"SYN-JINV-{job_seq:05d}",
                    "job_id": job_id,
                    "invoice_number": invoice_number,
                    "status": status,
                    "total": amount,
                    "created_at": _iso(invoice_created),
                    "updated_at": _iso(paid_at if status == "paid" else invoice_created),
                }
            )

            # Match live quirk: start_date is sometimes NULL even when start_time exists.
            start_date_value = None if job_seq % 11 == 0 else job_day.isoformat()
            appointments.append(
                {
                    "id": appt_id,
                    "job_id": job_id,
                    "start_date": start_date_value,
                    "start_time": _iso(started),
                    "end_time": _iso(completed),
                    "anytime": False,
                    "arrival_window_minutes": 120,
                    "dispatched_employees_ids": [tech["id"]],
                }
            )

            if job_seq % 7 == 0:
                checklists.append(
                    {
                        "id": f"SYN-CHK-{job_seq:05d}",
                        "title": "Synthetic HVAC checklist",
                        "job_uuid": job_id,
                        "estimate_uuid": None,
                        "sections": [
                            {
                                "title": "Arrival",
                                "items": [
                                    {
                                        "type": "boolean",
                                        "title": "Confirm equipment accessible",
                                        "required": True,
                                        "comment": "",
                                        "value": "true",
                                        "order_index": 0,
                                    },
                                    {
                                        "type": "text",
                                        "title": "Filter size",
                                        "required": False,
                                        "comment": "synthetic",
                                        "value": "16x25x1",
                                        "order_index": 1,
                                    },
                                ],
                            }
                        ],
                    }
                )
        week += timedelta(days=7)

    table_counts = {
        "customers": len(customers),
        "jobs": len(jobs),
        "job_invoices": len(invoices),
        "job_appointments": len(appointments),
        "employees": len(employees),
        "tags": len(tags),
        "checklists": len(checklists),
    }
    sync_metadata = [
        {
            "table_name": table,
            "last_sync_timestamp": "2026-12-21T08:00:00Z",
            "last_sync_status": "success",
            "records_synced": count,
            "records_skipped": 0,
            "sync_duration_seconds": 1.5 + i * 0.2,
            "error_message": None,
        }
        for i, (table, count) in enumerate(table_counts.items())
    ]

    _dump("customers.json", customers)
    _dump("employees.json", employees)
    _dump("tags.json", tags)
    _dump("jobs.json", jobs)
    _dump("job_invoices.json", invoices)
    _dump("job_appointments.json", appointments)
    _dump("checklists.json", checklists)
    _dump("sync_metadata.json", sync_metadata)

    metadata = {
        "synthetic": True,
        "pii": False,
        "seed": SEED,
        "generator": "tests/fixtures/synthetic_hvac/generate.py",
        "dataset": "dev_Master_Mechanical",
        "amounts_unit": "cents",
        "timezone": "America/Phoenix",
        "date_range": {
            "start": START_DATE.isoformat(),
            "end": END_DATE.isoformat(),
        },
        "promo": {
            "tag": PROMO_TAG,
            "start": PROMO_START.isoformat(),
            "end": PROMO_END.isoformat(),
            "treated_job_type": "cooling_maintenance",
            "control_job_type": "cooling_repair",
            "volume_lift": PROMO_LIFT,
        },
        "row_counts": {**table_counts, "sync_metadata": len(sync_metadata)},
        "notes": (
            "Synthetic HVAC fixtures for offline analytics. "
            "No real Master Mechanical customer or employee records."
        ),
    }
    (OUT_DIR / "metadata.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=True) + "\n"
    )
    return metadata


def main() -> None:
    metadata = generate()
    print(json.dumps(metadata["row_counts"], indent=2))


if __name__ == "__main__":
    main()
