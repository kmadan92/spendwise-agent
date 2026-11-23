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

The frontend and backend directories are scaffolding at this stage; their
dependency manifests and application start commands will be added with the
service implementation.
