#!/usr/bin/env python3
"""Phase 0a: show upcoming renewals, monthly spend and missing data from fleet/fleet.yaml.

    python3 tools/fleet_due.py [fleet/fleet.yaml] [--days 45]

Needs PyYAML (python3-yaml). Reads only; prints no secrets (secret_ref values are never shown).
"""
import argparse, datetime as dt, sys
from decimal import Decimal
try:
    import yaml
except ImportError:
    sys.exit("install PyYAML: apt install python3-yaml  (or pip install pyyaml)")

MONTHS = {"monthly": 1, "quarterly": 3, "semiannual": 6, "annual": 12, "biennial": 24, "triennial": 36}


def as_date(v):
    if isinstance(v, dt.datetime):
        return v.date()
    if v is None or isinstance(v, dt.date):
        return v
    return dt.datetime.fromisoformat(str(v)).date()


def monthly_cost(c, fx):
    cyc = c.get("cycle")
    if cyc in (None, "free", "one_time"):
        return Decimal(0)
    price = Decimal(str(c.get("renewal_price", c.get("price", 0)) or 0))
    rate = Decimal(str(fx.get(c.get("currency", "USD"), 0)))
    return price * rate / MONTHS[cyc] if cyc in MONTHS else Decimal(0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?", default="fleet/fleet.yaml")
    ap.add_argument("--days", type=int, default=45)
    a = ap.parse_args()
    d = yaml.safe_load(open(a.file, encoding="utf-8")) or {}
    fx, today = d.get("fx", {"USD": 1}), dt.date.today()
    rep = d.get("currency_report", "USD")
    due, missing, total, by_provider = [], [], Decimal(0), {}
    for s in d.get("servers", []):
        if s.get("status", "active") not in ("active", "cancelling"):
            continue
        c = s.get("contract") or {}
        nd = as_date(c.get("next_due"))
        if not nd:
            missing.append(f"{s['alias']}: no contract.next_due")
        else:
            left = (nd - today).days
            if left <= a.days:
                flag = "OVERDUE" if left < 0 else ("auto-renew" if c.get("auto_renew") else "MANUAL")
                if c.get("cancel_at_period_end"):
                    flag = "cancelling"
                due.append((left, s["alias"], s.get("provider", "?"), nd, c.get("renewal_price", c.get("price")), c.get("currency", ""), flag))
        for k in ("provider", "ips"):
            if not s.get(k):
                missing.append(f"{s['alias']}: no {k}")
        if c and c.get("currency") and c.get("currency") not in fx:
            missing.append(f"{s['alias']}: no fx rate for {c.get('currency')}")
        m = monthly_cost(c, fx)
        total += m
        by_provider[s.get("provider", "?")] = by_provider.get(s.get("provider", "?"), Decimal(0)) + m
        for ct in s.get("containers", []) or []:
            ex = as_date(ct.get("expires_at"))
            if ex and (ex - today).days <= a.days:
                due.append(((ex - today).days, f"{s['alias']}/{ct['name']}", "container", ex, None, "", f"customer: {ct.get('customer', '-')}"))
    print(f"== Due within {a.days} days ({today})")
    for left, alias, prov, nd, price, cur, flag in sorted(due):
        p = f"{price} {cur}" if price is not None else ""
        print(f"  {left:>4} d  {nd}  {alias:<28} {prov:<14} {p:<14} {flag}")
    if not due:
        print("  nothing")
    q = Decimal("0.01")
    print(f"\n== Monthly cost ≈ {total.quantize(q)} {rep}/month (≈ {(total * 12).quantize(q)} {rep}/year)")
    for p, v in sorted(by_provider.items(), key=lambda x: -x[1]):
        print(f"  {p:<16} {v.quantize(q)} {rep}/month")
    if missing:
        print("\n== Missing data")
        for x in missing:
            print("  -", x)


if __name__ == "__main__":
    main()
