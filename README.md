# Yubi Problem #3 — Adversarial Market-Making & Real-Time Compliance System

Production-grade polyglot fixed-income market-making architecture combining an **Avellaneda-Stoikov Python Quant Core**, a **Fail-Closed Node.js Invariant Gateway** backed by **ACID PostgreSQL row locks**, **Redis Streams / WebSocket low-latency messaging**, and a **React + Recharts Mission Control Dashboard**.

## Architecture Flow

```text
┌────────────────────────────────────┐    WebSocket / Redis Streams    ┌──────────────────────────────────────────┐
│  src/quant-engine (Python/FastAPI) │ ──────────────────────────────► │  src/gateway (Node.js / Strict TS)       │
│                                    │  Quotes, Books, Proposed Fills  │                                          │
│ • Fixed-Income L2 Order Book       │ ◄────────────────────────────── │ • Fail-Closed Invariants & Skew Guard    │
│ • Avellaneda-Stoikov Quoter        │   Rollback & Policy Feedback    │ • READ COMMITTED + SELECT FOR UPDATE     │
│ • Adversarial Predator Agent       │                                 │ • Async +100ms/+500ms/+1s Regret Ledger  │
│ • Shared Instrument Registry       │                                 │ • PostgreSQL Audit + Redis XAUTOCLAIM    │
└────────────────────────────────────┘                                 └────────────────────┬─────────────────────┘
                                                                                            │ WS + REST
                                                                       ┌────────────────────▼─────────────────────┐
                                                                       │  src/dashboard (React + Vite + Recharts) │
                                                                       └──────────────────────────────────────────┘
```

## Pinned Runtime & Container Versions

| Component | Exact Image / Version |
|---|---|
| PostgreSQL | `postgres:16.6-alpine` |
| Redis Streams | `redis:7.4.1-alpine` |
| Python Quant Core | `python:3.10.15-slim` (`requirements.lock`) |
| Node.js Invariant Gateway | `node:22.13.1-slim` (`package-lock.json`) |
| Dashboard Static Host | `nginx:1.27.3-alpine` |

## Single Execution Commands

```bash
# Option 1 (Full Multi-Container Stack: postgres, redis, quant-engine [phase3_adaptive], gateway, dashboard)
make run    # Auto-provisions ephemeral .env credentials if unset and boots in < 60s

# Option 2 (Automated Cold-Boot + Headless Seeded Demo + Clean Teardown)
make demo

# Option 3 (Standalone Single Container: Quant Core + Gateway/PGlite + Dashboard on port 8090)
docker build -t yubi-aegismm . && docker run --rm -p 8090:8090 yubi-aegismm
```

## Test Modes (`make test` / Vitest)

- **Primary Integration Mode (`AEGIS_TEST_INFRA=real`)**: Executes Gateway invariant, concurrency (`50`-connection `FOR UPDATE` race + `50`-connection concurrent duplicate `order_id`), clock-skew, and `XAUTOCLAIM` redelivery suites against live `postgres:16.6-alpine` and `redis:7.4.1-alpine`.
- **Secondary Fast Local Mode (default `PGlite` + `SimulatedRedisStream`)**: Runs without external daemons for rapid local iteration (`cd src/gateway && npm test`).

See [aegis.env](aegis.env), [instruments.json](instruments.json), [Makefile](Makefile), and [docker-compose.yml](docker-compose.yml).
