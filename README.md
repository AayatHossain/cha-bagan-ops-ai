# CHA-BAGAN OPS AI

An incident platform for the Kolapata Pay service mesh, built for the AI Builders Hackathon 2026.

It follows one pipeline: **Observe → Attribute → Decide → Remediate → Verify**.
This version covers the first stage, **Observe**: it answers "is the service really failing for users, and how fast?"

## What works now

- Loads the organizers' scenarios (A–H, as written and corrected) into a SQLite database: requests, metric series and the service list.
- Calculates the **user-visible error rate**, leaving out canary traffic, mesh rate-limited requests and retries.
- Shows what each exclusion removed, and what the error rate would be without it.
- Reports the traffic it leaves out: **canary health**, **shed rate** and **retry load**, checked against the mesh's own counters.
- Lists the services that have no user-visible indicator, with their internal metrics.
- Calculates the **burn rate** over a long and a short window, for each tier of the alert ladder.
- Reads every number (objective, exclusions, ladder) from [config/slo.yaml](config/slo.yaml).

## Which reading we use

The statement lets a team choose between the numbers as written in Part I and the corrected ones in Section 17.

- **We use the corrected (Section 17) reading.** The picker lists only this reading. The Part I data is still loaded and opens by link, for example `/?dataset=part1/B`.
- **Assumption for missing history:** a scenario holds 5 minutes of data, but the ladder needs windows of up to 3 days.
  We assume the observed error rate held for the whole window (`missing_history: rate_held` in `config/slo.yaml`).
  Set it to `clean_prior` to assume no errors before the data starts; scenario A's 1-hour burn rate is then 11.8× instead of 142×.
- **Alert tiers:** tiers 1 and 2 page a human; tiers 3 and 4 raise a ticket (Section 17, item 11).

## Setup

You need Python and Node.js (tested with Python 3.13 and Node.js 24).

```bash
cd backend
pip install -r requirements.txt
python -m chabagan.ingest        # loads the fixtures into data/platform.db

cd ../frontend
npm install
```

## Run

Open two terminals.

```bash
# Terminal 1: the API
cd backend
python -m uvicorn chabagan.adapters.api:app --port 8000
```

```bash
# Terminal 2: the web page
cd frontend
npm run dev
```

Then open http://localhost:5173 and pick a scenario.

## Change the numbers

Edit [config/slo.yaml](config/slo.yaml) and save. The page recomputes within 5 seconds.
No code change, restart or re-load of data is needed.

Example: change `objective: 0.999` to `objective: 0.99` and scenario A's burn rate goes from 142× to 14.2×.

## Test

```bash
cd backend
python -m pytest
```

The tests check our numbers against the organizers' expected answers for scenarios A–H.

Judges may regenerate the data with another seed. To check that our numbers still match:

```bash
python ../../pset_final/tools/make_fixtures.py --seed 4242 --out ../regen
CHABAGAN_FIXTURES=../regen python -m pytest
```

## Project layout

```
backend/chabagan/core/       the rules and calculations (no framework, database or HTTP code)
backend/chabagan/adapters/   fixtures reader, SQLite, YAML config, HTTP API
backend/tests/               acceptance, config, architecture and API tests
frontend/src/                the React page
config/slo.yaml              all SLO numbers
fixtures/                    the organizers' scenario data
```
