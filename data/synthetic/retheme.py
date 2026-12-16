"""Generate the values the sources do not have, into a `gen` staging schema.

Reads ext_northwind and mapping.yaml; transform.sql then joins gen.* with ext_*.
Personnel, leave and disciplinary records have no source: they are generated here. Everything comes from one fixed seed, so output is reproducible.
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import yaml
from faker import Faker

MAPPING = Path(__file__).with_name("mapping.yaml")
CENT = Decimal("0.01")


def load_mapping() -> dict:
    return yaml.safe_load(MAPPING.read_text(encoding="utf-8"))


def _table(conn, name: str, columns: str, rows: list[tuple]) -> None:
    conn.execute(f"create table gen.{name} ({columns})")
    slots = ", ".join(["%s"] * len(rows[0]))
    with conn.cursor() as cur:
        cur.executemany(f"insert into gen.{name} values ({slots})", rows)


def _shift(d: date | None, years: int) -> date | None:
    return d and d.replace(year=d.year + years)


def generate(conn) -> None:
    m = load_mapping()
    rng = random.Random(m["seed"])
    fake = Faker("tr_TR")
    fake.seed_instance(m["seed"])
    query = lambda sql: conn.execute(sql).fetchall()

    def phone() -> str:  # the 000 block is not assigned to subscribers
        return f"+90 555 000 {rng.randint(0, 99):02d} {rng.randint(0, 99):02d}"

    conn.execute("create schema gen")
    _table(conn, "params", "date_shift interval", [(f"{m['date_shift_years']} years",)])
    _table(conn, "categories", "id int, name text, description text",
           [(i, c["name"], c["description"]) for i, c in m["categories"].items()])
    _table(conn, "channels", "id int, name text", list(m["fitting_channels"].items()))
    _table(conn, "regions", "code int, name text", list(m["regions"].items()))
    _table(conn, "province_regions", "province int, region int",
           [(p, r) for r, ps in m["region_provinces"].items() for p in ps])
    _table(conn, "province_names", "code int, name text", list(m["provinces"].items()))

    # -- products
    vehicles, pinned = m["vehicles"], m["pinned_products"]
    used_codes = {p["part_code"] for p in pinned.values()}
    free_vehicles = {c: [i for i in range(len(vehicles))] for c in m["categories"]}
    universal = {c: list(names) for c, names in m["universal_parts"].items()}
    products = query("select product_id, category_id, unit_price from ext_northwind.products order by 1")
    for pid, cat, _ in products:
        if pid in pinned:
            free_vehicles[cat].remove(pinned[pid]["vehicle"])
    rows = []
    for pid, cat, price in products:
        c = m["categories"][cat]
        if pid in pinned:
            code, vehicle = pinned[pid]["part_code"], pinned[pid]["vehicle"]
        else:
            while (code := f"{c['prefix']}-{rng.randint(1000, 9999)}") in used_codes:
                pass
            used_codes.add(code)
            vehicle = None if cat in universal else free_vehicles[cat].pop(rng.randrange(len(free_vehicles[cat])))
        if vehicle is None:
            name, car = universal[cat].pop(0), (None,) * 4
        else:
            car = tuple(vehicles[vehicle])
            name = f"{c['name']} – {car[0]} {car[1]} {car[2]}–{car[3]}"
        cost = (Decimal(str(price)) * Decimal(str(rng.uniform(*m["cost_factor"])))).quantize(CENT)
        rows.append((pid, code, name, *car, cost))
    _table(conn, "products", "id int, part_code text, name text, vehicle_make text, vehicle_model text, "
                             "year_from int, year_to int, cost numeric", rows)

    # -- suppliers
    s = m["suppliers"]
    names = [f"{a} {b}" for a in s["name_parts"][0] for b in s["name_parts"][1]]
    rng.shuffle(names)
    rows = []
    for (sid,), name in zip(query("select supplier_id from ext_northwind.suppliers order by 1"), names):
        country = rng.choice(s["countries"])
        city = s["foreign_cities"].get(country) or rng.choice(["BURSA", "KOCAELİ", "İZMİR", "MERSİN", "ESKİŞEHİR"])
        rows.append((sid, name, city, country, rng.randint(*s["lead_time_days"]), rng.choice(s["payment_terms"])))
    _table(conn, "suppliers", "id int, name text, city text, country text, lead_time_days int, payment_terms text", rows)

    # -- customers, staff, names of the personnel
    cities, weights = zip(*m["customer_city_weights"].items())
    rows, customer_city, seen = [], {}, set()
    for (cid,) in query("select rtrim(customer_id) from ext_northwind.customers order by 1"):
        while (name := f"{fake.last_name()} {rng.choice(m['customer_suffixes'])}") in seen:
            pass
        seen.add(name)
        customer_city[cid] = rng.choices(cities, weights)[0]
        rows.append((cid, name, f"{fake.first_name()} {fake.last_name()}", customer_city[cid], phone()))
    _table(conn, "customers", "id text, name text, contact_name text, province int, phone text", rows)
    _table(conn, "staff", "id int, name text",
           [(i, f"{fake.first_name()} {fake.last_name()}")
            for (i,) in query("select employee_id from ext_northwind.employees order by 1")])
    # Drawn here, in this order, so that the names of customers and staff stay as they were.
    people = [(fake.first_name(), fake.last_name()) for _ in range(sum(lv["count"] for lv in m["personnel"]["levels"]))]

    # -- orders: plates use Q / W / X, letters that Turkish plates never have
    orders = query("select order_id, rtrim(customer_id), order_date, shipped_date from ext_northwind.orders order by 1")
    _table(conn, "orders", "id int, plate text",
           [(oid, f"{customer_city[cid]:02d} {rng.choice('QWX')}{rng.choice('ABCDEFGH')} {rng.randint(100, 9999)}")
            for oid, cid, *_ in orders])

    # -- claims
    c, as_of, years = m["claims"], m["as_of"], m["date_shift_years"]
    totals = dict(query("""select order_id, sum(unit_price::numeric * quantity * (1 - discount::numeric))
                           from ext_northwind.order_details group by 1"""))
    glass = {o for (o,) in query("""select distinct d.order_id from ext_northwind.order_details d
                                    join ext_northwind.products p using (product_id) where p.category_id <= 6""")}
    eligible = [o for o in orders if o[0] in glass]
    chosen = {o[0] for o in rng.sample(eligible, round(len(eligible) * c["share_of_glass_orders"]))}
    rows, counters = [], {}
    for oid, _, ordered, shipped in sorted(eligible, key=lambda o: (o[2], o[0])):
        if oid not in chosen:
            continue
        ordered, fitted = _shift(ordered, years), _shift(shipped, years)
        opened = min(ordered + timedelta(days=rng.randint(0, 3)), as_of)
        counters[opened.year] = counters.get(opened.year, 0) + 1
        if fitted and fitted < as_of - timedelta(days=c["closed_after_days"]):
            status = "closed"
            closed = max(opened, fitted + timedelta(days=rng.randint(10, c["closed_after_days"])))
        else:
            status = rng.choices(*zip(*c["open_status_weights"].items()))[0] if fitted else "pending"
            closed = min(opened + timedelta(days=rng.randint(5, 20)), as_of) if status == "rejected" else None
        assessed = (totals[oid] * Decimal(str(rng.uniform(*c["assessed_factor"])))).quantize(CENT)
        rows.append((f"CLM-{opened.year}-{counters[opened.year]:05d}", oid, rng.choice(c["insurers"]),
                     assessed, status, opened, closed))
    _table(conn, "claims", "claim_no text, order_id int, insurer text, assessed_amount numeric, "
                           "status text, opened_at date, closed_at date", rows)

    # -- personnel, leave, disciplinary records (last, and from their own generator)
    staff, leave, discipline = _personnel(m, people)
    _table(conn, "personnel", "id int, first_name text, last_name text, title text, department text, salary numeric, "
                              "bonus numeric, hired_at date, left_at date, manager_id int", staff)
    _table(conn, "personnel_leave", "personnel_id int, leave_type text, starts_at date, ends_at date", leave)
    _table(conn, "disciplinary_records", "personnel_id int, description text, starts_at date, ends_at date", discipline)


def _personnel(m: dict, people: list[tuple[str, str]]) -> tuple[list[tuple], list[tuple], list[tuple]]:
    """Personnel, their leave and their disciplinary records.

    It has its own random generator, so adding or changing it never moves the rest of the data set.
    """
    cfg, as_of = m["personnel"], m["as_of"]
    rng = random.Random(m["seed"] + 1)
    departments = list(m["departments"].values())
    top = len(cfg["levels"]) - 1

    def day(lo: date, hi: date) -> date:
        return lo + timedelta(days=rng.randint(0, (hi - lo).days))

    def rounded(x: float) -> Decimal:
        return (Decimal(round(x / 100)) * 100).quantize(CENT)

    levels = [i for i, lv in enumerate(cfg["levels"]) for _ in range(lv["count"])]
    rng.shuffle(levels)  # ids must not run in order of seniority
    lo, hi = cfg["hired_between"]
    people_rows = []
    for pid, ((first, last), level) in enumerate(zip(people, levels), start=1):
        lv = cfg["levels"][level]
        hired = day(lo, cfg["director_hired_before"] if level == top else min(hi, as_of - timedelta(days=90)))
        left = None
        if level != top and rng.random() < cfg["share_who_left"]:
            earliest, latest = hired + timedelta(days=180), as_of - timedelta(days=30)
            left = day(earliest, latest) if earliest < latest else None
        salary = rounded(rng.uniform(*lv["salary"]))
        bonus = rounded(float(salary) * rng.uniform(*lv["bonus"]))
        people_rows.append([pid, first, last, lv["title"], rng.choice(departments), salary, bonus, hired, left, None, level])

    by_level: dict[int, list] = {}
    for r in people_rows:
        by_level.setdefault(r[10], []).append(r)
    for r in people_rows:  # everyone but the directors reports to someone one level up who still works here
        if r[10] < top:
            above = [b for b in by_level[r[10] + 1] if b[8] is None]
            r[9] = rng.choice([b for b in above if b[4] == r[4]] or above)[0]

    kinds = cfg["leave"]["types"]
    names, weights = list(kinds), [k[0] for k in kinds.values()]
    leave: list[tuple] = []
    while len(leave) < cfg["leave"]["rows"]:
        p = rng.choice(people_rows)
        kind = rng.choices(names, weights)[0]
        days = rng.randint(kinds[kind][1], kinds[kind][2])
        earliest = max(p[7], date(as_of.year - 2, 1, 1))
        latest = min(as_of, p[8] or as_of) - timedelta(days=days)  # the leave is over before the person left
        if earliest < latest:
            start = day(earliest, latest)
            leave.append((p[0], kind, start, start + timedelta(days=days - 1)))
    leave.sort(key=lambda r: (r[2], r[0], r[3]))

    discipline = []
    for d in cfg["discipline"]:
        p = rng.choice([r for r in people_rows if r[8] is None and r[10] < top])
        start = day(max(p[7], date(as_of.year - 1, 1, 1)), as_of - timedelta(days=14))
        discipline.append((p[0], d["description"], start, start + timedelta(days=d["retention_days"])))
    discipline.sort(key=lambda r: (r[2], r[0]))
    return [tuple(r[:10]) for r in people_rows], leave, discipline
