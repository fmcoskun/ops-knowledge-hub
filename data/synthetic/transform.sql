-- ext_northwind (converted source) + gen.* (retheme.py) -> public business tables.

insert into regions   select code, name from gen.regions;
insert into provinces
select n.code, n.name, r.region
from gen.province_names n
join gen.province_regions r on r.province = n.code;

insert into categories       select id, name, description from gen.categories;
insert into fitting_channels select id, name from gen.channels;
insert into suppliers        select id, name, city, country, lead_time_days, payment_terms from gen.suppliers;

insert into products
select p.product_id, g.part_code, g.name, p.category_id, p.supplier_id,
       g.vehicle_make, g.vehicle_model, g.year_from, g.year_to,
       p.units_in_stock, p.units_on_order, p.reorder_level,
       p.unit_price::numeric(12,2), g.cost, p.discontinued <> 0
from ext_northwind.products p join gen.products g on g.id = p.product_id;

insert into customers
select g.id, g.name, g.contact_name, p.name, r.name, g.phone
from gen.customers g
join provinces p on p.code = g.province
join regions r   on r.code = p.region_id;

insert into staff
select e.employee_id, g.name, e.title, e.reports_to,
       (select string_agg(distinct rtrim(rg.region_description), ', ')
          from ext_northwind.employee_territories et
          join ext_northwind.territories t using (territory_id)
          join ext_northwind.region rg using (region_id)
         where et.employee_id = e.employee_id)
from ext_northwind.employees e join gen.staff g on g.id = e.employee_id;

insert into orders
select o.order_id, rtrim(o.customer_id), o.employee_id, ch.id,
       (o.order_date    + s.date_shift)::date,
       (o.required_date + s.date_shift)::date,
       (o.shipped_date  + s.date_shift)::date,
       g.plate, o.freight::numeric(12,2), c.city
from ext_northwind.orders o
cross join gen.params s
join gen.orders g on g.id = o.order_id
join customers c  on c.id = rtrim(o.customer_id)
left join gen.channels ch on ch.id = o.ship_via;

insert into order_lines
select order_id, product_id, unit_price::numeric(12,2), quantity, discount::numeric(4,3)
from ext_northwind.order_details;

insert into claims
select claim_no, order_id, insurer, assessed_amount, status, opened_at, closed_at from gen.claims;

insert into personnel
select id, first_name, last_name, title, department, salary, bonus, hired_at, left_at, manager_id
from gen.personnel;

insert into personnel_leave (personnel_id, leave_type, starts_at, ends_at)
select personnel_id, leave_type, starts_at, ends_at from gen.personnel_leave
order by 3, 1, 4;

insert into disciplinary_records (personnel_id, description, starts_at, ends_at)
select personnel_id, description, starts_at, ends_at from gen.disciplinary_records
order by 3, 1;
