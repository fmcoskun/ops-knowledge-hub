from data.synthetic.oracle_to_pg import convert_data, convert_ddl


def one(hub, sql):
    return hub.execute(sql).fetchone()[0]


def test_ddl_types():
    out = convert_ddl("A VARCHAR2(50 BYTE), B NUMBER, C NUMBER(5), D NUMBER\n, E varchar2(5) NOT NULL")
    assert out == "A varchar(50), B numeric, C numeric(5), D numeric\n, E varchar(5) NOT NULL"


def test_data_statements():
    out = convert_data("SET DEFINE OFF;\nInsert into X (A) values ('1','2100,45',to_date('01/02/2010','DD/MM/RRRR'));\nCOMMIT;")
    assert "DEFINE" not in out and "COMMIT" not in out
    assert "Insert into X (A) values ('1','2100.45',to_date('01/02/2010','DD/MM/YYYY'));" in out


def test_row_counts_match_readme(hub):
    expected = {"orders": 830, "order_lines": 2155, "products": 77, "categories": 8, "customers": 91, "suppliers": 29,
                "staff": 9, "fitting_channels": 3, "personnel": 88, "provinces": 81, "regions": 7}
    assert {t: one(hub, f"select count(*) from {t}") for t in expected} == expected
    assert 300 <= one(hub, "select count(*) from claims") <= 360


def test_regions_and_provinces(hub):
    assert one(hub, "select r.name from provinces p join regions r on r.code = p.region_id where p.name = 'ADANA'") == "AKDENİZ"
    assert one(hub, "select count(distinct region_id) from provinces") == 7
    assert one(hub, "select count(*) from regions where name = 'DOĞU ANADOLU'") == 1
    assert one(hub, "select count(*) from customers where id <> rtrim(id)") == 0


def test_personnel_is_consistent(hub):
    assert one(hub, "select count(*) from personnel where manager_id is not null") > 70
    assert one(hub, "select count(*) from personnel where manager_id is null and title <> 'Director'") == 0
    assert one(hub, "select count(*) from personnel where left_at < hired_at or salary <= 0") == 0
    # nobody takes leave before joining or after leaving, and a record is never dated before its person joined
    assert one(hub, """select count(*) from personnel_leave l join personnel p on p.id = l.personnel_id
                       where l.starts_at < p.hired_at or l.ends_at < l.starts_at or l.ends_at > coalesce(p.left_at, date '2026-05-15')""") == 0
    assert one(hub, "select count(*) from disciplinary_records d join personnel p on p.id = d.personnel_id where d.starts_at < p.hired_at") == 0


def test_dates_and_claims(hub):
    assert str(one(hub, "select min(ordered_at) from orders")) == "2024-07-04"
    assert str(one(hub, "select max(required_at) from orders")) == "2026-06-11"
    assert one(hub, """select count(*) from claims c where not exists (
                         select 1 from order_lines l join products p on p.id = l.product_id
                         where l.order_id = c.order_id and p.category_id <= 6)""") == 0
    assert one(hub, """select bool_and(assessed_amount between total * 0.80 - 0.01 and total + 0.01) from claims c
                       join (select order_id, sum(unit_price * quantity * (1 - discount)) total from order_lines group by 1) t
                       using (order_id)""")


def test_readme_example_part_exists(hub):
    row = hub.execute("""select vehicle_make, vehicle_model from products
                         where part_code = 'WS-4471' and 2019 between year_from and year_to""").fetchone()
    assert row == ("Fiat", "Egea")
