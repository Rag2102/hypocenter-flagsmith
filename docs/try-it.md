# Try Hypocenter on your own Flagsmith in 10 minutes

You'll connect Hypocenter to a Flagsmith project of yours, then break something on purpose: turn a flag on and send
one alert. Hypocenter should name the flag, show its evidence, and wait for you to approve the fix.

It takes about 10 minutes, plus a few minutes for Docker to build the first time. It runs on your machine. Nothing is
sent anywhere but your own Flagsmith.

## What you need

- **Docker** (Docker Desktop is fine) and `make`, `git` and `curl`.
- **A Flagsmith project with at least one flag.** Flagsmith cloud (the free plan) or self-hosted both work; both
  were checked end to end on 26 Nov 2026.
  **Use a test project or a test environment**, not production. In the default mode an approved fix really turns the
  flag off.
- **An organisation API key.** In Flagsmith: *Organisation Settings → API Keys → Create API key*. It's only written
  to `connect.env` on your machine, which git ignores.

## 1. Describe your services (2 minutes)

Clone this repo and go into it, then:

```bash
cp config/services.example.yml services.yml
```

Edit `services.yml`. It's a few lines:
- `name:` your project's name;
- `services:` the services your flags live in;
- `calls:` who calls whom, like `web -> search-api`. Hypocenter traces failures down these;
- `flags:` which service reads each flag, like `search_v3: search-api`. You can skip this: Hypocenter also reads
  `service: <name>` in a flag's description or a `service:<name>` tag, and otherwise asks you once.

Two services and one call are enough to try it.

## 2. Connect (2 minutes)

For Flagsmith cloud:

```bash
make connect FLAGSMITH_URL=https://api.flagsmith.com FLAGSMITH_API_KEY=<your organisation API key>
```

For a self-hosted Flagsmith, use its API address instead, for example `FLAGSMITH_URL=http://localhost:8000`.

Want to be extra careful? Add `READ_ONLY=1`. Hypocenter then never writes to Flagsmith; it tells you what to change
and checks that you did.

It finds your project and environment (and asks if you have more than one), maps your flags, and prints a report:

```
  flags        3 found, 2 mapped to services
                 dark_mode      not mapped: add it under flags: in services.yml, or 'service: <name>' to its description
                 ranking_boost  → ranking  (tag)
                 search_v3      → search-api  (description)
  changes      polling the flags every 15 s (no public URL needed)
  alerts       point Alertmanager's webhook at <hypocenter>/api/my_northwind_search/alerts/alertmanager
```

Note the tenant name in the `alerts` line (`my_` and your project's name). The next steps use it.

## 3. Start it (1 minute)

```bash
make connect-up
```

Open http://localhost:8090. It opens on your project, showing what Hypocenter sees in your Flagsmith.

## 4. Break something (3 minutes)

Pick a mapped flag that's **off**. An incident opens when a service your **users see** pages: one marked `tier: 1`
or `exposed: true` in services.yml. So you'll send two alerts, the way a real failure climbs: one on the flag's
service, then one on the user-facing service that calls it. In a terminal, set them once:

```bash
TENANT=my_northwind_search   # from the connect report
SERVICE=search-api           # the flag's service
FRONT=web                    # the user-facing service that calls it (the same as SERVICE if that's user-facing)
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
alert() { curl -s -X POST http://localhost:8090/api/$TENANT/alerts/alertmanager -H 'content-type: application/json' \
  -d '{"status": "'$1'", "alerts": [{"status": "'$1'", "startsAt": "'$3'", "endsAt": "'${4:-0001-01-01T00:00:00Z}'",
       "labels": {"alertname": "HighErrorRate", "service": "'$2'", "severity": "critical"},
       "annotations": {"summary": "'$2' errors above 5% (a test)"}, "fingerprint": "try-it-'$2'"}]}'; echo; }
```

1. **Turn the flag on** in Flagsmith's dashboard, then wait 20 s. Hypocenter checks for flag changes every 15 s.
2. **Send the alerts**, the way Alertmanager would:

   ```bash
   S1=$(now); alert firing $SERVICE $S1
   sleep 5; S2=$(now); alert firing $FRONT $S2
   ```

   The second reply lists the incident under `opened`. A reply with `waiting` and no `opened` means that service
   isn't user-facing: the alert is kept, and joins the incident when a user-facing one pages.

3. **Open the incident** at http://localhost:8090. Hypocenter has already investigated:
   - **The stamp** says which flag it blames and how sure it is.
   - **The evidence gate** shows every check the verdict passed.
   - **The proposed fix** was tested on a copy of the graph before you saw it.
   - **"What the obvious fix would have done"** tries the naive move next to it.

   With no experiment on the flag, the verdict rests on timing and the call graph, and the case file says so.
4. **Approve the fix.** Hypocenter turns the flag off in Flagsmith, then samples 200 users to check what they're
   actually served. In read-only mode it tells you what to change instead, and sees it when you do.
5. **Send the recovery.** The same alerts, resolved:

   ```bash
   alert resolved $SERVICE $S1 $(now); alert resolved $FRONT $S2 $(now)
   ```

   The fix is marked **verified**: it landed, and the alerts cleared.

In read-write mode, Flagsmith now shows two more things:
- an *Unhealthy* then *Healthy* event in the flag's **Feature Health** tab;
- a red tag such as `INC-1001 · 26 Nov` on the flag, with what happened in its description.

## 5. Go further (optional)

- **Real alerts.** Add Hypocenter as a webhook receiver in Alertmanager. Your alerts need a `service` label:

  ```yaml
  receivers:
    - name: hypocenter
      webhook_configs:
        - url: http://<hypocenter-host>:8090/api/<tenant>/alerts/alertmanager
          send_resolved: true
  ```

- **Grafana alerting.** A webhook contact point sends the same shape as Alertmanager: point it at the same address.
- **Any other monitoring** (Datadog, New Relic, Sentry, PagerDuty, a script): post a little JSON to
  `/api/<tenant>/alerts`. One alert, or `{"alerts": [...]}`; a resolved one finds its firing one by `id`:

  ```bash
  curl -s -X POST http://<hypocenter-host>:8090/api/<tenant>/alerts -H 'content-type: application/json' \
    -d '{"id": "checkout-errors", "service": "checkout", "summary": "checkout errors 5% (SLO 1%)", "severity": "critical"}'
  curl -s -X POST http://<hypocenter-host>:8090/api/<tenant>/alerts -H 'content-type: application/json' \
    -d '{"id": "checkout-errors", "status": "resolved"}'
  ```

  In **Datadog**, add a webhook with this custom payload (put `service:<name>` in the monitor's tags):

  ```json
  {"id": "$ALERT_ID", "title": "$EVENT_TITLE", "status": "$ALERT_TRANSITION", "severity": "$ALERT_PRIORITY", "tags": "$TAGS"}
  ```

  `service` can be a field, a label, or a `service:<name>` tag. `Recovered`, `resolved`, `ok` and `closed` clear an
  alert; `critical`, `P1`, `P2`, `high` and `error` page; anything else is a warning.

- **Claude Code.** Ask about incidents, or start a guarded rollout, from Claude Code. Run this in the repo's folder:

  ```bash
  claude mcp add hypocenter -- docker compose --project-directory "$PWD" exec -T -e FAULTLINE_TENANT=<tenant> app python -m faultline.mcp_server
  ```

- **Experiments.** A flag with a running Flagsmith experiment adds Flagsmith's own numbers to the verdict: the users
  who got the variant against those who didn't. `guarded_rollout` (from Claude Code) starts one at 5%. On Flagsmith
  cloud, experiments need a warehouse connected to the environment.
- **Cleanup diffs.** `make connect-up CODE_DIR=../your-repo` lets Hypocenter propose the diff that deletes a broken
  variant's code after a verified fix.
- **Fix only the users who fail.** Send traits with your SDK calls (`traits={"country": "JP"}`) and label your alerts
  by the same thing (`country="JP"`). When every page is for one country, Hypocenter proposes turning the flag off for
  that country only, with a Flagsmith segment override, and shows who got the flag. Without the trait on your
  identities, the fix stays for everyone.
- **Check flags before they ship.** Copy `.github/workflows/flag-check.yml` and `scripts/flag_check.py` into your
  repository and set the secret `HYPOCENTER_URL`. Each pull request that touches a flag gets ship, review or hold,
  with the reasons, as a comment.

## 6. Clean up

```bash
make connect-down
```

Then delete `connect.env` if you like: it holds your API key. In Flagsmith, the Feature Health provider and any
`INC-…` tags Hypocenter added can be removed from the project's settings. In read-only mode it added nothing.

## Tell us how it went

A few lines help a lot:
1. Did `make connect` map your flags? Which ones did it miss?
2. Did the verdict name the flag you turned on?
3. How long did it take, from clone to verdict?
4. What was confusing, or broke?
