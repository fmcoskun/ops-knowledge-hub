-- One schema of read-only views per department, one NOLOGIN role that may read
-- it, and one login user that is a member of exactly that role.

create schema sales;
create schema claims;
create schema mgmt;

-- Masking keeps enough to recognise a record, not enough to identify a person.
create function public.mask_phone(p text) returns text language sql immutable
as $$ select case when p is null then null else left(p, 3) || ' *** ** ' || right(p, 2) end $$;

create function public.mask_plate(p text) returns text language sql immutable
as $$ select case when p is null then null else split_part(p, ' ', 1) || ' *** ' || right(p, 2) end $$;

-- ---------------------------------------------------------------- sales
create view sales.categories_v       as select id, name, description from public.categories;
create view sales.products_v as
  select p.id, p.part_code, p.name, c.name as category, p.vehicle_make, p.vehicle_model,
         p.year_from, p.year_to, p.stock, p.on_order, p.reorder_level, p.price, p.discontinued
  from public.products p join public.categories c on c.id = p.category_id;
create view sales.customers_v as
  select id, name, contact_name, city, region, public.mask_phone(phone) as phone from public.customers;
create view sales.staff_v            as select id, name, title, reports_to, territory from public.staff;
create view sales.fitting_channels_v as select id, name from public.fitting_channels;
create view sales.orders_v as
  select id, customer_id, staff_id, channel_id, ordered_at, required_at, fitted_at,
         public.mask_plate(plate) as plate, service_fee, city
  from public.orders;
create view sales.order_lines_v as
  select order_id, product_id, unit_price, quantity, discount,
         round(unit_price * quantity * (1 - discount), 2) as line_total
  from public.order_lines;
create view sales.provinces_v as
  select p.code, p.name, r.name as region from public.provinces p join public.regions r on r.code = p.region_id;
create view sales.regions_v          as select code, name from public.regions;

-- --------------------------------------------------------------- claims
create view claims.claims_v as
  select claim_no, order_id, insurer, assessed_amount, status, opened_at, closed_at from public.claims;
create view claims.categories_v       as select id, name, description from public.categories;
create view claims.customers_v        as select * from sales.customers_v;
create view claims.fitting_channels_v as select id, name from public.fitting_channels;
create view claims.orders_v           as select * from sales.orders_v;
-- The claims team has no product catalog, so each line carries the part it refers to.
create view claims.order_lines_v as
  select l.order_id, l.product_id, p.part_code, p.name as part_name, c.name as category,
         l.unit_price, l.quantity, l.discount,
         round(l.unit_price * l.quantity * (1 - l.discount), 2) as line_total
  from public.order_lines l
  join public.products p   on p.id = l.product_id
  join public.categories c on c.id = p.category_id;
create view claims.provinces_v        as select * from sales.provinces_v;
create view claims.regions_v          as select code, name from public.regions;

-- ----------------------------------------------------------------- mgmt
create view mgmt.categories_v       as select id, name, description from public.categories;
create view mgmt.products_v as
  select p.id, p.part_code, p.name, c.name as category, p.supplier_id, p.vehicle_make, p.vehicle_model,
         p.year_from, p.year_to, p.stock, p.on_order, p.reorder_level, p.price, p.cost,
         p.price - p.cost as margin, p.discontinued
  from public.products p join public.categories c on c.id = p.category_id;
create view mgmt.suppliers_v as
  select id, name, city, country, lead_time_days, payment_terms from public.suppliers;
create view mgmt.customers_v        as select * from sales.customers_v;
create view mgmt.staff_v            as select * from sales.staff_v;
create view mgmt.fitting_channels_v as select id, name from public.fitting_channels;
create view mgmt.orders_v           as select * from sales.orders_v;
create view mgmt.order_lines_v      as select * from sales.order_lines_v;
create view mgmt.claims_v           as select * from claims.claims_v;
create view mgmt.personnel_v as
  select id, first_name, last_name, title, department, salary, bonus, hired_at, left_at, manager_id
  from public.personnel;
create view mgmt.personnel_leave_v as
  select personnel_id, leave_type, starts_at, ends_at from public.personnel_leave;
create view mgmt.disciplinary_records_v as
  select personnel_id, description, starts_at, ends_at from public.disciplinary_records;
create view mgmt.provinces_v        as select * from sales.provinces_v;
create view mgmt.regions_v          as select code, name from public.regions;

-- ---------------------------------------------------------------- roles
-- Roles are cluster-wide and survive `supabase db reset`, hence the guards.
do $$
declare
  d text;
  t text;
begin
  foreach d in array array['sales','claims','mgmt'] loop
    if not exists (select 1 from pg_roles where rolname = 'agent_' || d || '_ro') then
      execute format('create role %I nologin', 'agent_' || d || '_ro');
    end if;
    -- Created without a password, so it cannot log in until
    -- `python -m agents.auth --bootstrap` sets the one from AGENT_*_DB_URL.
    if not exists (select 1 from pg_roles where rolname = 'agent_' || d) then
      execute format('create role %I login', 'agent_' || d);
    end if;
    execute format('grant %I to %I', 'agent_' || d || '_ro', 'agent_' || d);

    execute format('grant usage on schema %I to %I', d, 'agent_' || d || '_ro');
    execute format('grant select on all tables in schema %I to %I', d, 'agent_' || d || '_ro');

    -- ALTER ROLE ... SET applies to the role that logs in and is NOT inherited
    -- through membership, so the limits go on the login user.
    t := case d when 'mgmt' then '10s' else '5s' end;
    execute format('alter role %I set statement_timeout = %L', 'agent_' || d, t);
    execute format('alter role %I set default_transaction_read_only = on', 'agent_' || d);
    execute format('alter role %I set search_path = %I', 'agent_' || d, d);
  end loop;
end $$;
