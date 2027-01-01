# Build on it

MedVault is a Python server (FastAPI, SQLite) with a dashboard in Next.js. Change what you like; the [license](../LICENSE) says what to do when you share it.

## Where things are

| Folder | What it does |
|---|---|
| `medvault/app.py`, `config.py`, `db.py` | the server, its settings, the database |
| `medvault/importer.py`, `imaging.py`, `stack.py`, `volume3d.py` | scans: copying them in, pictures, slices to one volume, 3D |
| `medvault/analysis.py`, `synthseg.py`, `jobs.py`, `gpu.py` | the AI on scans, one job at a time, and sharing the graphics card |
| `medvault/measure/`, `tags/`, `views/`, `compare/` | measurements, tags, saved views, comparing dates and reports |
| `medvault/records/` | health records: files, results, visits, providers, the journey |
| `medvault/mychart/` | signing in at a hospital and fetching from it |
| `medvault/assistant/` | the chat, and the tools the AI may use |
| `medvault/profiles/`, `auth/` | whose records are whose, and logins |
| `docker/` | the login page (Keycloak) and the brain map (SynthSeg) |
| `web/` | the dashboard |
| `tests/` | the tests |

The comment at the top of a file says what it is for.

## Ask a hospital for anything

Your MedVault can read whatever Epic shares with a patient's app, also what it has no page for. Ask it for anything by its
[FHIR name](https://fhir.epic.com/Specifications), and it passes on the hospital's answer:

    curl -H "X-Profile: 1" "http://127.0.0.1:8765/api/mychart/1/fhir/Goal"
    curl -H "X-Profile: 1" "http://127.0.0.1:8765/api/mychart/1/fhir/Observation?category=social-history"
    curl -H "X-Profile: 1" "http://127.0.0.1:8765/api/mychart/1/fhir/Practitioner/{id}"

`X-Profile` is the number of the person, and the number after `mychart/` that of the connection: `/api/me` and `/api/mychart` list
them. A name alone gives all of that person's, page after page, as one list. It only reads, and it needs a hospital that allows lasting
access. With logins on, call it from a page where you are signed in to MedVault.

`/api/records` has everything MedVault keeps, from all hospitals together. To have MedVault fetch one more kind of thing by itself, add a
line to `KINDS` in `medvault/mychart/extras.py`: it shows up under **Everything else**, in the search and for the AI.

What Epic doesn't give a patient's app isn't there: messages with your doctors, making appointments, and the images of scans.

## Good places to start

- **One more kind of record from MyChart:** `KINDS` in `medvault/mychart/extras.py`.
- **Which results belong in one table:** `medvault/records/together.py`. **When a change is worth a notice:** `medvault/records/watch.py`.
- **Something new the AI can look up or do:** `TOOLS` in `medvault/assistant/tools.py`.
- **Another AI step on scans:** `medvault/analysis.py`. White-matter lesions (LST-AI), for example, could run in Docker like SynthSeg.

## The dashboard

The dashboard lives in `web\` (Next.js + shadcn/ui). It's built into `web\out`, which
MedVault serves; you only need Node.js to rebuild it. After changing anything in `web\`,
run `build_ui.bat` (or rebuild the Docker image), then restart MedVault. For live editing,
start MedVault, then run `npm run dev` in `web\` and open http://localhost:3000.

## A new endpoint

Every request goes through `medvault/profiles/guard.py` first. It checks each id in the address, the query and the body, and answers as if
a record didn't exist when it belongs to somebody else. So ask for the open person with `Depends(current_profile)`, and only read what is theirs.
`tests/test_stranger.py` calls every endpoint as somebody who isn't allowed to; it fails until a new one is added there.

## Tests

    .venv\Scripts\python -m pip install -r requirements-dev.txt
    .venv\Scripts\python -m pytest

They use made-up people and need no graphics card and no AI model. For the dashboard, run `npx tsc --noEmit` and `npm run lint` in `web\`.

The repository is public: never put a real person's records, doctors or hospitals in code, tests or pictures.
