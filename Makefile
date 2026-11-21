# For a judge: build, start, every test, then the product's own checks on scratch graphs (~2 min, Docker only):
#
#   make judge-check
#
# Break each safeguard on purpose, one at a time, on a scratch copy, and check a test notices (~2 min):
#
#   make mutants
#
# Check every number tagged in the README against the file that measured it (seconds, no database):
#
#   make claims
#
# Reproduce every RCAEval number in the README with one command:
#
#   make eval          # ~3.3 GB download the first time, then signals, Hypocenter, RCAEval's baselines, the comparison
#   make eval-quick    # data, signals and baselines already there: re-run Hypocenter and the comparison (~10 min)
#
# Everything runs in Docker. Results: data/rcaeval/*.json and docs/rcaeval-results.md.

APP     = docker compose run --rm app
SUITES  = --suites re2,re3 --systems ob,ss,tt
BASE    = docker run --rm -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -v "$(PWD)/data:/data" -v "$(PWD)/baselines:/b:ro" faultline-baselines

.PHONY: eval eval-quick data signals faultline baselines compare up test synthetic scale judge-check mutants live-run claims flagsmith-up flagsmith-demo flagsmith-canary flagsmith-down

eval: up data signals faultline baselines compare

eval-quick: up faultline compare

up:
	docker compose up -d --build

data:
	$(APP) python -m faultline.rcaeval $(SUITES) --download

signals:
	$(APP) python -W ignore -m faultline.rcaeval $(SUITES) --extract
	$(APP) python -W ignore -m faultline.rcaeval --suites re2,re3 --systems ob,tt --profile

faultline:
	$(APP) python -W ignore -m faultline.rcaeval $(SUITES) --signals metrics --json data/rcaeval/faultline_metrics.json
	$(APP) python -W ignore -m faultline.rcaeval $(SUITES) --signals all --json data/rcaeval/faultline_all.json

baselines:
	docker build -q -t faultline-baselines baselines
	$(BASE) python /b/run_baselines.py --methods baro,nsigma
	$(BASE) python /b/run_baselines.py --methods circa,pc_randomwalk --systems ob,ss

compare:
	@{ echo "# RCAEval: Hypocenter against RCAEval's baselines"; echo; \
	  echo 'Output of `make eval` (`python -m faultline.compare`): AC@1 / Avg@5. See the README, "Public data", for how each number was produced.'; echo; \
	  $(APP) python -m faultline.compare 2>/dev/null; } > docs/rcaeval-results.md
	@cat docs/rcaeval-results.md

test:
	$(APP) pytest -q

synthetic:
	$(APP) python -m faultline.eval --n 400 --seed 3

scale:
	$(APP) python -W ignore -m faultline.scale --services 3000

judge-check:
	bash scripts/judge-check.sh

claims:
	docker compose run --rm --no-deps -v "$(PWD)/README.md:/app/README.md:ro" -v "$(PWD)/docs:/app/docs:ro" app python -m faultline.claims

mutants:
	docker compose build -q app
	$(APP) python -m faultline.mutants

# --- Toggle Wars: Hypocenter + self-hosted Flagsmith ----------------------------------------------------------
FS_COMPOSE = docker compose -f flagsmith/docker-compose.flagsmith.yml -p hypo-flagsmith
LINKED     = docker compose -f docker-compose.yml -f flagsmith/docker-compose.link.yml

flagsmith-up:     ## self-hosted Flagsmith (open source, Experimentation on), bootstrapped and linked to Hypocenter
	$(FS_COMPOSE) up -d
	test -x flagsmith/.venv/bin/python || (python3 -m venv flagsmith/.venv && flagsmith/.venv/bin/pip -q install "flagsmith>=6.3.0")
	cd flagsmith && .venv/bin/python bootstrap.py
	$(LINKED) up -d --build
	bash scripts/wait-for.sh http://localhost:8090/api/health

SHOP = docker compose -f flagsmith/docker-compose.shop.yml -p hypo-shop

flagsmith-demo: flagsmith-up   ## the whole story, live: a real bug behind a flag, real alerts, verdict, approval, recovery
	docker exec faultline-app-1 python -c "from faultline import seed; seed.build('kestrel', force=True)"
	$(SHOP) up -d --build
	# fresh monitoring for every run: rule files are read at start, and Alertmanager's notification log would treat
	# this run's alerts as repeats of the last run's (repeat_interval) and never page
	$(SHOP) up -d --force-recreate prometheus alertmanager
	cd flagsmith && .venv/bin/python demo_incident.py

flagsmith-canary: flagsmith-up   ## a 5% canary: monitoring stays quiet, the guardrail watchdog catches it from Flagsmith
	docker exec faultline-app-1 python -c "from faultline import seed; seed.build('kestrel', force=True)"
	$(SHOP) up -d --build
	$(SHOP) up -d --force-recreate prometheus alertmanager
	cd flagsmith && .venv/bin/python demo_incident.py canary

flagsmith-down:
	$(SHOP) down
	$(LINKED) down
	$(FS_COMPOSE) down

INC ?= INC-302
live-run:   ## the four agents played by Claude on one incident; needs ANTHROPIC_API_KEY, spends tokens
	docker compose run --rm -e ANTHROPIC_API_KEY -e FAULTLINE_GRAPH_PREFIX=livecheck_ -v "$(PWD)/docs:/app/docs" app python -m faultline.live_run $(INC)
