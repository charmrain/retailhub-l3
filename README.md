# RetailHub

Django workbench for Offer review and reporting, POP artwork, and the Suzhou Events & Pop-up Calendar. This baseline combines the production-adapted Offer handoff `ae32812a` with the local Events and access work.

## Start a clean development instance

From the repository root, run the commands below. Set unused localhost ports in the newly generated `retailhub/.env` if another local preview is running. The bootstrap script creates the file only if it does not exist.

```sh
python3 handoff/init_dev.py
cd retailhub
docker compose -p retailhub-dev up --build -d
docker compose -p retailhub-dev exec -T web python manage.py migrate --check
```

Open [the development preview](http://127.0.0.1:18080/) and [its health check](http://127.0.0.1:18080/healthz). The development stack uses its own MySQL volume and the AI stub. Create a local admin with `docker compose -p retailhub-dev exec web python manage.py createsuperuser`.

### Synthetic test data

From the `retailhub/` directory, the guarded Offer seed can populate a fresh development database with example stores and offers. Use the same Compose project name as above.

```sh
docker compose -p retailhub-dev exec -T web python manage.py shell < ../handoff/seed_demo.py
```

For local Events development, `compose.events-local.yaml` defines the existing lightweight preview, which uses a prebuilt image and an independent database. Its root `.env` uses the `EVENTS_MYSQL_PASSWORD`, `EVENTS_DJANGO_SECRET_KEY`, and optional `EVENTS_MYSQL_DATABASE` settings. Run `seed_popup_demo` only against the command's designated synthetic schema.

## Tests and translations

Run Django tests in a disposable MySQL test schema. The test database account needs permission to create and drop that schema. Run the frontend tests from the repository root:

```sh
node --test retailhub/static/js/tests/*.test.cjs
```

After editing the Chinese translation source, use `python manage.py compile_translations` in the application environment and track the rebuilt catalog.

## Linux deployment

Use the [offline deployment runbook](retailhub/deploy/offline-release.md) and `retailhub/compose.offline.yaml` for the Test and Prod deployment path. The older managed-MySQL Compose file supports the existing deployment contract tests. Promote the image verified in Test, with its Git revision recorded, and give each host its own runtime configuration, database, and media.

Keep live configuration, backups, uploaded files, and historical handoff archives outside Git. See [project working agreements](AGENTS.md) and the [POP artwork handbook](docs/POP_Layout_Handbook.md) for maintenance.
