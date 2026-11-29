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
BASE    = docker run --rm -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -v "$(PWD)/data:/data" -v "$(PWD)/scripts/baselines:/b:ro" faultline-baselines

.PHONY: smoke ui-screens replay-film flagsmith-diagnostic eval eval-quick data signals faultline baselines compare up test synthetic scale judge-check mutants live-run claims flagsmith-up flagsmith-demo flagsmith-segment flagsmith-canary flagsmith-ramp flagsmith-drift flagsmith-down connect connect-up connect-down northwind northwind-cloud blame-eval record judge northwind-cloud-experiment record-flagsmith replay-site versus versus-score hooks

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
	docker build -q -t faultline-baselines scripts/baselines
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

# How often Hypocenter blames an innocent flag: simulated experiments, scored by Flagsmith's own stats.py (copied from
# the flagsmith/flagsmith image into data/, which git ignores). N=400 per cell, about 22,000 experiments.
N ?= 400
blame-eval:
	mkdir -p data/flagsmith-engine
	docker run --rm --entrypoint cat flagsmith/flagsmith:latest /app/experimentation/stats.py > data/flagsmith-engine/stats.py
	docker compose run --rm --no-deps -v "$(PWD)/docs:/app/docs" app python -m faultline.blame_eval --n $(N) | tee docs/blame-eval.txt

# A judge path with no Docker: record what the incident room reads after a real `make flagsmith-demo`, then serve it
# back with Python's standard library alone (scripts/judge.py). Approvals and changes are refused there.
record:
	# the shoppers stop first, so Flagsmith's numbers stay where the run left them
	-$(SHOP) stop shopper
	$(LINKED) run --rm --no-deps -v "$(PWD)/web/recorded:/app/web/recorded" app python -m faultline.record
	python3 scripts/record.py --commit $$(git rev-parse --short HEAD)
judge:
	python3 scripts/judge.py

# Real Flagsmith answers for the replay tests (tests/test_flagsmith_replay.py), keys removed: the self-hosted demo's
# Flagsmith (after make flagsmith-demo) and, when KEY_FILE exists, Flagsmith cloud's Northwind Search.
FS_EXPS ?= $$($(LINKED) exec -T app python -c "from faultline import flagsmith as f; print(','.join(str(e['id']) for e in f._rows(f._call('GET', '/api/v1/environments/'+f.cfg()['environment']+'/experiments/')[1])[:2]))")
CLOUD_EXPS ?= 1081,1082,1055
record-flagsmith:
	$(LINKED) run --rm --no-deps -v "$(PWD)/tests/fixtures:/app/tests/fixtures" app python -m faultline.record_flagsmith \
	  --name selfhosted --project "Kestrel Pay" --environment Production --flags new_payment_flow,checkout_copy_v2 --experiments $(FS_EXPS)
	test -f $(KEY_FILE) && set -a && . $(KEY_FILE) && set +a && docker compose run --rm --no-deps -e FLAGSMITH_API_KEY \
	  -e FLAGSMITH_URL=https://api.flagsmith.com -v "$(PWD)/tests/fixtures:/app/tests/fixtures" app python -m faultline.record_flagsmith \
	  --name cloud --project "Northwind Search" --environment prod --flags search_ranker,results_grid,search_v3 --experiments $(CLOUD_EXPS) \
	  || echo "no $(KEY_FILE): cloud not recorded"

# The recorded run as static files for GitHub Pages (Settings -> Pages -> main, /docs): <pages-url>/replay/
replay-site:
	python3 scripts/build_replay.py

# Hypocenter against a fresh Claude agent, blind, on the same 12 planted incidents (faultline/versus.py):
# versus builds the cases and Hypocenter's answers; Claude's answers (docs/versus/claude.json) come from a fresh agent
# per case given docs/versus/prompt.md and the case's evidence; versus-score writes docs/versus/results.md.
versus:
	docker compose run --rm -v "$(PWD)/data:/app/data" -v "$(PWD)/docs:/app/docs" app python -m faultline.versus build
versus-score:
	docker compose run --rm -v "$(PWD)/data:/app/data" -v "$(PWD)/docs:/app/docs" app python -m faultline.versus score

# The secrets guard: refuses a commit that would put a key or a credentials file in git (scripts/git-hooks/pre-commit)
hooks:
	ln -sf ../../scripts/git-hooks/pre-commit .git/hooks/pre-commit
	@echo "installed: every commit is checked for keys and credential files (scripts/git-hooks/pre-commit --all checks the repo)"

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
	$(LINKED) exec -T app python -c "from faultline import seed; seed.build('kestrel', force=True)"
	$(SHOP) up -d --build
	# fresh monitoring for every run: rule files are read at start, and Alertmanager's notification log would treat
	# this run's alerts as repeats of the last run's (repeat_interval) and never page
	$(SHOP) up -d --force-recreate prometheus alertmanager
	cd flagsmith && .venv/bin/python demo_incident.py $(if $(MANUAL),manual,)

flagsmith-canary: flagsmith-up   ## a 5% canary: monitoring stays quiet, the guardrail watchdog catches it from Flagsmith
	$(LINKED) exec -T app python -c "from faultline import seed; seed.build('kestrel', force=True)"
	$(SHOP) up -d --build
	$(SHOP) up -d --force-recreate prometheus alertmanager
	cd flagsmith && .venv/bin/python demo_incident.py canary $(if $(AUTOSTOP),autostop,)

flagsmith-diagnostic: flagsmith-up   ## a plain flag (no experiment) breaks checkout: a diagnostic split proves it, then the fix
	$(LINKED) exec -T app python -c "from faultline import seed; seed.build('kestrel', force=True)"
	$(SHOP) up -d --build
	$(SHOP) up -d --force-recreate prometheus alertmanager
	cd flagsmith && .venv/bin/python demo_diagnostic.py $(if $(MANUAL),manual,)

flagsmith-segment: flagsmith-up   ## one country breaks (v2's yen bug): Japan pages, the fix is a segment override for Japan only
	$(LINKED) exec -T app python -c "from faultline import seed; seed.build('kestrel', force=True)"
	V2_BUG=currency $(SHOP) up -d --build
	SEGMENT_RULES=segment-alerts.yml $(SHOP) up -d --force-recreate prometheus alertmanager
	cd flagsmith && .venv/bin/python demo_incident.py segment

flagsmith-ramp: flagsmith-up   ## a harmless flag's clean 5% canary, taken one step up to 20% once its guardrail is clean
	$(SHOP) up -d --build
	cd flagsmith && .venv/bin/python demo_incident.py ramp

flagsmith-drift: flagsmith-up   ## the kill switch that doesn't kill: a flag turned off mid-experiment, found by the drift audit
	$(SHOP) up -d --build
	cd flagsmith && .venv/bin/python demo_incident.py drift

flagsmith-down:
	$(SHOP) down
	$(LINKED) down
	$(FS_COMPOSE) down

# --- your own Flagsmith ----------------------------------------------------------------------------------------
#   make connect FLAGSMITH_URL=https://api.flagsmith.com FLAGSMITH_API_KEY=<organisation key> SERVICES=services.yml
#   optional: PUBLIC_URL=https://hypocenter.example.com (a webhook; else polling)  READ_ONLY=1  TENANT=name
#             SLACK_WEBHOOK=https://hooks.slack.com/... (verdicts and fixes posted to Slack, with a link to approve)
#             MCP_URL=... (Flagsmith's MCP server; the cloud's is used by default)
#             FLAGSMITH_PROJECT_NAME=...  FLAGSMITH_ENVIRONMENT_NAME=...  (when the key sees more than one)
SERVICES ?= services.yml
CONNECT   = docker compose -f docker-compose.yml -f docker-compose.connect.yml

connect:   ## link Hypocenter to your Flagsmith and your services; writes connect.env
	test -f $(SERVICES) || (echo "no $(SERVICES): cp config/services.example.yml services.yml and list your services" && exit 1)
	touch connect.env
	docker compose up -d falkordb
	docker compose build -q app
	docker compose run --rm -v "$(PWD)/$(SERVICES):/app/services.yml:ro" -v "$(PWD)/connect.env:/app/connect.env" \
	  -e FLAGSMITH_URL -e FLAGSMITH_API_KEY -e PUBLIC_URL -e MCP_URL -e READ_ONLY -e TENANT -e FLAGSMITH_PROJECT_NAME -e SLACK_WEBHOOK \
	  -e FLAGSMITH_ENVIRONMENT_NAME app python -m faultline.connect --services /app/services.yml --out /app/connect.env

connect-up:   ## Hypocenter with connect.env: http://localhost:8090. CODE_DIR=../your-repo for cleanup proposals
	CODE_DIR="$(CODE_DIR)" $(CONNECT) up -d --build
	bash scripts/wait-for.sh http://localhost:8090/api/health

connect-down:
	$(CONNECT) down

# Checks bring-your-own live: a second project Hypocenter has never seen, on the self-hosted Flagsmith (after
# flagsmith-up), connected with `make connect` and run through one incident. READ_ONLY=1 for the read-only path.
northwind:
	cd flagsmith && .venv/bin/python second_project.py setup
	$(MAKE) connect FLAGSMITH_API_KEY=$$(python3 -c 'import json; print(json.load(open("flagsmith/northwind.json.cache"))["admin_api_key"])') \
	  FLAGSMITH_URL=http://localhost:8000 MCP_URL=http://localhost:8001/mcp SERVICES=flagsmith/northwind.services.yml \
	  FLAGSMITH_PROJECT_NAME="Northwind Search" FLAGSMITH_ENVIRONMENT_NAME=prod READ_ONLY=$(READ_ONLY)
	$(MAKE) connect-up
	cd flagsmith && .venv/bin/python second_project.py run

# The same on Flagsmith cloud, in your own organisation: KEY_FILE holds FLAGSMITH_API_KEY=<organisation admin key>.
# It creates project "Northwind Search" there. READ_ONLY=1 for the read-only path.
KEY_FILE ?= $(HOME)/.hypocenter-cloud.env
CLOUD_PY = set -a && . $(KEY_FILE) && set +a && cd flagsmith && SSL_CERT_FILE=$$(.venv/bin/python -m certifi) \
  NORTHWIND_URL=https://api.flagsmith.com TENANT=my_northwind_cloud .venv/bin/python second_project.py
northwind-cloud:
	$(CLOUD_PY) setup
	set -a && . $(KEY_FILE) && set +a && $(MAKE) connect FLAGSMITH_URL=https://api.flagsmith.com \
	  SERVICES=flagsmith/northwind.services.yml FLAGSMITH_PROJECT_NAME="Northwind Search" FLAGSMITH_ENVIRONMENT_NAME=prod \
	  TENANT=northwind_cloud READ_ONLY=$(READ_ONLY)
	$(MAKE) connect-up
	$(CLOUD_PY) run

# The experiment incident on Flagsmith cloud: two flags as real experiments, simulated searchers through the SDK,
# Flagsmith's managed warehouse and engine, then the incident, approval and recovery (flagsmith/cloud_experiment.py).
northwind-cloud-experiment:
	set -a && . $(KEY_FILE) && set +a && cd flagsmith && SSL_CERT_FILE=$$(.venv/bin/python -m certifi) \
	  NORTHWIND_URL=https://api.flagsmith.com .venv/bin/python cloud_experiment.py setup
	set -a && . $(KEY_FILE) && set +a && $(MAKE) connect FLAGSMITH_URL=https://api.flagsmith.com \
	  SERVICES=flagsmith/northwind.services.yml FLAGSMITH_PROJECT_NAME="Northwind Search" FLAGSMITH_ENVIRONMENT_NAME=prod \
	  TENANT=northwind_exp_$$(date +%H%M)
	$(MAKE) connect-up
	set -a && . $(KEY_FILE) && set +a && cd flagsmith && SSL_CERT_FILE=$$(.venv/bin/python -m certifi) \
	  NORTHWIND_URL=https://api.flagsmith.com TENANT=$$(grep '^FLAGSMITH_TENANT=' ../connect.env | cut -d= -f2) \
	  .venv/bin/python cloud_experiment.py all

INC ?= INC-302
live-run:   ## the four agents played by Claude on one incident; needs ANTHROPIC_API_KEY, spends tokens
	docker compose run --rm -e ANTHROPIC_API_KEY -e FAULTLINE_GRAPH_PREFIX=livecheck_ -v "$(PWD)/docs:/app/docs" app python -m faultline.live_run $(INC)

# Browser smoke test (scripts/smoke.mjs) in Playwright's own image, against the running app: every page, the tour,
# Replay and Flags, with no script errors. The image is large the first time (~2 GB).
PW = mcr.microsoft.com/playwright:v1.50.0-noble
smoke:
	docker run --rm --network faultline_default -e APP=http://app:8090 -v "$(PWD)/scripts:/s:ro" $(PW) \
	  sh -c 'cd /tmp && npm i -s --no-audit --no-fund playwright-core@1.50.0 >/dev/null && cp /s/smoke.mjs . && node smoke.mjs'

# The README's screens of the UI (demo/ui-screens.mjs): run right after make flagsmith-demo, while its incident is live
ui-screens:
	docker run --rm --network faultline_default -e APP=http://app:8090 -v "$(PWD)/demo:/d:ro" -v "$(PWD)/docs/img:/out" $(PW) \
	  sh -c 'cd /tmp && npm i -s --no-audit --no-fund playwright-core@1.50.0 >/dev/null && cp /d/ui-screens.mjs . && node ui-screens.mjs /out'

# The README's GIF and the silent video of the recorded run (demo/replay-film.mjs, Replay's clean view, then ffmpeg)
replay-film:
	mkdir -p data/film docs/video
	docker run --rm --network faultline_default -e APP=http://app:8090 -v "$(PWD)/demo:/d:ro" -v "$(PWD)/data/film:/out" $(PW) \
	  sh -c 'cd /tmp && npm i -s --no-audit --no-fund playwright-core@1.50.0 >/dev/null && cp /d/replay-film.mjs . && node replay-film.mjs /out'
	ffmpeg -v error -y -ss 3.0 -i data/film/gif.webm -vf 'fps=8,scale=880:-1:flags=lanczos,palettegen=max_colors=128:stats_mode=diff' data/film/palette.png
	ffmpeg -v error -y -ss 3.0 -i data/film/gif.webm -i data/film/palette.png -lavfi 'fps=8,scale=880:-1:flags=lanczos [x]; [x][1:v] paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle' docs/img/replay.gif
	ffmpeg -v error -y -ss 7.3 -i data/film/full.webm -c:v libx264 -pix_fmt yuv420p -crf 26 -preset slow -movflags +faststart -an docs/video/replay-run.mp4
