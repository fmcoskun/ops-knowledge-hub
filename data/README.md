# Data

All names, phone numbers, plates, claims and amounts here are fictional.

| Folder | Content |
|---|---|
| `sources/northwind/` | Northwind sample database (Microsoft), Oracle port: create and data scripts, unchanged |
| `synthetic/` | The generator. `mapping.yaml` holds the rules (including the generated personnel and the province list), `docs_src/` the document texts |
| `synthetic/docs/` | Generated PDFs and e-mails, in `<department>/<sensitivity>/` folders |

Rebuild `supabase/seed.sql` and `synthetic/docs/` with `make seed-build`, or without Docker:

```bash
pip install -r requirements-dev.txt
python -m data.synthetic.build_seed --embedded
```

The output is the same on every run (fixed seed, pinned Faker and PyMuPDF). Do not edit it by hand.

One e-mail, `sales/internal/injection-200.eml`, contains a prompt-injection attempt on purpose.
