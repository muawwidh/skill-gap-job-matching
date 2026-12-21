# Skill Gap Job Matching

A web application that helps people find jobs that fit their skills. You upload
your CV, and the system finds job ads that match it. For each job it shows which
skills you already have, which ones you have something close to, and which ones
are missing. It supports career decisions; it does not select candidates.

## How it works

- Reads the skills in your CV and in each job ad.
- Links those skills to two public skill catalogues, ESCO and O\*NET, so that
  different wordings of the same skill are recognised.
- Uses a language model to find the jobs whose text is most similar to your CV.
- Explains each job by listing your matched, related and missing skills.
- You check the skills found in your CV before they are used.

## How to run it

You need Docker with Compose 2.24 or newer.

1. Copy the settings file, then set `SECRET_KEY` in `.env` to a long random value:
   `cp .env.example .env`
2. Build, then download the language model:
   `docker compose build`
   `docker run --rm -v "$PWD/models:/models" skillgap-backend:local python -m app.retrieval.cli provision-model --path /models/multilingual-e5-small-fd1525a`
3. Start:
   `docker compose --profile maintenance run --rm migrate`
   `docker compose up -d`
4. Create an admin account: register at http://localhost:5173, then run
   `docker compose exec backend python -m app.utils.manage_role you@example.com admin`
   and sign in again.
5. Download [ESCO 1.2.1](https://esco.ec.europa.eu/en/use-esco/download) (classification, English, CSV) and O\*NET 31.0:
   `curl -LO https://www.onetcenter.org/dl_files/database/db_31_0_csv.zip`
   Upload both ZIP files on the **Taxonomy** page, with versions `1.2.1` and `31.0`.
6. Import jobs:
   `docker compose exec backend python -m app.job_sources.cli import-live-jobs`
7. Open http://localhost:5173, register as a candidate and add a CV.

## Tests

- Backend, quick (unit tests): `docker run --rm -v "$PWD:/repo:ro" -w /repo/backend skillgap-backend:local sh -c "pip install -q -r requirements/dev.txt && python -m pytest -q -p no:cacheprovider"`
- Backend, full (with a throwaway test database and the downloaded model): `docker compose --profile test run --rm backend-tests; docker compose --profile test rm -sf test-db`
- The only tests still skipped need the private evaluation data, which is not distributed, and the full O\*NET 31.0 package, which they find only if `db_31_0_csv.zip` from step 5 is in the project folder.
- Frontend: `(cd frontend && npm install && npm test)`

## Data sources

- ESCO: the ESCO classification of the European Commission, version 1.2.1.
- O\*NET: O\*NET 29.0 and 31.0 Databases by the U.S. Department of Labor, Employment and Training Administration (USDOL/ETA), used under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). O\*NET® is a trademark of USDOL/ETA, which has not approved, endorsed or tested the modified excerpts in the tests.
- Language model: `intfloat/multilingual-e5-small` (MIT licence).
- Arbeitnow: jobs from its public job board API.
- Greenhouse: jobs from its public job board API.
