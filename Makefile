.PHONY: run demo bench down logs test build ensure-env

ensure-env:
	@if [ ! -f .env ] && { [ -z "$$POSTGRES_PASSWORD" ] || [ -z "$$AEGIS_ADMIN_TOKEN" ]; }; then \
		node -e 'const fs=require("fs"),c=require("crypto");const pg=process.env.POSTGRES_PASSWORD||c.randomBytes(18).toString("hex");const tok=process.env.AEGIS_ADMIN_TOKEN||c.randomBytes(24).toString("hex");fs.writeFileSync(".env",`POSTGRES_PASSWORD=$${pg}\nAEGIS_ADMIN_TOKEN=$${tok}\nAEGIS_STRATEGY_PROFILE=$${process.env.AEGIS_STRATEGY_PROFILE||"phase3_adaptive"}\nPOSTGRES_HOST_PORT=$${process.env.POSTGRES_HOST_PORT||"5432"}\n`);console.log("[Makefile] Generated local .env with ephemeral random credentials.");'; \
	fi

run: ensure-env
	docker compose up --build -d --wait
	@echo ""
	@echo "Yubi AegisMM Stack Ready (strategy_profile=$${AEGIS_STRATEGY_PROFILE:-phase3_adaptive}):"
	@echo "  Mission Control UI : http://localhost:5173"
	@echo "  Invariant Gateway  : http://localhost:8090/api/health"
	@echo "  Quant Core API     : http://localhost:8001/health"
	@if [ "$(DEMO)" = "1" ]; then \
		echo "DEMO=1 requested; running headless smoke demo..."; \
		sh -c 'set -a; [ -f .env ] && . ./.env; set +a; node scripts/demo.mjs'; \
	fi

demo: ensure-env
	docker compose up --build -d --wait
	@status=0; \
	sh -c 'set -a; [ -f .env ] && . ./.env; set +a; node scripts/demo.mjs' || status=$$?; \
	docker compose down -v; \
	exit $$status

down:
	docker compose down -v

logs:
	docker compose logs -f

build:
	cd src/gateway && npm run build
	cd src/dashboard && npm run build

bench:
	cd src/gateway && npm run build
	node scripts/run_bench.mjs $(BENCH_ARGS)

test:
	cd src/gateway && ([ -d node_modules ] || npm ci) && npm run build
	cd src/quant-engine && if [ -x .venv/bin/mypy ]; then .venv/bin/mypy --strict app && .venv/bin/pytest -c pyproject.toml -v; elif [ -x .venv/Scripts/mypy.exe ]; then .venv/Scripts/mypy.exe --strict app && .venv/Scripts/pytest.exe -c pyproject.toml -v; else mypy --strict app && pytest -c pyproject.toml -v; fi
	cd src/gateway && npm test
