# Spendwise Agent

Spendwise Agent is organized as a monorepo with a Next.js frontend and a
FastAPI backend.

## Repository layout

```text
backend/   FastAPI service
frontend/  Next.js application
```

## Local setup

### Prerequisites

- Node.js and npm
- Python
- Docker Desktop with Docker Compose

### Configure environment

From the repository root, copy the example files and provide local values:

```text
.env.example          -> .env
frontend/.env.example -> frontend/.env.local
backend/.env.example  -> backend/.env
```

Set a unique local `POSTGRES_PASSWORD` in the root `.env`. Replace the password
placeholder in `backend/.env`'s `DATABASE_URL` with the same password; the
default database name and user in both examples are `spendwise`. For simplicity,
use only letters and numbers in the password. If you use URL-special characters,
percent-encode them in `DATABASE_URL` while keeping the raw password in the
root `.env`.

Do not commit local environment files or use local credentials in production.
The example files contain placeholders, not actual secrets.

### Start the local database

Run these commands from the repository root:

```powershell
docker compose up -d postgres
docker compose ps
docker compose exec postgres psql -U spendwise -d spendwise -c "SELECT 1;"
```

- `docker compose up -d postgres` creates and starts the `postgres` service.
  `-d` runs it in the background.
- `docker compose ps` shows whether the container is running and healthy.
- `docker compose exec postgres ...` runs a command inside the running
  container. `psql` connects using the local database user and name;
  `-c "SELECT 1;"` runs a simple query to verify the connection. If you changed
  the database name or user in `.env`, use those values in this command and
  in the backend URL too.

To verify the backend's `DATABASE_URL`, load its value without printing it and
use it to connect:

```powershell
$line = Get-Content backend\.env | Where-Object { $_ -match '^DATABASE_URL=' } | Select-Object -First 1
$url = $line.Substring('DATABASE_URL='.Length)
docker compose exec --env "DATABASE_URL=$url" postgres sh -c 'psql "$DATABASE_URL" -c "SELECT 1;"'
```

`Get-Content` reads the local file; `Where-Object` selects the URL line and
`Substring` removes its key. `exec --env` passes the URL into the container,
where `psql` uses it to run the query. This test connects from inside the
container; the backend running on the host uses the published localhost port.

The database listens on `localhost:5432`. Its data is kept in a named Docker
volume, so it remains when the container is stopped or recreated.

### Changing an existing database password

The PostgreSQL image uses `POSTGRES_PASSWORD` only when initializing an empty
data volume. Changing `.env` alone does not update an existing database.
To rotate an existing password without deleting data:

1. Keep the current database user, database name, and password in the root
   `.env` and start the database if it is stopped.
2. Run `docker compose exec postgres psql -U spendwise -d spendwise`, replacing
   the user and database if necessary. At the `psql` prompt, enter
   `\password spendwise` and follow the password prompts. Enter `\q` to exit.
3. Update `POSTGRES_PASSWORD` in the root `.env` and the password in
   `backend/.env` to match. Recreate the container with
   `docker compose up -d postgres`, then run the URL verification above.

To stop the database without deleting its data, run:

```powershell
docker compose down
```

### Set up backend migration tooling

From the repository root:

```powershell
python -m venv backend\.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

The first command creates an isolated Python environment; the second installs
Alembic (schema migrations), SQLAlchemy (database tooling), Psycopg 3 (the
PostgreSQL driver), and python-dotenv (local environment configuration).
Using the environment's Python executable directly avoids needing to activate
it in each terminal.

Alembic loads `backend\.env` without overriding an existing process
`DATABASE_URL`. Both `postgresql://` and `postgresql+psycopg://` URLs select
Psycopg 3. Keep credentials out of `backend\alembic.ini`.

Inspect migration history and the connected database's current revision:

```powershell
.\backend\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini history
.\backend\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini current
```

`history` lists migration files without connecting. `current` connects using
`DATABASE_URL` and reads the database's revision without applying migrations.
History includes revision `0001`, which creates the core schema. A fresh
database has no current revision until the migration is applied.

Apply the migration with:

```powershell
.\backend\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini upgrade head
```

`head` means the latest migration revision. To generate SQL without connecting
or applying changes, add `--sql` to that command. Migrations are authored
explicitly; ORM metadata and `--autogenerate` are not configured yet.

### Core schema (revision 0001)

- `users`: UUIDv4 primary key, required unique email (case-sensitive), required
  name and provider, and a creation timestamp.
- `expenses`: UUIDv4 primary key, required owner referencing `users.id` with
  `ON DELETE RESTRICT`, positive `NUMERIC(12,2)` amount, required category and
  expense date, optional description and idempotency key, and creation/update
  timestamps.
- Categories are a PostgreSQL enum: `Food`, `Groceries`, `Entertainment`,
  `Travel`, `Rent`, `Fees`, `Others`. Changing this list requires a migration.
- UUIDs default to PostgreSQL's built-in `gen_random_uuid()`; timestamps use
  `TIMESTAMPTZ` and default to `CURRENT_TIMESTAMP`.
- A partial unique index prevents duplicate non-null idempotency keys per
  user. Different users can reuse keys, and multiple null keys are allowed.
  API handling of retries remains separate work.
- An additional `user_id` index supports retrieving a user's expenses,
  including expenses without an idempotency key.
- A database trigger refreshes `updated_at` on every expense row update,
  including updates assigning unchanged values. It uses `statement_timestamp()`
  so successive update statements within a transaction get their own times.

Preview the first migration's rollback SQL without changing the database:

```powershell
.\backend\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini downgrade 0001:base --sql
```

`base` means no applied revisions; `0001:base` supplies the starting revision
for offline generation. The rollback removes the trigger, function, indexes,
tables, and enum. **Executing it deletes all user and expense data.**
Do not treat a downgrade as a backup, and test rollback only on a disposable
database. SQL preview alone does not verify PostgreSQL execution or constraints.

Run the migration-configuration tests (database tests are skipped by default):

```powershell
.\backend\.venv\Scripts\python.exe -m unittest discover -s backend\tests -v
```

To also run PostgreSQL integration tests:

```powershell
$env:RUN_DATABASE_TESTS = "1"
try {
    .\backend\.venv\Scripts\python.exe -m unittest discover -s backend\tests -v
} finally {
    Remove-Item Env:\RUN_DATABASE_TESTS
}
```

These tests require a localhost `DATABASE_URL` and an account with permission
to create databases. They create a uniquely named `spendwise_test_...` database,
apply/downgrade/reapply the migration, verify constraints and timestamps, and
drop only that database during cleanup, including on test failures. They do
not migrate or insert records into the configured application database.
If the process is forcibly terminated, cleanup may not run; the printed
test database name identifies the exact database to clean up manually.

The frontend and backend application services remain scaffolding; their
application start commands will be added with the service implementation.
