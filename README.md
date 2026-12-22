# Agentic BI Builder

A workflow profiles one data file, uses AI to propose business metrics, checks calculations and generates editable Power BI project files.

## V2: exploration-first local app

V2 adds a local web app where you explore before you export: upload CSV data, get initial analyses, ask follow-up questions, branch from any earlier step, save the analyses you want and export only those as a native Power BI Project. The v1 workflow and browser demo below are unchanged.

![V2 demo](assets/v2/demo_v2.gif)

![Exploration workspace and comparison](assets/v2/workspace_comparison.png)

### Quickstart

Python 3.10 to 3.12 (V2 was verified on 3.12.0 and Windows only). From the repository root:

```bash
python -m venv .venv
# Activate the environment for your operating system.
python -m pip install -r requirements.txt
python -m exploration --data-dir .exploration-data --test-backend
```

Open `http://127.0.0.1:8000` (change the port with `--port`). `--test-backend` needs no key and makes no provider calls; its interpreter is deterministic and understands a limited set of phrasings.

### Provider configuration

Drop `--test-backend` to use a live provider. Set `LLM_PROVIDER` to `gemini` (default) or `mistral` and the matching `GEMINI_API_KEY` or `MISTRAL_API_KEY` in your shell environment; model variables are listed in [.env.example](.env.example). `python -m exploration` does not read a `.env` file itself. Live provider behaviour has not been verified for V2.

### Sessions and resume

Sessions, history, uploaded sources and results are stored under `--data-dir`. Restart with the same directory to resume. Runs interrupted by a restart are marked failed and can be retried. The app has no authentication and no session list: it is for one local user, and a session is reached by its random id, so keep its address. `.exploration-data/` is ignored by git; uploads in any other directory inside the repository are your responsibility.

### Input limits

CSV only, UTF-8. Defaults from [exploration/settings.py](exploration/settings.py): 100 MiB per upload (all files together), 1,000,000 rows, 200 columns, 10 s query timeout, 100,000 rows or 50,000,000 bytes per result. Several related CSV files can be uploaded together; only confirmed many-to-one relationships are joined.

### Export saved analyses

1. Save (pin) the analyses you want in the workspace.
2. Start the export and download the zip.
3. Extract it to a short path and open the `.pbip` in Power BI Desktop.
4. Home > Transform data > Edit parameters: set `SourceFolder` to the extracted folder that contains `data`, without a trailing backslash.
5. Apply changes, then Refresh. Visuals marked "(snapshot)" show the saved result and do not recalculate.

Opening and refreshing a V2 export in Power BI Desktop has not been verified yet.

### V2 documentation

[Architecture](docs/v2/architecture.md), [release notes draft](docs/v2/release_notes.md), [validation evidence](docs/v2/validation.md), [performance](docs/v2/performance.md), [decision log](docs/v2/decision_log.md), [v1 baseline](docs/v2/baseline.md).

## The problem

Starting a business-intelligence report means inspecting a dataset, choosing useful measures, writing calculations and building the report structure. I wanted to explore which parts an AI-assisted workflow could handle while keeping its suggestions checkable.

## What I built

I implemented the workflow, its typed data contracts, query execution, report compiler and tests. A typed contract defines the fields and values each step must provide. The compiler converts supported query patterns into Power BI's report and data-model files. Unsupported calculations are rejected rather than guessed.

I also maintain a smaller static browser demo for CSV uploads, online metric planning or offline simulation, local calculations and project downloads. The public version demonstrates the constrained flow rather than the whole Python application.

## Architecture

```mermaid
flowchart LR
    CSV[One CSV file] --> Profile[Inspect columns and data types]
    Profile --> AI[AI proposes metrics and SQL]
    AI --> Execute[Run queries in SQLite]
    Execute --> Review[Check results; allow one repair]
    Review --> Compile[Compile supported Power BI files]
    Compile --> Desktop[Open and refresh in Desktop]
```

This diagram describes the Python workflow. SQL is Structured Query Language, used to query the temporary SQLite database. LangGraph connects the workflow steps and limits the repair path to one retry; Pydantic checks the structured responses at step boundaries. The browser version asks for a restricted metric plan, not SQL, and calculates it directly in JavaScript.

```mermaid
flowchart LR
    CSV[Sample or uploaded CSV] --> Profile[Browser column profile]
    Profile --> Plan[Offline planner or Gemini proposal]
    Plan --> Check[Validate supported metric plan]
    Check --> Calculate[Calculate locally]
    Calculate --> Download[PBIP ZIP, CSV and receipt]
```

## How it works

In Python, the profiler identifies columns and types. The AI proposes key performance indicators (KPIs) with SQL queries. SQLite executes them; the review step can request one repair before supported calculations are compiled into Power BI report and data-model files. A rejected build exits with an explicit status and records its summary.

In the browser, the workflow inspects the CSV, infers or requests a restricted metric plan from its columns, validates it, calculates from the actual rows and exports a new project. Online failure remains an error; offline simulation is an explicit mode.

## ML / AI methodology

This is applied AI orchestration, not a trained predictive model. Gemini or Mistral proposes metrics in the Python path; Gemini provides the browser's online plan. Deterministic schemas and calculation checks constrain accepted output. The offline planner and stored specifications offer repeatable engineering comparisons, not a measured benchmark of AI quality.

Python proposals use column metadata; the reviewer also receives sampled query results. Browser planning sends the disclosed column metadata, never CSV rows. Provider calls in automated tests are mocked. No labeled metric-quality benchmark, general hallucination rate, time-saving study or verified successful visitor-key run is claimed.

## Engineering

LangGraph connects the Python steps and enforces the repair budget. Pydantic validates their typed contracts. SQLite executes real queries; the compiler generates supported report structures, DAX measures (Power BI calculations) and TMDL files (the text definition of its data model). Automated tests exercise workflow routing, accepted and rejected builds, calculations, report structure and command exit behavior.

The browser is static HTML/JavaScript, with CSV parsing, plan validation, calculations and ZIP export. There is no free-text prompt step: the original workflow infers metrics from the dataset profile. Its key is sent directly to Google, is never persisted and is cleared after a run. No app-owned backend or shared provider key is required. A Python CI workflow exists; account billing limits remain unchanged, and this release does not claim a green remote run.

## Results

The pipeline produces an **editable Power BI project** from supported single-table inputs, including report structure, visuals, DAX measures and semantic-model files. An analyst can inspect the generated calculations and continue editing the report in Power BI Desktop.

Typed validation, executed SQL and a bounded review/retry stage catch invalid outputs before compilation. Unsupported calculations fail explicitly. This connects AI metric proposals to executable calculations and native reporting artifacts; structural checks do not establish that every proposed metric is useful.

The recorded fictional sample was opened and refreshed in Power BI Desktop on **15 October 2026**, and its published ZIP matched the checked project. Native verification covers that sample only, not arbitrary generated reports. The browser demo also generates downloadable projects from supported uploaded CSVs.

See the [verification record](docs/verification_record.md) for test counts, sample arithmetic, repair details and provenance; the [historical evidence bundle](evidence/v1/README.md) for recorded runs; and the [compiler reference](docs/pbir_reference.md) for supported output. Provider calls in automated tests are mocked, and successful live generation with a valid browser key remains unverified.

## Demo

[Build a report in the public demo](https://tessa-agentic-bi-evidence.purple-tick-2127.chatgpt.site).

Use the 12 fictional sample invoices or upload your own CSV, then build and inspect a report. A CSV is a table stored as a text file. There are two modes:

- **Without a key:** the browser chooses a simple report plan and calculates it from your data. This is a deterministic simulation: the same input produces the same plan and results, without an AI call.
- **With your Gemini key:** Google proposes the metrics, then the browser checks the plan, calculates the results and builds the project. Your provider account's usage limits and charges apply. A failed online request is shown as an error; it is not silently replaced with a simulation.

Both modes download an editable Power BI Project (`.pbip`) ZIP, the actual input CSV and a run receipt containing the plan and calculated results. Right-click the ZIP and choose **Extract All**, then run the included `prepare_report.ps1` in PowerShell to set the CSV path (or use the manual path instructions). Open the extracted `BrowserDemo.pbip` in Windows Power BI Desktop and refresh. These are project source files, not a ready-made `.pbix` report. Do not open the `.pbip` from inside the ZIP: its report and semantic-model folders must be extracted alongside it. The recorded fictional sample was opened and refreshed in Power BI Desktop on 15 October 2026; its published ZIP matched the checked project.

I built this browser version so someone can try the idea without installing Python or signing in to my service. It supports one table, four to eight metrics and a fixed set of calculations. It is a smaller implementation than the Python workflow below, rather than a browser port of its full AI review workflow. The sample is fictional data, not the Chinook dataset used by the local examples. The source repository is now public.

The CSV stays in your browser. Online planning sends Google column metadata: names, types, missing-value counts, distinct-value counts and row count. It sends no row samples or minimum/maximum values. Column names and counts can still be sensitive. The key goes directly to Google in a request header, is never saved and is cleared after each run. See [browser-demo setup and limits](web-demo/README.md).

## Run locally

For the browser demo, serve the static files from the repository root:

```bash
python -m http.server 8000 --directory web-demo
```

Open `http://localhost:8000`. No backend or app-owned API key is needed. Online mode calls Google directly with the visitor's key. Hosting the full Python workflow on the same execution path would require a Python backend.

For the full Python workflow, supported versions are 3.10–3.12. The latest Windows verification used Python 3.12.0:

```bash
python -m venv .venv
# Activate the environment for your operating system.
python -m pip install -r requirements.txt
python -m pip install -r requirements-demo.txt
python -m pytest -q
python -m streamlit run app.py
```

The Streamlit app is a local web interface for the deterministic path: it uses stored metric specifications, executes their queries and compiles a downloadable project. It requires no API key. Base dependencies alone run 261 tests and skip the three optional interface tests; demo dependencies enable all 264.

To run the AI proposal/review steps, copy `.env.example` to `.env`, configure your Gemini or Mistral key, then run:

```bash
python run_agent.py --input data/raw/chinook.csv --output output/chinook_report
```

Live-provider calls require your provider account and may incur its normal usage charges.

## Repository structure

- `agent/`: profiling, provider clients, query execution and review graph.
- `pbir/`: report/data-model contracts and compiler.
- `web-demo/`: hosted browser demo, sample and browser tests.
- `app.py`, `demo_core.py`: offline Streamlit interface and deterministic core.
- `run_agent.py`, `scripts/`: command-line runs and evidence tools.
- `evidence/v1/`, `assets/`: provenance-labeled records and historical illustrations.
- `tests/`, `docs/`: regression checks and file-format reference.

See [STRUCTURE.md](STRUCTURE.md) for the detailed tree and [compiler reference](docs/pbir_reference.md) for format constraints.

## Limitations

- One table at a time; no joins between tables. Python SQL is validated for SQLite. The browser accepts supported metric operations rather than arbitrary queries.
- The Python report compiler supports a declared set of aggregate/query shapes and four visual types. A build with fewer than four usable visuals is rejected. The browser supports four to eight metrics using sum, average, count, minimum, maximum or distinct count, displayed as cards, bars, lines or tables.
- Proposed metrics must still make business sense. A valid query does not prove a useful metric or a reliable AI reviewer.
- Python metric generation receives column metadata; its review step receives sampled result rows. The whole Python live workflow is not metadata-only. The browser's online planner sends only the disclosed metadata.
- Output is a Power BI Project (`.pbip`), a folder of report/model files. Windows and Power BI Desktop are needed to open it. The compiled model contains an absolute CSV path; relocate that path or keep the input at the documented location, then refresh. See the public example's explicit download instructions.
- No Power BI Service deployment, production adoption, multi-user service or general reflection-success rate is claimed.

This is a mentored portfolio prototype without established production adoption or measured business time savings. Historical provider identities are incomplete and reconstructed fixtures remain labeled. Successful live generation with a valid browser key remains unverified. Desktop opening and refresh are verified for the recorded fictional sample only.

## What I would improve next

1. Record a successful live-key run and verify that newly generated project in Power BI Desktop.
2. Add a small labeled set of useful metrics and expected values to evaluate AI proposals.
3. Improve portable CSV paths and explain unsupported calculations at the point of export.

## My contribution

I designed and implemented the main workflow, profiler, provider integration, query execution, report compiler, tests and documentation under mentorship. Mentor Adeyeri Michael contributed review, scaffolding and specific validation hardening; I do not claim sole authorship of those changes. Later browser and portfolio repairs were completed with AI assistance, separate from the original authored implementation history.
