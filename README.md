# DriftWatch

[![CI](https://github.com/rizwanuddin/DriftWatch/actions/workflows/ci.yml/badge.svg)](https://github.com/rizwanuddin/DriftWatch/actions/workflows/ci.yml)

**Semantic narrative-drift detection across historical news coverage**

DriftWatch tracks how the public narrative around a company, person, product, or organization changes over time.

A user defines a subject and topic—for example, **Netflix** and **advertising strategy**. DriftWatch retrieves historical news coverage, filters unrelated results, converts accepted text into semantic embeddings, and compares newer coverage with an early narrative baseline.

The result is an interactive timeline that helps users investigate when:

- Is the coverage still relevant to the original topic?
- How different is the current narrative from the early narrative?
- When did major narrative changes appear?
- Which articles provide evidence for those changes?

> DriftWatch measures changes in language and meaning. It does not determine whether a company is truthful or deceptive.

---

## Features

- Track any company, product, person, or organization
- Configure a specific topic and semantic topic anchor
-- Search across custom historical date ranges
- Sample representative periods across large date ranges
- Filter articles using subject and alias matching
- Restrict results to approved official domains
- Apply semantic topic-relevance filtering
- Generate 384-dimensional sentence embeddings
- Calculate historical narrative shift, averaged by month
- Track several subjects side by side, and delete them one at a time
- Keep rejected articles so filter accuracy can be measured
- Display an interactive monthly timeline
- Compare early and current narrative evidence
-- Export scored results as CSV
- Run the complete stack with Docker Compose
- Monitor PostgreSQL, Redis and API health

---

## Application preview

The dashboard provides:

-- Topic and subject configuration
- Historical date-range selection
- Public-coverage and official-source modes
- Topic-match and monthly narrative-shift scores
- Interactive timeline filtering
- Earlier-versus-current narrative cards
- Source links and publication dates
- Emerging-theme summaries
- CSV export

---

## Architecture

```mermaid
flowchart LR
    USER[User] -->|Configure subject and topic| UI[HTML, CSS and JavaScript Dashboard]
    UI -->|HTTP requests| API[FastAPI API]

    API -->|Historical search queries| SERP[SerpApi / Google News]
    SERP -->|Candidate articles| API

    API -->|Encode article text| MODEL[Sentence Transformers]
    MODEL -->|384-dimensional embeddings| API

    API -->|Queue accepted records| REDIS[(Redis)]
    REDIS -->|Deliver jobs| WORKER[RQ Worker]
    WORKER -->|Persist metadata and vectors| DB[(PostgreSQL + pgvector)]

    API -->|Read and score vectors| DB
    API -->|JSON timeline| UI
    UI -->|Visualize results| CHART[Chart.js]
```

### Main components

| Component | Responsibility |
|---|---|
| Dashboard | Collects configuration and visualizes results |
| FastAPI API | Validates requests, searches articles, generates embeddings and calculates scores |
| SerpApi | Retrieves current and historical Google News results |
| Sentence Transformers | Converts text into semantic vectors |
| Redis | Holds persistence jobs for the worker |
| RQ worker | Validates and stores accepted results |
| PostgreSQL | Stores subjects, articles, dates and metadata |
| pgvector | Stores embeddings and performs cosine-distance calculations |
| Chart.js | Renders the interactive drift timeline |
| Docker Compose | Builds, starts and connects the services |

---

## Ingestion and analysis pipeline

```mermaid
flowchart TD
    A[User enters subject, topic and dates] --> B[FastAPI validates the configuration]
    B --> C[Store entity in PostgreSQL]
    C --> D[Build focused search queries]
    D --> E[Divide long history into representative windows]
    E --> F[Request Google News results through SerpApi]

    F --> G{Subject or alias mentioned?}
    G -->|No| R1[Save as rejected]
    G -->|Yes| H{Source allowed?}

    H -->|No| R2[Save as rejected]
    H -->|Yes| I[Combine headline and snippet]

    I --> J[Generate semantic embedding]
    J --> K[Compare with topic anchor]

    K --> L{Relevant enough?}
    L -->|No| R3[Save as rejected]
    L -->|Yes| N[Queue persistence job in Redis]
    N --> O[RQ worker receives job]
    O --> P[Store article and vector in PostgreSQL]

    P --> Q[Create frozen early baseline]
    Q --> S[Average narrative shift by month]
    S --> T[Return timeline to dashboard]
```

### 1. Subject configuration

A tracking configuration can contain:

- **Subject:** the organization or product that must be mentioned
- **Topic:** the issue being investigated
- **Topic anchor:** a precise description of the topic’s intended meaning
- **Aliases:** alternative names that count as subject mentions
- **Search angles:** phrases used to find different sides of the topic
- **Source scope:** public news coverage or selected official sources
- **Official domains:** allowed domains when official-source mode is enabled
- **Historical range:** the earliest and latest dates to investigate

### 2. Historical sampling

Searching every article from every month across several years is slow, expensive and prone to API timeouts.

DriftWatch divides a large date range into a limited number of representative windows. It retrieves a small sample from each selected period instead of attempting to download the entire archive.

The ingestion system also:

- Retries transient timeouts
- Adds delays between requests
- Skips an individual failed window instead of cancelling the entire run
- Preserves coverage across the requested historical range

### 3. Hard relevance filtering

Before an article reaches the embedding model, it must mention:

- The configured subject, or
- One of the configured aliases

When official-source mode is selected, the result must also belong to an approved domain.

This prevents a semantically similar but unrelated company from contaminating the analysis.

### 4. Semantic relevance filtering

Keyword matching alone cannot reliably recognize paraphrases.

DriftWatch uses the `all-MiniLM-L6-v2` sentence-transformer model to generate:

- One vector for the topic anchor
- One vector for each candidate article

The vectors are compared using cosine similarity. Articles below the configured relevance threshold are rejected.

### 5. Persistence

Accepted records are sent to Redis as RQ jobs.

The worker:

- Validates the embedding dimension
- Parses absolute and relative publication dates
- Confirms that the tracked entity still exists
- Prevents duplicate inserts
- Stores article metadata and embeddings in PostgreSQL

### 6. Scoring

After ingestion, DriftWatch calculates narrative shift for every accepted article, and PostgreSQL averages it by month for the chart. Articles without a publication date are left out of the monthly averages.

---

## Understanding the scores

### What is an embedding?

An embedding is a numerical representation of a piece of text.

```text
“Netflix will keep the service free from advertising”
                         ↓
              Sentence-transformer model
                         ↓
        [0.021, -0.188, 0.074, ... 384 values]
```

Text with similar meaning generally produces vectors pointing in similar directions.

### Cosine distance

DriftWatch uses cosine distance to compare two semantic vectors.

```text
cosine distance = 1 - cosine similarity
```

- A smaller distance means the meanings are more similar.
- A larger distance means the meanings are more different.

### Topic relevance

Topic relevance compares an article with the user-defined topic anchor.

```text
topic relevance = cosine similarity(article embedding, topic-anchor embedding)
```

Articles scoring below `TOPIC_RELEVANCE_THRESHOLD` are saved to `rejected_articles` instead of the timeline.

### Narrative baseline

The narrative baseline is the average embedding of the earliest relevant statements.

```mermaid
flowchart LR
    A[Early article 1] --> AVG[Average vector]
    B[Early article 2] --> AVG
    C[Early article 3] --> AVG
    AVG --> BASE[Fixed early baseline]
```

The baseline remains frozen. New articles do not continuously move the reference point.

### Narrative shift

Narrative shift compares an article with the frozen early baseline.

```text
narrative shift = distance(article embedding, early baseline)
```

This helps answer:

> How different is the current narrative from the earliest relevant narrative?

Keeping topic relevance and narrative shift separate is important. An article may differ substantially from the early narrative while still being highly relevant to the selected topic.

---

## Technology stack

### Backend

| Technology | Usage |
|---|---|
| Python 3.11 | Core application language |
| FastAPI | REST API, validation and error handling |
| Uvicorn | ASGI server for FastAPI |
| Pydantic | Request validation and data normalization |
| Psycopg 3 | PostgreSQL database driver |
| psycopg-pool | Reusable database connection pooling |

### Machine learning and data processing

| Technology | Usage |
|---|---|
| Sentence Transformers | Semantic text embedding generation |
| `all-MiniLM-L6-v2` | Produces 384-dimensional embeddings |
| NumPy | Numerical and vector operations |
| Cosine distance | Topic and narrative comparison |

### Data and background processing

| Technology | Usage |
|---|---|
| PostgreSQL 16 | Relational metadata storage |
| pgvector | Vector storage and similarity queries |
| Redis 7 | Job queue and rate-limit state |
| RQ | Redis-backed Python background jobs |

### Frontend

| Technology | Usage |
|---|---|
| HTML | Dashboard structure |
| CSS | Responsive visual design |
| JavaScript | API communication and UI state |
| Chart.js | Interactive drift and narrative charts |

### Infrastructure

| Technology | Usage |
|---|---|
| Docker | Packages application dependencies |
| Docker Compose | Runs and networks the complete stack |
| Docker volumes | Persist PostgreSQL and Redis data |
| Health checks | Verify service readiness |
| Environment variables | Keep configuration outside source code |
| GitHub Actions | Runs the test suite on every push |

---

## Docker architecture

DriftWatch runs as four Docker Compose services.

```mermaid
flowchart LR
    subgraph HOST[Host computer]
        BROWSER[Browser<br/>localhost:8000]

        subgraph NETWORK[Docker Compose private network]
            API[api<br/>FastAPI and Uvicorn]
            WORKER[worker<br/>RQ worker]
            DB[(db<br/>PostgreSQL and pgvector)]
            REDIS[(redis<br/>Redis)]
        end

        PGVOL[(PostgreSQL volume)]
        RDVOL[(Redis volume)]
    end

    BROWSER -->|Port 8000| API
    API -->|db:5432| DB
    API -->|redis:6379| REDIS
    WORKER -->|redis:6379| REDIS
    WORKER -->|db:5432| DB
    DB --- PGVOL
    REDIS --- RDVOL
```

### How the containers communicate

Docker Compose creates a private network and internal DNS entries for every service.

Inside the Docker network:

```text
API → PostgreSQL: db:5432
API → Redis:      redis:6379
Worker → Redis:   redis:6379
Worker → Database: db:5432
```

The API must use `db` rather than `localhost` as the PostgreSQL hostname. Inside a container, `localhost` refers to that same container.

The browser runs outside Docker, so Compose publishes the API port:

```text
Host port 8000 → API container port 8000
```

The dashboard is therefore available at:

```text
http://localhost:8000
```

### Images and containers

- A **Dockerfile** is the recipe used to build the application.
- An **image** is the packaged application and its dependencies.
- A **container** is a running instance of an image.
- **Docker Compose** defines how many services run and how they connect.

The API and worker use the same application image but start with different commands:

```text
API:    uvicorn app.main:app
Worker: python -m app.worker
```

### Persistent volumes

PostgreSQL and Redis use named Docker volumes.

TheThis means database data can survive container recreation:

``````text
Container removed and recreated
              ↓
Named volume remains
              ↓
Stored database data is restored
```

---

## Database model

```mermaid
erDiagram
    ENTITIES ||--o{ STATEMENTS : contains
    ENTITIES ||--o{ REJECTED_ARTICLES : "filtered out"

    ENTITIES {
        int id PK
        text name
        text topic
        text anchor_text
        text_array aliases
        text_array search_terms
        text source_scope
        text_array official_domains
        date history_start
        date history_end
    }

    STATEMENTS {
        int id PK
        int entity_id FK
        text title
        text raw_text
        text source_name
        text source_url
        vector embedding
        timestamp published_at
        timestamp ingested_at
        float topic_relevance
    }

    REJECTED_ARTICLES {
        int id PK
        int entity_id FK
        text title
        text snippet
        text source_url
        timestamp published_at
        float relevance_score
        text reject_reason
    }
```

PostgreSQL stores both ordinary relational data and semantic vectors. pgvector provides vector types and distance operators without requiring a separate vector database.

---

## Project structure

```text
DriftWatch/
├── app/
│   ├── __init__.py
│   ├── db.py
│   ├── ingest.py
│   ├── main.py
│   ├── scoring.py
│   └── worker.py
├── migrations/
│   ├── 001_init.sql
│   ├── 002_harden_existing.sql
│   ├── 003_topic_drift.sql
│   ├── 004_historical_windows.sql
│   ├── 005_archive_retrieval.sql
│   ├── 006_drop_drift_scores.sql
│   ├── 007_drop_narrative_stage.sql
│   └── 008_rejected_articles.sql
├── tests/
│   ├── conftest.py
│   ├── test_api.py
│   ├── test_filter.py
│   ├── test_ingest.py
│   ├── test_scoring.py
│   └── test_worker.py
├── dashboard.html
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
├── requirements-dev.txt
└── README.md
```

### Important files

| File | Responsibility |
|---|---|
| `app/main.py` | FastAPI endpoints, validation, rate limiting and dashboard serving |
| `app/ingest.py` | Search, historical sampling, filtering and embedding generation |
| `app/scoring.py` | Baseline creation, per-article scores and monthly averages |
| `app/worker.py` | RQ worker and PostgreSQL persistence |
| `app/db.py` | PostgreSQL connection-pool configuration |
| `dashboard.html` | Complete browser dashboard |
| `docker-compose.yml` | Local service orchestration |
| `Dockerfile` | API and worker application image |
| `migrations/` | PostgreSQL schema history |

---

## Running DriftWatch locally

### Prerequisites

Install:

- [Docker Desktop](https://www.docker.com/products/docker-desktop/)
- [Git](https://git-scm.com/)
- A valid [SerpApi](https://serpapi.com/) API key

Docker Desktop includes Docker Compose.

### 1. Clone the repository

```bash
git clone https://github.com/faisalshariff123/DriftWatch.git
cd DriftWatch
```

### 2. Create the environment file

Create a file named `.env` in the project root:

```env
SERPAPI_KEY=replace_with_your_real_serpapi_key

LOG_LEVEL=INFO
TOPIC_RELEVANCE_THRESHOLD=0.35
BASELINE_STATEMENT_COUNT=5
SERPAPI_REQUEST_DELAY_SECONDS=0.35
DB_POOL_TIMEOUT=8
CORS_ORIGINS=*
```

Do not commit `.env` to GitHub.

For local Docker Compose, the PostgreSQL and Redis URLs are supplied directly by `docker-compose.yml`.

### 3. Build and start the application

```bash
docker compose up --build
```

Wait until the API reports that Uvicorn is running.

### 4. Open the dashboard

```text
http://localhost:8000
```

FastAPI documentation is available at:

```text
http://localhost:8000/docs
```

### 5. View logs

All services:

```bash
docker compose logs -f
```

API only:

```bash
docker compose logs -f api
```

Worker only:

```bash
docker compose logs -f worker
```

Database only:

```bash
docker compose logs -f db
```

Press `Ctrl+C` to stop following the logs.

### 6. Stop the application

If Compose is running in the foreground, press:

```text
Ctrl+C
```

Then run:

```bash
docker compose down
```

This removes the containers and network but preserves the named volumes.

To intentionally remove all local PostgreSQL and Redis data:

```bash
docker compose down -v
```

> Warning: `-v` permanently deletes the local Docker volume data.

---

## Running on another computer

Because the project is containerized, the same repository can run on Windows, macOS or Linux.

On another computer:

1. Install Docker Desktop and Git.
2. Clone the repository.
3. Create the `.env` file.
4. Add a valid SerpApi key.
5. Run `docker compose up --build`.
6. Open `http://localhost:8000`.

Docker automatically pulls images compatible with the computer’s platform when they are available.

---

## API endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/` | Serve the dashboard |
| `GET` | `/health` | Report PostgreSQL and Redis health |
| `GET` | `/entities` | List tracked entities |
| `POST` | `/entities` | Add a tracked entity |
| `DELETE` | `/entities/{entity_id}` | Delete one entity and its articles |
| `POST` | `/trigger-ingest/{entity_id}` | Start article ingestion |
| `GET` | `/drift/{entity_id}` | Return scored articles and monthly averages |
| `GET` | `/baseline/{entity_id}` | Return representative baseline evidence |
| `GET` | `/export/{entity_id}` | Export the timeline as CSV |
| `GET` | `/docs` | Open interactive FastAPI documentation |

### Example entity request

```json
{
  "name": "Netflix",
  "topic": "Advertising and ad-supported subscription strategy",
  "anchor_text": "Netflix's public position on advertising and offering an ad-supported subscription tier.",
  "aliases": [
    "Netflix Inc."
  ],
  "search_terms": [
    "Netflix no ads",
    "Netflix advertising",
    "Netflix ad-supported tier"
  ],
  "source_scope": "coverage",
  "official_domains": [],
  "history_start": "2020-01-01",
  "history_end": "2024-12-31"
}
```

---

## Health checks

Request:

```bash
curl http://localhost:8000/health
```

Healthy response:

```json
{
  "status": "ok",
  "database": "ok",
  "redis": "ok"
}
```

A degraded response identifies which dependency is unreachable.

Docker Compose also checks PostgreSQL and Redis readiness before starting dependent services.

---

## Configuration

| Variable | Default | Description |
|---|---:|---|
| `SERPAPI_KEY` | Required | SerpApi authentication key |
| `EMBEDDING_MODEL` | `all-MiniLM-L6-v2` | Sentence-transformer model |
| `TOPIC_RELEVANCE_THRESHOLD` | `0.35` | Minimum semantic relevance |
| `BASELINE_STATEMENT_COUNT` | `5` | Number of early statements in the frozen baseline |
| `SERPAPI_REQUEST_DELAY_SECONDS` | `0.35` | Delay between historical API calls |
| `DB_POOL_TIMEOUT` | `8` | Maximum database pool checkout wait |
| `LOG_LEVEL` | `INFO` | Application logging level |
| `CORS_ORIGINS` | `*` | Allowed browser origins |
| `DATABASE_URL` | Set by Compose | PostgreSQL connection URL |
| `REDIS_URL` | Set by Compose | Redis connection URL |

---

## Database migrations

On a brand-new PostgreSQL volume, SQL files in `migrations/` are executed automatically during database initialization.

Docker’s PostgreSQL initialization directory only runs when the database volume is first created. Adding a new migration does not automatically apply it to an existing volume.

Apply new migrations to an existing database by hand, from the folder that holds `docker-compose.yml`:

```bash
for f in migrations/006*.sql migrations/007*.sql migrations/008*.sql; do
  docker compose exec -T db psql -U driftwatch -d driftwatch < "$f"
done
```

For production deployments, migrations should be executed as a dedicated deployment step using a migration tool such as Alembic.

---

## Testing

Create a Python virtual environment:

### Windows PowerShell

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
pytest
```

### macOS or Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
pytest
```

The test suite covers ingestion, filtering, scoring, the subject endpoints and worker behavior.

GitHub Actions runs the tests on every push. The `main` branch is protected: changes go through a pull request, and the CI `test` job must pass before merging.

---

## Reliability and security decisions

DriftWatch includes several defensive measures:

- Pydantic request validation
- Parameterized SQL statements
- Bounded database connection waits
- PostgreSQL connection health checks
- Redis and database service health checks
- API rate limiting
- Duplicate-safe persistence
- Search timeout handling and retries
- Isolated historical-window failures
- Non-root application container user
- Environment-based secret configuration
- Configurable CORS policy
- CSV export using UTF-8 encoding

When using a transaction-mode database pooler such as PgBouncer, server-side prepared statements are disabled to prevent prepared-statement collisions across pooled backend connections.

---

## Engineering challenges

### Irrelevant search results

Search APIs can return articles that match a keyword but are unrelated to the selected subject.

DriftWatch combines:

1. Subject and alias matching
2. Optional domain validation
3. Semantic topic-relevance filtering

### Moving baseline contamination

A centroid calculated from every article changes whenever new data arrives. That makes historical change harder to observe.

DriftWatch uses a frozen baseline created from the earliest relevant statements.

### Large historical ranges

Requesting every possible article across several years produced slow searches and timeouts.

DriftWatch samples representative date windows, limits results per window, retries transient failures and skips individual failed periods.

### Inconsistent publication dates

News APIs may provide absolute dates, relative dates or no usable publication date.

The worker parses multiple formats and retains ingestion time as a fallback.

### Cloud database connectivity

Some direct managed PostgreSQL endpoints may be inaccessible from IPv4-only environments.

The application supports pooled PostgreSQL connection URLs and uses a bounded connection timeout so failures return quickly instead of making the API appear frozen.

---

## Accuracy evaluation

I tested whether a theme-based score can tell companies whose news story
changed from companies whose story stayed steady. A local LLM
(Qwen 3.5 9B, run in LM Studio) gives each article one theme, and the score
measures how much of the coverage moved between themes from the first year
to the last year, with a shuffle test for luck.

The method and my predictions were committed to git before the test
companies' data was fetched, and the pass mark was not changed afterwards.

| Test companies (unseen) | Predicted | Result |
|---|---|---|
| WeWork | changed | steady (wrong) |
| Coca-Cola | steady | steady (right) |
| Procter & Gamble | steady | steady (right) |

- The model's article labels agreed with reference labels on 50% of 90
  unseen articles (baseline 31%). The reference labels were drafted by a
  second, larger LLM (Claude), not hand-labelled by me, so this is
  model-vs-model agreement, not human accuracy.
- It caught a clear change of business focus (Meta: metaverse to AI), but it
  missed WeWork's financial collapse and flagged Costco because of one big
  news story. It measures news topics, not strategy itself.

Full method, numbers and failure analysis: [`DriftWatch/eval/results.md`](DriftWatch/eval/results.md).

---

## Current limitations

- The theme-shift score separated changed from steady companies only partly in testing (see Accuracy evaluation).
- Search engine archives are not exhaustive.
- Semantic distance measures language similarity, not factual truth.
- Relevance thresholds may require tuning for different topics.
- The quality of the early baseline depends on the earliest accepted evidence.
- Search and embedding work currently happen before persistence jobs are queued.
- Production use would require authentication and user isolation.
- Automatic production migration management is not yet implemented.

---

## Future improvements

- Queue the complete ingestion workflow and return a job ID immediately
- Add ingestion progress and cancellation
- Support multiple users and saved projects
- Add authentication and role-based access
- Introduce Alembic database migrations
- Add structured metrics, tracing and alerting
- Batch embedding generation in the worker
- Add topic-specific relevance calibration
- Build a labelled evaluation dataset
- Add approximate pgvector indexes for larger datasets
- Add direct official-statement and filing integrations
- Compare multiple organizations on the same timeline

---

## Example use cases

- Tracking a company’s position on advertising
- Monitoring changes in product-release promises
- Comparing early and current AI strategy
- Investigating changes in sustainability commitments
- Following policy or regulatory narratives
- Studying how public messaging evolves during a crisis

---

## Responsible use

DriftWatch should be used as an investigation and evidence-discovery tool.

A high drift score does not automatically mean that an organization lied or acted deceptively. Changes may result from:

- New leadership
- Market conditions
- Product delays
- Regulatory changes
- New evidence
- Different journalists or source types
- Changes in the tracked topic itself

Users should inspect the linked source evidence before drawing conclusions.

---

## License

See the [LICENSE](LICENSE) file for license information.

---

## Author

Developed by [Syed Rizwan Uddin](https://github.com/rizwanuddin)
& [Faisal Shariff](https://github.com/faisalshariff123).

---

## Acknowledgements

DriftWatch uses:

- [FastAPI](https://fastapi.tiangolo.com/)
- [PostgreSQL](https://www.postgresql.org/)
- [pgvector](https://github.com/pgvector/pgvector)
- [Sentence Transformers](https://www.sbert.net/)
- [Redis](https://redis.io/)
- [RQ](https://python-rq.org/)
- [Chart.js](https://www.chartjs.org/)
- [SerpApi](https://serpapi.com/)
- [Docker](https://www.docker.com/)