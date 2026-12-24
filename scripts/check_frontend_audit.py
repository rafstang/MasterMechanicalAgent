#!/usr/bin/env python3
"""Fail npm audit on high/critical findings, with one documented exception.

CopilotKit 1.x depends on Zod 3. GHSA-mrhx-c7xc-m3w5 is fixed in Zod 4.6.6+,
but forcing Zod 4 breaks the Next.js production build. Revisit when CopilotKit
ships a Zod 4-compatible release.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
ALLOWED_ADVISORIES = {
    "https://github.com/advisories/GHSA-mrhx-c7xc-m3w5",
}


def _advisory_urls(vulnerabilities: dict[str, object]) -> set[str]:
    urls: set[str] = set()
    for info in vulnerabilities.values():
        if not isinstance(info, dict):
            continue
        if info.get("severity") not in {"high", "critical"}:
            continue
        for via in info.get("via") or []:
            if isinstance(via, dict) and via.get("url"):
                urls.add(str(via["url"]))
    return urls


def main() -> int:
    result = subprocess.run(
        ["npm", "audit", "--json"],
        cwd=FRONTEND,
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        sys.stderr.write(result.stdout)
        sys.stderr.write(result.stderr)
        return 1

    vulnerabilities = payload.get("vulnerabilities") or {}
    if not isinstance(vulnerabilities, dict):
        print("Unexpected npm audit JSON shape.", file=sys.stderr)
        return 1

    high_or_critical = {
        name: info
        for name, info in vulnerabilities.items()
        if isinstance(info, dict) and info.get("severity") in {"high", "critical"}
    }
    if not high_or_critical:
        print("npm audit: no high or critical vulnerabilities.")
        return 0

    urls = _advisory_urls(high_or_critical)
    unexpected = urls - ALLOWED_ADVISORIES
    if unexpected or not urls:
        print("npm audit found high/critical vulnerabilities:", file=sys.stderr)
        print(json.dumps(high_or_critical, indent=2), file=sys.stderr)
        return 1

    print(
        "npm audit: remaining high findings are limited to documented "
        "GHSA-mrhx-c7xc-m3w5 (Zod 3 via CopilotKit). See scripts/check_frontend_audit.py."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
