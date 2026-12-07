# Data AI Agent

A browser-based analytics assistant for PostgreSQL and file-based datasets. Ask questions in plain language, run read-only SQL analysis, explore uploaded files, and extract data from public APIs.

The application is built with **FastAPI**, **LangGraph**, **Pandas**, and **OpenRouter**. Vercel deployment uses **Neon Postgres** for the database and persistent file/history storage.

## Features

- **Conversational SQL analytics** — translate natural-language questions into read-only PostgreSQL queries and display tabular results.
- **File analysis** — upload CSV, JSON, or Parquet files and ask questions about their contents.
- **ETL workflows** — extract JSON data from HTTP APIs, transform datasets, and save results in CSV, JSON, or Parquet format.
- **Charts** — visualize database query results and file-based analysis.
- **Dataset selection** — choose a database table or saved file as the source for a question.
- **History and file ledger** — revisit previous questions and manage uploaded, extracted, and transformed files.

## Technology

| Area | Technology |
| --- | --- |
| Web application and API | FastAPI |
| Agent orchestration | LangGraph |
| Language model | OpenRouter (openai/gpt-4o-mini) |
| SQL database | PostgreSQL, including Neon |
| Data processing | Pandas |
| Deployment | Vercel |

## Requirements

- Python 3.12
- A PostgreSQL database
- An OpenRouter API key
- Neon account and Vercel project for hosted deployment

## Run locally

### 1. Clone the repository

`@bash
git clone https://github.com/yashrajrr/Agentic-AI-Data-Analyst-and-ETL-Automation-Agent.git
cd Agentic-AI-Data-Analyst-and-ETL-Automation-Agent
`@

### 2. Create a virtual environment and install dependencies

**Windows PowerShell**

`@powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
`@

**macOS / Linux**

`@bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
`@

### 3. Configure environment variables

Create a `.env` file in the project root. For a local PostgreSQL instance, use:

`@env
OPENROUTER_API_KEY=your_openrouter_api_key
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_DB=your_database
POSTGRES_USER=your_user
POSTGRES_PASSWORD=your_password
`@

Alternatively, provide a PostgreSQL connection string:

`@env
OPENROUTER_API_KEY=your_openrouter_api_key
DATABASE_URL=postgresql://<user>:<password>@<host>:5432/<database>?sslmode=require
`@

Keep `.env` private and out of version control. The application also accepts `AGENTDB_DATABASE_URL`, which takes priority over generic PostgreSQL URL variables and is used by the Vercel Neon integration.

### 4. Initialize the sample database (optional)

The repository includes sample CSVs for the `users`, `vehicles`, `rides`, `payments`, and `ratings` tables. To create these tables and load the sample rows, configure the database connection above and run:

`@bash
python feed_db.py
`@

> **Warning:** `feed_db.py` truncates the existing sample tables before reloading them. Run it only against a new database or when replacing their contents is intended.

### 5. Start the application

Run the API and web interface with:

`@bash
uvicorn api:app --reload
`@

Or run the interactive launcher:

`@bash
python main.py
`@

Open [http://localhost:8000](http://localhost:8000).

## Deploy to Vercel with Neon

1. Connect this GitHub repository to a Vercel project.
2. Add Neon to the Vercel project and make its PostgreSQL connection available as `AGENTDB_DATABASE_URL`.
3. Set `OPENROUTER_API_KEY` in the Vercel project’s environment variables.
4. Deploy the project. Vercel builds the FastAPI API and serves the web interface.

On Vercel, the application stores uploaded and transformed files and query history in the private `agent_internal` schema in Neon. Locally, working files are kept under `data/`. The `.vercelignore` file keeps local datasets and environment files out of deployment uploads.

## Project layout

```text
.
├── agents/             # Router, SQL analyst, and ETL analyst
├── data/               # Local sample datasets and working files
├── Models/             # Agent state schemas
├── scripts/            # Database and setup utilities
├── utils/              # Database, model, and file-storage helpers
├── api.py              # FastAPI application and API routes
├── feed_db.py          # Create and seed the sample SQL tables
├── index.html          # Browser interface
├── requirements.txt    # Python dependencies
└── vercel.json         # Vercel build and route configuration
```

## Data and security

- SQL questions are run against the selected PostgreSQL database.
- Uploaded data files are limited to 25 MB.
- Never commit API keys, database passwords, or production connection strings.
- The sample database loader replaces existing rows in its five sample tables when run.
