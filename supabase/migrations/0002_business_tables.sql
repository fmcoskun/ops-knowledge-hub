-- Business tables. Agents never read these directly: see 0005_department_views.sql.

create table regions (
  code int primary key,
  name text not null unique
);

create table provinces (
  code      int primary key,
  name      text not null unique,
  region_id int  not null references regions(code)
);

create table categories (
  id          int primary key,
  name        text not null unique,
  description text
);

create table suppliers (
  id             int primary key,
  name           text not null,
  city           text,
  country        text,
  lead_time_days int  not null check (lead_time_days > 0),
  payment_terms  text not null
);

create table products (
  id            int primary key,
  part_code     text not null unique,
  name          text not null,
  category_id   int  not null references categories(id),
  supplier_id   int  references suppliers(id),
  vehicle_make  text,               -- null for universal parts (adhesives, accessories)
  vehicle_model text,
  year_from     int,
  year_to       int,
  stock         int  not null,
  on_order      int  not null,
  reorder_level int  not null,
  price         numeric(12,2) not null,
  cost          numeric(12,2) not null,
  discontinued  boolean not null,
  check (year_from <= year_to)
);

create table customers (
  id           text primary key,
  name         text not null,
  contact_name text,
  city         text,
  region       text,
  phone        text
);

create table staff (
  id         int primary key,
  name       text not null,
  title      text,
  reports_to int references staff(id),
  territory  text
);

create table fitting_channels (
  id   int primary key,
  name text not null unique
);

create table orders (
  id          int primary key,
  customer_id text not null references customers(id),
  staff_id    int  references staff(id),
  channel_id  int  references fitting_channels(id),
  ordered_at  date not null,
  required_at date,
  fitted_at   date,
  plate       text,
  service_fee numeric(12,2) not null,
  city        text
);

create table order_lines (
  order_id   int not null references orders(id) on delete cascade,
  product_id int not null references products(id),
  unit_price numeric(12,2) not null,
  quantity   int not null check (quantity > 0),
  discount   numeric(4,3) not null check (discount between 0 and 1),
  primary key (order_id, product_id)
);

create table claims (
  claim_no        text primary key,
  order_id        int  not null unique references orders(id),
  insurer         text not null,
  assessed_amount numeric(12,2) not null,
  status          text not null check (status in ('pending','approved','rejected','closed')),
  opened_at       date not null,
  closed_at       date,
  check (closed_at >= opened_at),
  check ((closed_at is not null) = (status in ('closed','rejected')))
);

create table personnel (
  id         int primary key,
  first_name text not null,
  last_name  text not null,
  title      text,
  department text,
  salary     numeric(12,2),
  bonus      numeric(12,2),
  hired_at   date,
  left_at    date,
  manager_id int references personnel(id)
);

create table personnel_leave (
  id           int generated always as identity primary key,
  personnel_id int  not null references personnel(id),
  leave_type   text not null,
  starts_at    date not null,
  ends_at      date not null
);

create table disciplinary_records (
  id           int generated always as identity primary key,
  personnel_id int  not null references personnel(id),
  description  text not null,
  starts_at    date,
  ends_at      date
);

create index on products (category_id);
create index on orders (customer_id);
create index on orders (ordered_at);
create index on order_lines (product_id);
create index on claims (insurer, status);
create index on personnel_leave (personnel_id);
