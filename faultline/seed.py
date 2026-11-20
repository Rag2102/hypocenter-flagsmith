"""Synthetic companies. Everything here is invented; the same seed always builds the same graph.

Kestrel Pay is the main demo: 24 services, 6 teams, two weeks of deploys/config/flag changes,
alerts, eight resolved incidents (the agent's memory) and three open ones to investigate.
Harbor Freight Co is a small second tenant that exists to show isolation between graphs.
Online Boutique is real: 54 failures from the public RCAEval benchmark (see BOUTIQUE below).
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timezone
from pathlib import Path

from .db import Graph

# Fixed "now" so demos and tests are reproducible.
NOW = int(datetime(2026, 10, 17, 14, 0, tzinfo=timezone.utc).timestamp())
MIN = 60
HOUR = 3600
DAY = 86400

KESTREL = {
    "title": "Kestrel Pay",
    "teams": {
        "checkout": "Checkout",
        "payments": "Payments",
        "identity": "Identity",
        "discovery": "Discovery",
        "platform": "Platform",
        "data": "Data",
    },
    # handle, name, team, on_call
    "people": [
        ("priya", "Priya Raman", "checkout", True),
        ("tomas", "Tomás Ferreira", "checkout", False),
        ("ade", "Adebayo Okafor", "payments", True),
        ("lin", "Lin Zhao", "payments", False),
        ("marta", "Marta Kowalska", "payments", False),
        ("sam", "Sam Whitfield", "identity", True),
        ("noor", "Noor Haddad", "identity", False),
        ("kenji", "Kenji Sato", "discovery", True),
        ("elena", "Elena Rossi", "discovery", False),
        ("ravi", "Ravi Menon", "platform", True),
        ("jo", "Jo Ellison", "platform", False),
        ("fatima", "Fatima Zahra", "data", True),
        ("oscar", "Oscar Lund", "data", False),
    ],
    # name, team, kind, tier, internet_exposed
    "services": [
        ("web-frontend", "checkout", "service", 1, True),
        ("mobile-bff", "identity", "service", 1, True),
        ("api-gateway", "platform", "service", 1, True),
        ("checkout", "checkout", "service", 1, False),
        ("cart", "checkout", "service", 2, False),
        ("pricing", "checkout", "service", 2, False),
        ("payments", "payments", "service", 1, False),
        ("ledger", "payments", "service", 1, False),
        ("fraud-scoring", "payments", "service", 2, False),
        ("auth", "identity", "service", 1, False),
        ("users", "identity", "service", 1, False),
        ("notifications", "platform", "service", 3, False),
        ("search", "discovery", "service", 2, False),
        ("catalog", "discovery", "service", 2, False),
        ("inventory", "discovery", "service", 2, False),
        ("payments-db", "payments", "datastore", 1, False),
        ("ledger-db", "payments", "datastore", 1, False),
        ("users-db", "identity", "datastore", 1, False),
        ("session-redis", "identity", "datastore", 1, False),
        ("feature-store", "data", "datastore", 2, False),
        ("catalog-es", "discovery", "datastore", 2, False),
        ("events-kafka", "platform", "datastore", 2, False),
        ("stripe-api", "payments", "external", 1, False),
        ("sendgrid", "platform", "external", 3, False),
    ],
    "calls": [
        ("web-frontend", "api-gateway"), ("mobile-bff", "api-gateway"), ("mobile-bff", "auth"),
        ("api-gateway", "auth"), ("api-gateway", "checkout"), ("api-gateway", "cart"),
        ("api-gateway", "search"), ("api-gateway", "catalog"), ("api-gateway", "users"),
        ("checkout", "cart"), ("checkout", "payments"), ("checkout", "pricing"),
        ("checkout", "inventory"), ("checkout", "notifications"),
        ("cart", "pricing"), ("cart", "session-redis"),
        ("payments", "fraud-scoring"), ("payments", "ledger"), ("payments", "payments-db"),
        ("payments", "stripe-api"),
        ("fraud-scoring", "feature-store"),
        ("ledger", "ledger-db"), ("ledger", "events-kafka"),
        ("auth", "users"), ("auth", "session-redis"),
        ("users", "users-db"),
        ("search", "catalog-es"), ("catalog", "catalog-es"), ("catalog", "pricing"),
        ("inventory", "events-kafka"),
        ("notifications", "sendgrid"), ("notifications", "events-kafka"),
    ],
}

HARBOR = {
    "title": "Harbor Freight Co",
    "teams": {"ops": "Ops"},
    "people": [("dana", "Dana Brooks", "ops", True), ("li", "Li Wei", "ops", False)],
    "services": [
        ("tracking-web", "ops", "service", 1, True),
        ("shipments", "ops", "service", 1, False),
        ("shipments-db", "ops", "datastore", 1, False),
    ],
    "calls": [("tracking-web", "shipments"), ("shipments", "shipments-db")],
}


def _changes_kestrel(rng: random.Random) -> list[dict]:
    """Background noise: routine deploys on every service over two weeks, plus the planted causes."""
    people_by_team: dict[str, list[str]] = {}
    for handle, _, team, _ in KESTREL["people"]:
        people_by_team.setdefault(team, []).append(handle)
    team_of = {s[0]: s[1] for s in KESTREL["services"]}
    deployable = [s[0] for s in KESTREL["services"] if s[2] == "service"]
    out: list[dict] = []
    versions: dict[str, list[int]] = {s: [1, rng.randint(0, 9), 0] for s in deployable}
    # Keep the background release line below the planted releases so rollbacks name a real prior version.
    versions.update({"auth": [4, 1, 0], "cart": [3, 7, 0], "catalog": [5, 1, 0], "notifications": [2, 3, 0]})
    for i in range(70):
        svc = rng.choice(deployable)
        at = NOW - rng.randint(3 * HOUR, 14 * DAY)
        v = versions[svc]
        v[2] += 1
        out.append({
            "id": f"D-{1000 + i}", "kind": "deploy", "service": svc, "at": at,
            "author": rng.choice(people_by_team[team_of[svc]]),
            "summary": rng.choice([
                "dependency bumps", "logging tweaks", "refactor handlers", "add metrics",
                "copy changes", "retry tuning", "small bug fixes", "upgrade base image",
            ]),
            "version": f"{v[0]}.{v[1]}.{v[2]}", "risk": "low",
        })
    return out


# The commits behind Kestrel's planted deploys: one changes request-path code, the rest are docs, tests and
# chores, so "which commit in this deploy did it?" has a real answer.
PLANTED_COMMITS = {
    "D-5201": [
        ("validate tokens against the rotating JWKS cache", ["auth/jwt/validator.go", "auth/jwks/cache.go"], 300, 40),
        ("table tests for expired and rotated keys", ["auth/jwt/validator_test.go"], 120, 0),
        ("docs: JWKS rotation runbook", ["docs/jwks-rotation.md"], 30, 0),
    ],
    "D-5102": [
        ("move promo banner copy to the CMS", ["cart/web/banner.tmpl", "cart/cms/client.go"], 45, 30),
        ("bump CMS client to 2.3.1", ["go.mod", "go.sum"], 4, 4),
    ],
    "D-5103": [
        ("export ranking feature v7", ["catalog/ranking/export.py"], 140, 60),
        ("tests for v7 export", ["catalog/ranking/test_export.py"], 80, 0),
    ],
}


def kestrel_commits(changes: list[dict]) -> list[dict]:
    """1-3 commits behind every deploy, in the hour before it; the planted ones above, generic ones elsewhere."""
    import re as _re
    rng = random.Random(9)
    out = []
    for c in changes:
        if c["kind"] != "deploy":
            continue
        planted = PLANTED_COMMITS.get(c["id"])
        rows = planted or [(rng.choice(["refactor handler error paths", "add request metrics", "tidy logging",
                                        "dependency bumps", "fix flaky test", "copy changes"]),
                            [f"{c['service']}/{rng.choice(['handlers', 'api', 'internal', 'docs', 'tests'])}/"
                             f"{rng.choice(['main', 'routes', 'client', 'README'])}.{rng.choice(['go', 'py', 'md'])}"],
                            rng.randint(2, 120), rng.randint(0, 40)) for _ in range(rng.randint(1, 3))]
        for k, (msg, files, add, dele) in enumerate(rows):
            code = [f for f in files if not _re.search(r"(^|/)(docs?|tests?)/|_test\.|test_|\.md$|go\.(mod|sum)$", f)]
            import hashlib
            out.append({"change": c["id"], "service": c["service"], "sha": hashlib.sha1(f"{c['id']}/{k}".encode()).hexdigest()[:10],
                        "message": f"{c['service']}: {msg}", "files": files, "additions": add, "deletions": dele,
                        "code_lines": (add + dele) if code else 0, "author": c.get("author"),
                        "at": c["at"] - (len(rows) - k) * 9 * MIN})
    return out


def _planted_kestrel() -> tuple[list[dict], list[dict], list[dict]]:
    """Changes, alerts and incidents with known answers. Times are relative to NOW."""
    changes = [
        # INC-301 truth: a pool size change two hops below checkout.
        {"id": "C-5101", "kind": "config", "service": "payments-db", "at": NOW - 47 * MIN, "author": "lin",
         "summary": "payments-db: pgbouncer max_client_conn 400 -> 60 (cost cleanup)",
         "key": "pgbouncer.max_client_conn", "old": "400", "new": "60", "risk": "high"},
        # INC-301 red herrings: a deploy one hop away with no alerts, and one off the dependency path.
        {"id": "D-5102", "kind": "deploy", "service": "cart", "at": NOW - 52 * MIN, "author": "tomas",
         "summary": "cart: move promo banner copy to CMS", "version": "3.8.1", "risk": "low"},
        {"id": "D-5103", "kind": "deploy", "service": "catalog", "at": NOW - 41 * MIN, "author": "elena",
         "summary": "catalog: ranking feature export v7", "version": "5.2.0", "risk": "medium"},
        # INC-302 truth: auth deploy that changed token validation.
        {"id": "D-5201", "kind": "deploy", "service": "auth", "at": NOW - 26 * MIN, "author": "noor",
         "summary": "auth: switch JWT validation to rotating JWKS cache", "version": "4.2.0", "risk": "high"},
        # INC-302 weaker suspect on the path: a flag flip in users 50 minutes before.
        {"id": "F-5202", "kind": "flag", "service": "users", "at": NOW - 63 * MIN, "author": "sam",
         "summary": "users: enable profile-v2 read path for 10%", "key": "profile_v2_reads", "old": "off",
         "new": "10%", "risk": "medium"},
        # INC-303: nothing changed on search's dependency path; a deploy elsewhere is the only change.
        {"id": "D-5301", "kind": "deploy", "service": "notifications", "at": NOW - 18 * MIN, "author": "jo",
         "summary": "notifications: template cleanup", "version": "2.4.3", "risk": "low"},
    ]
    alerts = [
        {"id": "A-9001", "service": "checkout", "at": NOW - 38 * MIN, "severity": "page", "signal": "p99 latency 8.2s (SLO 1.5s)"},
        {"id": "A-9002", "service": "payments", "at": NOW - 41 * MIN, "severity": "page", "signal": "p99 latency 7.9s, 9% 5xx"},
        {"id": "A-9003", "service": "payments-db", "at": NOW - 44 * MIN, "severity": "warn", "signal": "client connections at limit (60/60), wait queue 340"},
        {"id": "A-9004", "service": "web-frontend", "at": NOW - 36 * MIN, "severity": "warn", "signal": "checkout conversion -31%"},
        {"id": "A-9101", "service": "auth", "at": NOW - 22 * MIN, "severity": "page", "signal": "401 rate 31% (baseline 2%)"},
        {"id": "A-9102", "service": "mobile-bff", "at": NOW - 20 * MIN, "severity": "page", "signal": "login failures 30%"},
        {"id": "A-9201", "service": "catalog-es", "at": NOW - 15 * MIN, "severity": "page", "signal": "cluster status RED, 2 of 6 shards unassigned"},
        {"id": "A-9202", "service": "search", "at": NOW - 13 * MIN, "severity": "page", "signal": "zero-result rate 64%"},
        # INC-305: k8s-node-4 degrades (disk pressure). catalog and users, which only share that node, fail together.
        {"id": "A-9301", "service": "catalog", "at": NOW - 186 * MIN, "severity": "page", "signal": "p99 latency 3.4s, pod restarts"},
        {"id": "A-9302", "service": "users", "at": NOW - 185 * MIN, "severity": "page", "signal": "p99 latency 2.9s, 7% 5xx"},
        {"id": "A-9303", "service": "api-gateway", "at": NOW - 183 * MIN, "severity": "page", "signal": "5xx 11% on /catalog and /me"},
        {"id": "A-9304", "service": "web-frontend", "at": NOW - 181 * MIN, "severity": "warn", "signal": "product and account pages failing"},
    ]
    incidents = [
        {"id": "INC-301", "title": "Checkout p99 latency 8s and 12% errors", "symptom": "checkout",
         "started": NOW - 38 * MIN, "status": "open", "severity": "SEV1"},
        {"id": "INC-302", "title": "30% of mobile logins failing", "symptom": "mobile-bff",
         "started": NOW - 20 * MIN, "status": "open", "severity": "SEV1"},
        {"id": "INC-303", "title": "Search returns empty results", "symptom": "search",
         "started": NOW - 13 * MIN, "status": "open", "severity": "SEV2"},
        # Opened separately by the Payments team: the same pool change is behind it and INC-301.
        {"id": "INC-304", "title": "Refund API timing out", "symptom": "payments",
         "started": NOW - 40 * MIN, "status": "open", "severity": "SEV2"},
        {"id": "INC-305", "title": "Product and account pages failing", "symptom": "web-frontend",
         "started": NOW - 181 * MIN, "status": "open", "severity": "SEV2"},
    ]
    return changes, alerts, incidents


def _history_kestrel() -> list[dict]:
    """Resolved incidents: the agent's long-term memory. Each names its root-cause change and the fix."""
    return [
        {"id": "INC-212", "title": "Payments timeouts during evening peak", "symptom": "payments",
         "days_ago": 61, "severity": "SEV1", "cause_service": "payments-db", "cause_kind": "config",
         "cause_summary": "payments-db: pgbouncer pool_size 120 -> 40", "cause_author": "marta",
         "fix": "revert_config", "fix_summary": "Reverted pool_size to 120; latency recovered in 4 min",
         "tried": [{"kind": "rollback", "target": "payments", "by": "lin", "firing": "payments, payments-db",
                    "summary": "Rolled back payments 3.4.1 to 3.4.0; latency did not move"}],
         "lesson": "Pool/connection limits on payments-db must be load-tested against peak; checkout feels it first."},
        {"id": "INC-188", "title": "Login 401 spike after auth release", "symptom": "auth",
         "days_ago": 94, "severity": "SEV1", "cause_service": "auth", "cause_kind": "deploy",
         "cause_summary": "auth 3.9.0: new token audience check", "cause_author": "noor",
         "fix": "rollback", "fix_summary": "Rolled back auth to 3.8.4",
         "lesson": "Token validation changes need a canary on mobile-bff traffic; mobile clients cache old tokens."},
        {"id": "INC-240", "title": "Search degraded, catalog-es yellow", "symptom": "search",
         "days_ago": 33, "severity": "SEV2", "cause_service": "catalog-es", "cause_kind": "infra",
         "cause_summary": "catalog-es: node lost to host failure, shards unassigned", "cause_author": None,
         "fix": "page_owner", "fix_summary": "Platform replaced the node; shards rebalanced",
         "lesson": "catalog-es has no automatic shard reallocation; page Discovery on-call and Platform."},
        {"id": "INC-197", "title": "Cart empty for some users", "symptom": "cart",
         "days_ago": 80, "severity": "SEV2", "cause_service": "session-redis", "cause_kind": "config",
         "cause_summary": "session-redis: maxmemory-policy changed to allkeys-lru", "cause_author": "ravi",
         "fix": "revert_config", "fix_summary": "Restored volatile-lru",
         "tried": [{"kind": "rollback", "target": "cart", "by": "priya", "firing": "cart, session-redis",
                    "summary": "Rolled back cart 2.8.0 to 2.7.6; carts still emptied"}],
         "lesson": "session-redis eviction policy is load-bearing for cart and auth."},
        {"id": "INC-221", "title": "Fraud checks timing out", "symptom": "payments",
         "days_ago": 47, "severity": "SEV2", "cause_service": "fraud-scoring", "cause_kind": "deploy",
         "cause_summary": "fraud-scoring 2.7.0: new model loaded synchronously", "cause_author": "ade",
         "fix": "rollback", "fix_summary": "Rolled back to 2.6.3",
         "lesson": "Model loads must be async; payments has a 2s budget for fraud-scoring."},
        {"id": "INC-230", "title": "Ledger lag, payouts delayed", "symptom": "ledger",
         "days_ago": 40, "severity": "SEV2", "cause_service": "events-kafka", "cause_kind": "config",
         "cause_summary": "events-kafka: retention cut to 2h", "cause_author": "jo",
         "fix": "revert_config", "fix_summary": "Retention restored to 72h",
         "lesson": "Kafka retention changes need a consumer-lag review from Payments."},
        {"id": "INC-251", "title": "Order emails delayed", "symptom": "notifications",
         "days_ago": 22, "severity": "SEV3", "cause_service": "sendgrid", "cause_kind": "external",
         "cause_summary": "SendGrid regional outage", "cause_author": None,
         "fix": "page_owner", "fix_summary": "Waited out the provider outage; queued emails flushed",
         "lesson": "Provider outages show up as no internal change on the path."},
        {"id": "INC-260", "title": "Checkout errors after pricing release", "symptom": "checkout",
         "days_ago": 15, "severity": "SEV2", "cause_service": "pricing", "cause_kind": "deploy",
         "cause_summary": "pricing 2.3.0: currency rounding change", "cause_author": "tomas",
         "fix": "rollback", "fix_summary": "Rolled back pricing to 2.2.9",
         "lesson": "Pricing changes reach checkout through two paths (direct and via cart)."},
    ]


RUNBOOKS_KESTREL = [
    {"id": "RB-1", "service": "payments-db", "title": "Connection pool exhausted", "when": "config",
     "steps": ["Check pgbouncer SHOW POOLS: cl_waiting > 0 means the pool is the bottleneck",
               "Revert the last pgbouncer change (max_client_conn / pool_size)",
               "Watch payments p99 recover within 5 minutes",
               "Open a ticket to load-test the new limit before re-applying"]},
    {"id": "RB-2", "service": "auth", "title": "Bad auth release", "when": "deploy",
     "steps": ["Compare 401 rate by client: mobile clients cache tokens longest",
               "Roll back auth to the previous release",
               "Confirm mobile-bff login success is back above 98%",
               "Re-release behind a canary on mobile-bff traffic"]},
    {"id": "RB-3", "service": "catalog-es", "title": "Cluster RED, shards unassigned", "when": "infra",
     "steps": ["GET _cluster/health and _cat/shards?h=index,shard,state,unassigned.reason",
               "If a node is gone, ask Platform to replace it",
               "Reroute unassigned shards once the node is back",
               "Search recovers when the cluster is green"]},
    {"id": "RB-4", "service": "session-redis", "title": "Sessions evicted", "when": "config",
     "steps": ["Check maxmemory-policy: it must be volatile-lru",
               "Restore the policy and watch evicted_keys",
               "Tell Checkout and Identity: carts and logins depend on it"]},
    {"id": "RB-5", "service": "events-kafka", "title": "Consumer lag after retention change", "when": "config",
     "steps": ["Check consumer lag for ledger and inventory groups",
               "Restore retention to 72h", "Ask Payments to replay from the last committed offset"]},
    {"id": "RB-6", "service": "pricing", "title": "Bad pricing release", "when": "deploy",
     "steps": ["Roll back pricing", "Check checkout and cart: pricing reaches checkout by two paths"]},
]


def _write_runbooks(g: Graph, runbooks: list[dict]) -> None:
    g.write("""
        UNWIND $rbs AS r
        MATCH (s:Service {name: r.service})
        CREATE (:Runbook {id: r.id, title: r.title, when: r.when, steps: r.steps})-[:FOR_SERVICE]->(s)""",
            {"rbs": runbooks})


def _write_org(g: Graph, spec: dict) -> None:
    g.write("CREATE (:Org {title: $title})", {"title": spec["title"]})
    g.write("UNWIND $teams AS t CREATE (:Team {id: t.id, name: t.name})",
            {"teams": [{"id": k, "name": v} for k, v in spec["teams"].items()]})
    g.write("""
        UNWIND $people AS p
        MATCH (t:Team {id: p.team})
        CREATE (:Person {handle: p.handle, name: p.name, on_call: p.on_call})-[:MEMBER_OF]->(t)""",
            {"people": [{"handle": h, "name": n, "team": t, "on_call": oc} for h, n, t, oc in spec["people"]]})
    g.write("""
        UNWIND $svcs AS s
        MATCH (t:Team {id: s.team})
        CREATE (:Service {name: s.name, kind: s.kind, tier: s.tier, internet_exposed: s.exposed})-[:OWNED_BY]->(t)""",
            {"svcs": [{"name": n, "team": t, "kind": k, "tier": tier, "exposed": e}
                      for n, t, k, tier, e in spec["services"]]})
    g.write("""
        UNWIND $calls AS c
        MATCH (a:Service {name: c[0]}), (b:Service {name: c[1]})
        CREATE (a)-[:CALLS]->(b)""", {"calls": [list(c) for c in spec["calls"]]})


# --- runtime: deployments, pods, nodes, zones, images, config ------------------------------------------------

KESTREL_NODES = [("k8s-node-1", "zone-a"), ("k8s-node-2", "zone-a"), ("k8s-node-3", "zone-b"),
                 ("k8s-node-4", "zone-b"), ("k8s-node-5", "zone-c"), ("k8s-node-6", "zone-c")]
# INC-305's planted fault: k8s-node-4 degrades, and the two services it hosts that sit in unrelated branches
# under the gateway fail together. Every other service keeps its pods off it.
NODE4_TENANTS = ("catalog", "users")


def kestrel_runtime() -> list[dict]:
    """Where every Kestrel service runs: tier-1 services get 3 replicas, the rest 2, spread over distinct nodes
    (the scheduler's anti-affinity), never on k8s-node-4 unless the service is one of NODE4_TENANTS."""
    rng = random.Random(5)
    others = [n for n, _ in KESTREL_NODES if n != "k8s-node-4"]
    taken: set[str] = set()       # NODE4_TENANTS share k8s-node-4 and nothing else
    out = []
    for name, team, kind, tier, _ in KESTREL["services"]:
        if kind == "external":
            continue
        reps = 3 if tier == 1 else 2
        if name in NODE4_TENANTS:
            rest = rng.sample([n for n in others if n not in taken], reps - 1)
            taken |= set(rest)
            nodes = ["k8s-node-4"] + rest
        else:
            nodes = rng.sample(others, reps)
        out.append({"service": name, "deployment": name, "replicas": reps, "image": f"registry.kestrel.dev/{name}",
                    "tag": "latest", "cpu_request": 0.25, "cpu_limit": 1.0 if tier == 1 else 0.5,
                    "mem_request_mi": 256.0, "mem_limit_mi": 1024.0 if kind == "datastore" else 512.0,
                    "env": [], "config_maps": [f"{team}-config"], "secrets": [], "ports": [8080], "probe": "httpGet",
                    "pods": [{"name": f"{name}-{rng.randrange(16**5):05x}-{i}", "node": n} for i, n in enumerate(nodes)]})
    return out


def _write_runtime(g: Graph, deployments: list[dict], source: str, nodes: list[tuple[str, str]] | None = None,
                   node_team: str | None = None) -> None:
    """(Service)-[:DEPLOYED_AS]->(Deployment)-[:RUNS_IMAGE]->(Image), its config ((Deployment)-[:READS {value}]->
    (ConfigKey), -[:USES_CONFIG]->(ConfigMap), -[:USES_SECRET]->(Secret)) and, where placement is known,
    (Deployment)-[:HAS_POD]->(Pod)-[:ON_NODE]->(Node)-[:IN_ZONE]->(Zone)."""
    present = {r["s"] for r in g.read("MATCH (s:Service) RETURN s.name AS s")}
    deps = [d for d in deployments if d["service"] in present]
    if not deps:
        return
    g.write("CREATE INDEX FOR (d:Deployment) ON (d.name)")
    g.write("CREATE INDEX FOR (n:Node) ON (n.name)")
    g.write("""
        UNWIND $deps AS d MATCH (s:Service {name: d.service})
        CREATE (s)-[:DEPLOYED_AS]->(x:Deployment {name: d.deployment, replicas: d.replicas, cpu_request: d.cpu_request,
               cpu_limit: d.cpu_limit, mem_request_mi: d.mem_request_mi, mem_limit_mi: d.mem_limit_mi, probe: d.probe,
               ports: d.ports, source: $src})
        MERGE (i:Image {id: d.image + ':' + d.tag}) ON CREATE SET i.repo = d.image, i.tag = d.tag
        CREATE (x)-[:RUNS_IMAGE]->(i)""", {"deps": deps, "src": source})
    env = [{"d": d["deployment"], "key": e["key"], "value": e["value"]} for d in deps for e in d["env"]]
    if env:
        g.write("""
            UNWIND $env AS e MATCH (x:Deployment {name: e.d})
            MERGE (k:ConfigKey {name: e.key})
            CREATE (x)-[:READS {value: e.value}]->(k)""", {"env": env})
    for rel, label, key in (("USES_CONFIG", "ConfigMap", "config_maps"), ("USES_SECRET", "Secret", "secrets")):
        rows = [{"d": d["deployment"], "n": n} for d in deps for n in d[key]]
        if rows:
            g.write(f"""
                UNWIND $rows AS r MATCH (x:Deployment {{name: r.d}})
                MERGE (c:{label} {{name: r.n}})
                CREATE (x)-[:{rel}]->(c)""", {"rows": rows})
    if nodes:
        g.write("""
            UNWIND $nodes AS n MERGE (z:Zone {name: n[1]})
            CREATE (:Node {name: n[0], zone: n[1]})-[:IN_ZONE]->(z)""", {"nodes": [list(n) for n in nodes]})
        if node_team:
            g.write("MATCH (n:Node), (t:Team {id: $t}) CREATE (n)-[:OWNED_BY]->(t)", {"t": node_team})
        pods = [{"d": d["deployment"], **p} for d in deps for p in d.get("pods") or []]
        g.write("""
            UNWIND $pods AS p MATCH (x:Deployment {name: p.d}), (n:Node {name: p.node})
            CREATE (x)-[:HAS_POD]->(:Pod {name: p.name})-[:ON_NODE]->(n)""", {"pods": pods})


# --- people's shifts, user journeys and SLOs --------------------------------------------------------------------

# Kestrel's journeys: what a customer does, the services it needs, and the SLO it is held to (availability over
# 30 days). Synthetic, like everything at Kestrel.
KESTREL_JOURNEYS = [
    ("checkout", 0.999, 42.0, ["web-frontend", "api-gateway", "checkout", "cart", "pricing", "inventory", "payments",
                               "payments-db", "fraud-scoring", "feature-store", "ledger", "ledger-db", "stripe-api"]),
    ("sign-in", 0.9995, 120.0, ["web-frontend", "mobile-bff", "api-gateway", "auth", "users", "users-db", "session-redis"]),
    ("search", 0.995, 310.0, ["web-frontend", "api-gateway", "search", "catalog", "catalog-es"]),
    ("account", 0.999, 55.0, ["web-frontend", "mobile-bff", "api-gateway", "users", "users-db"]),
    ("refunds", 0.999, 3.5, ["payments", "payments-db", "ledger", "ledger-db"]),
    ("order emails", 0.99, 40.0, ["checkout", "notifications", "events-kafka", "sendgrid"]),
]
SHIFT_WEEKS = 8


def _write_journeys(g: Graph, journeys: list[tuple]) -> None:
    g.write("""
        UNWIND $j AS j
        CREATE (x:Journey {name: j[0], slo: j[1], rps: j[2], source: 'synthetic'})
        WITH x, j UNWIND j[3] AS svc MATCH (s:Service {name: svc}) CREATE (x)-[:USES]->(s)""",
            {"j": [list(x) for x in journeys]})


def derive_journeys(g: Graph, min_rps: float = 0.05) -> int:
    """Journeys from the traces: every operation nothing else calls (a request entering the system) with real
    traffic is one, and it uses every service its calls reach. When a single entry operation fronts everything
    (Online Boutique's frontend), its direct downstream calls are the journeys instead. No SLO is invented."""
    roots = g.read("""
        MATCH (o:Operation) WHERE NOT ()-[:CALLS]->(o) AND o.rps >= $min
        OPTIONAL MATCH (s:Service {name: o.service})
        RETURN o.id AS id, o.service AS service, o.name AS name, o.rps AS rps, s.internet_exposed AS exposed
        ORDER BY o.rps DESC""", {"min": min_rps})
    out = []
    for r in roots:
        if r["exposed"]:
            # the internet-facing entry point names one catch-all operation: its own calls are the journeys
            out += g.read("""
                MATCH (:Operation {id: $id})-[c:CALLS]->(o:Operation) WHERE c.rps >= $min
                RETURN o.id AS id, o.service AS service, o.name AS name, c.rps AS rps ORDER BY c.rps DESC""",
                          {"id": r["id"], "min": min_rps})
        else:
            out.append(r)
    roots = out
    services = [x["s"] for x in g.read("MATCH (s:Service) RETURN s.name AS s")]
    for r in roots:
        # a client span names the service it calls ("hipstershop.CartService/GetCart"): that service, and what it
        # calls, are part of the journey even where the traces stop
        named = [x for x in services if x.replace("-", "").lower() in r["name"].replace("-", "").lower().split("/")[0]]
        g.write("""
            MATCH (o:Operation {id: $id})
            CREATE (j:Journey {name: $name, rps: $rps, slo: null, source: 'traces'})-[:STARTS_AT]->(o)
            WITH j, o
            OPTIONAL MATCH (o)-[:CALLS*1..8]->(d:Operation)
            WITH j, o, collect(DISTINCT d.service) AS below
            WITH j, below + [o.service] AS svcs
            UNWIND svcs AS svc MATCH (s:Service {name: svc}) MERGE (j)-[:USES]->(s)""",
                {"id": r["id"], "name": f"{r['service']}: {r['name']}"[:120], "rps": r["rps"]})
        if named:
            g.write("""
                MATCH (j:Journey {name: $name})
                UNWIND $named AS n MATCH (s:Service {name: n})
                MERGE (j)-[:USES]->(s)
                WITH j, s OPTIONAL MATCH (s)-[:CALLS*1..3]->(d:Service)
                WITH j, collect(DISTINCT d) AS ds
                UNWIND ds AS d MERGE (j)-[:USES]->(d)""", {"name": f"{r['service']}: {r['name']}"[:120], "named": named})
    return len(roots)


def _write_shifts(g: Graph) -> None:
    """Weekly on-call rotations for the last SHIFT_WEEKS weeks: each team's members take turns, ending with the
    person on call now. (:Person)-[:ON_SHIFT]->(:OnCallShift {from, to})-[:COVERS]->(:Team)."""
    week = 7 * DAY
    start_now = NOW - (NOW - int(datetime(2026, 10, 12, 9, 0, tzinfo=timezone.utc).timestamp())) % week
    rows = []
    for team in KESTREL["teams"]:
        people = [h for h, _, t, _ in KESTREL["people"] if t == team]
        now_on = next(h for h, _, t, oc in KESTREL["people"] if t == team and oc)
        order = [now_on] + [h for h in people if h != now_on]
        for k in range(SHIFT_WEEKS):
            rows.append({"team": team, "who": order[k % len(order)], "from": start_now - k * week,
                         "to": start_now - (k - 1) * week})
    g.write("""
        UNWIND $r AS r MATCH (p:Person {handle: r.who}), (t:Team {id: r.team})
        CREATE (p)-[:ON_SHIFT]->(:OnCallShift {from: r.from, to: r.to})-[:COVERS]->(t)""", {"r": rows})


def _link_config_changes(g: Graph) -> None:
    """A config change sets a key; every deployment that reads that key is exposed to it."""
    g.write("""
        MATCH (c:Change {kind: 'config'})-[:CHANGED]->(s:Service)-[:DEPLOYED_AS]->(d:Deployment)
        WHERE c.key IS NOT NULL
        MERGE (k:ConfigKey {name: c.key})
        MERGE (c)-[:SETS]->(k)
        MERGE (d)-[:READS]->(k)""")


def _write_changes(g: Graph, changes: list[dict]) -> None:
    g.write("""
        UNWIND $changes AS c
        MATCH (s:Service {name: c.service})
        OPTIONAL MATCH (p:Person {handle: c.author})
        CREATE (ch:Change {id: c.id, kind: c.kind, at: c.at, summary: c.summary, risk: c.risk,
                           version: c.version, key: c.key, old: c.old, new: c.new})-[:CHANGED]->(s)
        FOREACH (_ IN CASE WHEN p IS NULL THEN [] ELSE [1] END | CREATE (p)-[:MADE]->(ch))""",
            {"changes": [{**{"version": None, "key": None, "old": None, "new": None}, **c} for c in changes]})


def _write_experiments_kestrel(g: Graph) -> None:
    """INC-302's decoy: profile_v2_reads went to 10% of users (F-5202) 63 minutes before login broke, so its timing
    looks guilty. Its experiment says otherwise: users with the flag hit login errors at 2.0% (4 of 204) and users
    without it at 2.1% (39 of 1,840). Synthetic, like everything in Kestrel; the values are what a Bayesian
    beta-binomial model gives for those counts (lift +15%, 95% CI -64% to +145%, chance to beat control 45%), in the
    shape Flagsmith's results API returns. Gate check G9 reads it and clears the flag."""
    from .flagsmith import record_experiment
    record_experiment(g, exp_id="seed-profile-v2", key="profile_v2_reads", service="users", metric="login_error",
                      source="seed", name="profile_v2_reads 10% rollout", as_of=NOW - 5 * MIN,
                      hypothesis="The profile-v2 read path does not increase login errors.",
                      arm={"arm": "on", "verdict": "no_difference", "chance_to_win": 0.454, "lift": 0.147,
                           "ci_low": -0.641, "ci_high": 1.449, "control_n": 1840, "arm_n": 204,
                           "control_rate": 39 / 1840, "arm_rate": 4 / 204})


def _write_alerts(g: Graph, alerts: list[dict]) -> None:
    g.write("""
        UNWIND $alerts AS a
        MATCH (s:Service {name: a.service})
        CREATE (:Alert {id: a.id, at: a.at, severity: a.severity, signal: a.signal, strength: a.strength})-[:FIRED_ON]->(s)""",
            {"alerts": [{"strength": None, **a} for a in alerts]})


def _write_incidents(g: Graph, incidents: list[dict]) -> None:
    g.write("""
        UNWIND $incs AS i
        MATCH (s:Service {name: i.symptom})
        CREATE (:Incident {id: i.id, title: i.title, started: i.started, status: i.status,
                           severity: i.severity})-[:SYMPTOM_ON]->(s)""", {"incs": incidents})


# Who approved each past fix: the on-call or senior engineer of the team that owned the broken service.
# How long each past incident took to resolve, in minutes.
RESTORE_MIN = {"INC-212": 95, "INC-188": 40, "INC-240": 70, "INC-197": 55, "INC-221": 30, "INC-230": 120,
               "INC-251": 25, "INC-260": 45}
APPROVERS = {"INC-212": "marta", "INC-188": "sam", "INC-240": "kenji", "INC-197": "ravi", "INC-221": "ade",
             "INC-230": "lin", "INC-251": "jo", "INC-260": "priya"}


def _write_history(g: Graph, history: list[dict]) -> None:
    rows = []
    for h in history:
        started = h.get("started") or NOW - h["days_ago"] * DAY
        rows.append({**h, "started": started, "cause_id": f"H-{h['id']}",
                     "cause_at": h.get("cause_at") or started - 20 * MIN,
                     "resolved": started + RESTORE_MIN.get(h["id"], 50) * MIN,
                     "approver": h.get("approver") or APPROVERS.get(h["id"])})
    g.write("""
        UNWIND $rows AS h
        MATCH (sym:Service {name: h.symptom}), (cs:Service {name: h.cause_service})
        CREATE (i:Incident {id: h.id, title: h.title, started: h.started, resolved: h.resolved,
                            status: 'resolved', severity: h.severity})-[:SYMPTOM_ON]->(sym)
        CREATE (c:Change {id: h.cause_id, kind: h.cause_kind, at: h.cause_at, summary: h.cause_summary,
                          risk: 'high'})-[:CHANGED]->(cs)
        CREATE (i)-[:ROOT_CAUSE]->(c)
        CREATE (i)-[:RESOLVED_BY]->(a:Action {id: 'ACT-' + h.id, kind: h.fix, summary: h.fix_summary,
                                              status: 'executed', at: h.resolved, decided_at: h.resolved,
                                              decided_by: h.approver, verified: true,
                                              verification: h.id + ': all alerts cleared after the fix'})
        CREATE (a)-[:FOR]->(i), (a)-[:TARGETS]->(cs)
        CREATE (i)-[:TAUGHT]->(:Lesson {text: h.lesson, at: h.resolved})
        WITH h, c, a
        OPTIONAL MATCH (p:Person {handle: h.cause_author})
        FOREACH (_ IN CASE WHEN p IS NULL THEN [] ELSE [1] END | CREATE (p)-[:MADE]->(c))
        WITH h, a
        OPTIONAL MATCH (ap:Person {handle: h.approver})
        FOREACH (_ IN CASE WHEN ap IS NULL THEN [] ELSE [1] END | CREATE (ap)-[:APPROVED]->(a))""", {"rows": rows})
    # Fixes that were tried first and did not clear the alerts: the other half of the fix track record.
    tried = [{**t, "incident": h["id"], "at": h["started"] + 25 * MIN if h.get("started") else NOW - h["days_ago"] * DAY + 25 * MIN}
             for h in history for t in h.get("tried", [])]
    if tried:
        g.write("""
            UNWIND $tried AS t
            MATCH (i:Incident {id: t.incident}), (s:Service {name: t.target})
            CREATE (a:Action {id: 'ACT-' + t.incident + '-TRY', kind: t.kind, summary: t.summary, status: 'executed',
                              at: t.at, decided_at: t.at, decided_by: t.by, verified: false,
                              verification: t.incident + ': still firing: ' + t.firing})
            CREATE (a)-[:FOR]->(i), (a)-[:TARGETS]->(s)
            WITH a, t
            OPTIONAL MATCH (p:Person {handle: t.by})
            FOREACH (_ IN CASE WHEN p IS NULL THEN [] ELSE [1] END | CREATE (p)-[:APPROVED]->(a))""", {"tried": tried})


FULLTEXT = [("Lesson", "text"), ("Change", "summary"), ("Alert", "signal"), ("Incident", "title"), ("Message", "text")]
SIGNATURE_DIM = 18


def _write_indexes(g: Graph) -> None:
    for label, prop in FULLTEXT:
        g.write(f"CALL db.idx.fulltext.createNodeIndex('{label}', '{prop}')")
    g.write(f"CREATE VECTOR INDEX FOR (i:Incident) ON (i.signature) "
            f"OPTIONS {{dimension: {SIGNATURE_DIM}, similarityFunction: 'cosine'}}")
    for label, prop in [("Service", "name"), ("Change", "id"), ("Incident", "id"), ("Person", "handle"),
                        ("Team", "id"), ("Alert", "id"), ("Action", "id"), ("Episode", "id"), ("Message", "id")]:
        g.write(f"CREATE INDEX FOR (n:{label}) ON (n.{prop})")


# --- Online Boutique: real failures from the RCAEval benchmark -----------------------------------------

BOUTIQUE_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "boutique.json"

# The call graph, the alerts and every root cause come from RCAEval RE2-OB (see faultline/rcaeval.py,
# --fixture). Owners come from the project's real CODEOWNERS and who works on each service from its real commit
# history (faultline/owners.py, snapshot in fixtures/boutique_owners.json). The project has no on-call rota and no
# record of who approved the benchmark's fixes, so neither is invented: on-call is empty and approvals unknown.
BOUTIQUE_OWNERS = Path(__file__).resolve().parent / "fixtures" / "boutique_owners.json"
BOUTIQUE = {"title": "Online Boutique · RCAEval"}

# Online Boutique's traces miss calls into services that aren't instrumented on that path (adservice, shipping,
# and cart from frontend and checkout). Its release manifests name every dependency in the callers' *_ADDR
# environment variables (github.com/GoogleCloudPlatform/microservices-demo, release/kubernetes-manifests.yaml,
# Apache-2.0); v2 of the eval takes the union of the two.
BOUTIQUE_MANIFEST_EDGES = [
    ("frontend", "productcatalogservice"), ("frontend", "currencyservice"), ("frontend", "cartservice"),
    ("frontend", "recommendationservice"), ("frontend", "shippingservice"), ("frontend", "checkoutservice"),
    ("frontend", "adservice"), ("checkoutservice", "productcatalogservice"), ("checkoutservice", "shippingservice"),
    ("checkoutservice", "paymentservice"), ("checkoutservice", "emailservice"), ("checkoutservice", "currencyservice"),
    ("checkoutservice", "cartservice"), ("recommendationservice", "productcatalogservice"), ("cartservice", "redis"),
]


def boutique_people() -> dict:
    """Teams from CODEOWNERS, people and their commit counts per service from the git history."""
    snap = json.loads(BOUTIQUE_OWNERS.read_text())
    rule = snap["codeowners"][-1]["owners"] if snap["codeowners"] else []
    team = next((o.lstrip("@").split("/")[-1] for o in rule if "/" in o), "maintainers")
    by_name: dict[str, dict] = {}
    committed, bots = [], {}
    for svc, d in snap["dirs"].items():
        for p in snap["history"][d]["people"]:
            if p["bot"]:
                bots.setdefault(svc, {})[p["login"]] = p["commits"]
                continue
            # one person can appear under their login and under a bare name (commits not linked to an account)
            key = p["name"].strip().lower()
            cur = by_name.setdefault(key, {"handle": p["login"], "name": p["name"]})
            if cur["handle"] == cur["name"] and p["login"] != p["name"]:
                cur["handle"] = p["login"]
            committed.append({"key": key, "service": svc, "count": p["commits"], "last": p["last"]})
    rows: dict[tuple, dict] = {}
    for c in committed:
        k = (by_name[c["key"]]["handle"], c["service"])
        r = rows.setdefault(k, {"handle": k[0], "service": c["service"], "count": 0, "last": ""})
        r["count"] += c["count"]
        r["last"] = max(r["last"], c["last"])
    return {"team": team, "owners_rule": rule, "people": sorted({(v["handle"], v["name"]) for v in by_name.values()}),
            "committed": list(rows.values()), "bots": bots, "source": snap["source"], "fetched": snap["fetched"]}
OPEN_REP = 3   # repetition 3 of every case is open for the agents; repetitions 1 and 2 are solved history


def boutique_cases() -> dict:
    """The fixture with every case placed on the timeline: open cases 4 h apart over the last three days, solved
    ones 10 h apart before that, so no two cases' alerts overlap. Each case gets its incident and alert ids."""
    data = json.loads(BOUTIQUE_FIXTURE.read_text())
    rng = random.Random(11)
    open_, done = [c for c in data["cases"] if c["rep"] == OPEN_REP], [c for c in data["cases"] if c["rep"] != OPEN_REP]
    rng.shuffle(open_)
    rng.shuffle(done)
    for k, c in enumerate(open_):
        c.update(id=f"INC-{401 + k}", inject=NOW - 30 * MIN - k * 4 * HOUR, status="open")
    for k, c in enumerate(done):
        c.update(id=f"INC-{101 + k}", inject=NOW - 4 * DAY - k * 10 * HOUR, status="resolved")
    for c in open_ + done:
        n = c["id"].split("-")[1]
        for i, a in enumerate(c["alerts"]):
            a.update(id=f"A-{n}{i:02d}", at=c["inject"] + a["offset"])
            if a["z"] >= 1000:   # a flat baseline makes z astronomical; past 999 the number says nothing more
                a["signal"] = a["signal"].split(" z=")[0] + " z>999"
        front = [a["at"] for a in c["alerts"] if a["service"] == "frontend"]
        c["started"] = front[0] if front else (c["alerts"][0]["at"] if c["alerts"] else c["inject"])
    return {**data, "open": open_, "done": done}


def _boutique(g: Graph) -> None:
    data = boutique_cases()
    real = boutique_people()
    team = real["team"]
    names = sorted({s for e in data["edges"] for s in e} | {a["service"] for c in data["cases"] for a in c["alerts"]})
    spec = {**BOUTIQUE, "teams": {team: team}, "people": [],
            "services": [(n, team, "datastore" if n == "redis" else "service", 1, n == "frontend") for n in names],
            "calls": sorted({tuple(e) for e in data["edges"]} | {e for e in BOUTIQUE_MANIFEST_EDGES if e[0] in names and e[1] in names})}
    _write_org(g, spec)
    g.write("MATCH (o:Org) SET o.owners_source = $src, o.owners_fetched = $f, o.codeowners = $rule",
            {"src": real["source"], "f": real["fetched"], "rule": " ".join(real["owners_rule"])})
    g.write("UNWIND $people AS p CREATE (:Person {handle: p[0], name: p[1], on_call: false, source: 'git history'})",
            {"people": [list(p) for p in real["people"]]})
    g.write("""
        UNWIND $rows AS r
        MATCH (p:Person {handle: r.handle}), (s:Service {name: r.service})
        CREATE (p)-[:COMMITTED {count: r.count, last: r.last}]->(s)""", {"rows": real["committed"]})
    g.write("""
        UNWIND $bots AS b MATCH (s:Service {name: b.service})
        SET s.bot_commits = b.n, s.bots = b.names""",
            {"bots": [{"service": k, "n": sum(v.values()), "names": sorted(v)} for k, v in real["bots"].items()]})
    _rcaeval_incidents(g, data, "frontend", "Storefront degraded")
    _write_layers(g, data)


def _rcaeval_incidents(g: Graph, data: dict, entry: str, what: str) -> None:
    """Alerts, open incidents and solved history for a tenant built from RCAEval cases."""
    cases = data["open"] + data["done"]
    g.write("""
        UNWIND $alerts AS a
        MATCH (s:Service {name: a.service})
        CREATE (:Alert {id: a.id, at: a.at, severity: 'page', signal: a.signal, z: a.z, series: a.series,
                        offset: a.offset, sources: a.sources, strength: a.strength})-[:FIRED_ON]->(s)""",
            {"alerts": [{"sources": None, "series": None, "strength": None, **a} for c in cases for a in c["alerts"]]})

    def title(c):
        # Says only what on-call would see first. The metric that fired is left out: it can name the fault.
        return f"{what} · {len(c['alerts'])} services alerting"
    _write_incidents(g, [{"id": c["id"], "title": title(c), "symptom": entry, "started": c["started"],
                          "status": "open", "severity": "SEV2"} for c in data["open"]])
    history = []
    for c in data["done"]:
        rc, mine = c["root_cause"], [a for a in c["alerts"] if a["service"] == c["root_cause"]]
        after = sorted({a["service"] for a in c["alerts"] if a["service"] != rc})
        fault = c.get("fault_description") if c.get("suite") == "RE3" else f"{c['fault']} fault"
        history.append({
            "id": c["id"], "title": f"{title(c)} ({fault})", "symptom": entry, "started": c["started"],
            "severity": "SEV2", "cause_service": rc, "cause_kind": "infra", "cause_at": c["inject"],
            "cause_summary": f"{rc}: {fault} injected (RCAEval {c['case']})", "cause_author": None,
            "fix": "page_owner", "fix_summary": f"Fault removed from {rc}; metrics back to baseline",
            "approver": None,
            "lesson": (f"A {fault} on {rc} showed first as {mine[0]['signal']}" if mine else
                       f"A {fault} on {rc} raised no alert on {rc} itself") +
                      (f"; then {', '.join(after)} alerted." if after else ".")})
    _write_history(g, history)


def _write_layers(g: Graph, data: dict) -> None:
    """The operation graph from the traces, and per case the endpoint that slowed most and new error logs:
    (Service)-[:EXPOSES]->(Operation)-[:CALLS {rps, p50_ms, p99_ms, err}]->(Operation),
    (Alert)-[:ON_OPERATION {p90_before_ms, p90_after_ms, ratio}]->(Operation),
    (LogPattern)-[:LOGGED_BY]->(Service), (LogPattern)-[:SEEN_IN {count, before, first_at}]->(Incident)."""
    if data.get("ops"):
        g.write("CREATE INDEX FOR (o:Operation) ON (o.id)")
        g.write("""
            UNWIND $ops AS o MATCH (s:Service {name: o.service})
            CREATE (s)-[:EXPOSES]->(:Operation {id: o.service + ' ' + o.op, name: o.op, service: o.service,
                                                rps: o.rps, p50_ms: o.p50_ms, p99_ms: o.p99_ms, err: o.err, calls: o.calls})""",
                {"ops": data["ops"]})
        g.write("""
            UNWIND $edges AS e
            MATCH (a:Operation {id: e.from_service + ' ' + e.from_op}), (b:Operation {id: e.to_service + ' ' + e.to_op})
            CREATE (a)-[:CALLS {rps: e.rps, p50_ms: e.p50_ms, p99_ms: e.p99_ms, err: e.err, calls: e.calls}]->(b)""",
                {"edges": data["op_edges"]})
    hot, pats = [], []
    for c in data["open"] + data["done"]:
        for a in c["alerts"]:
            h = (c.get("hot_ops") or {}).get(a["service"])
            if h:
                hot.append({"alert": a["id"], "op": f"{a['service']} {h['op']}", **{k: h[k] for k in ("p90_before_ms", "p90_after_ms", "ratio")}})
        for k, pt in enumerate(c.get("patterns") or []):
            pats.append({"id": f"LP-{c['id'].split('-')[1]}-{k + 1}", "incident": c["id"], "service": pt["service"],
                         "template": pt["template"], "example": pt["example"], "new": pt["new"], "count": pt["after"],
                         "before": pt["before"], "first_at": c["inject"] + pt["offset"]})
    if hot:
        g.write("""
            UNWIND $hot AS h MATCH (a:Alert {id: h.alert}), (o:Operation {id: h.op})
            CREATE (a)-[:ON_OPERATION {p90_before_ms: h.p90_before_ms, p90_after_ms: h.p90_after_ms, ratio: h.ratio}]->(o)""",
                {"hot": hot})
    if pats:
        g.write("""
            UNWIND $p AS p MATCH (s:Service {name: p.service}), (i:Incident {id: p.incident})
            CREATE (l:LogPattern {id: p.id, template: p.template, example: p.example, new: p.new})-[:LOGGED_BY]->(s)
            CREATE (l)-[:SEEN_IN {count: p.count, before: p.before, first_at: p.first_at}]->(i)""", {"p": pats})


# --- Sock Shop and Train Ticket: every RE2 and RE3 case of each, from RCAEval ----------------------------------

RCAEVAL_TENANTS = {
    "sockshop": {"system": "ss", "fixture": "sockshop.json", "title": "Sock Shop · RCAEval", "what": "Shop degraded"},
    "trainticket": {"system": "tt", "fixture": "trainticket.json", "title": "Train Ticket · RCAEval", "what": "Booking degraded"},
}
FAULTS = ["cpu", "mem", "disk", "delay", "loss", "socket"]


def rcaeval_cases(tenant: str) -> dict:
    """A system's fixture placed on the timeline. Open for the agents: repetition 3 of every RE2 fault on three
    of the five services (rotating, as for Online Boutique) and repetition 3 of every RE3 code-level fault. Every
    other case is solved history."""
    cfg = RCAEVAL_TENANTS[tenant]
    data = json.loads((BOUTIQUE_FIXTURE.parent / cfg["fixture"]).read_text())
    svcs = sorted({c["root_cause"] for c in data["cases"] if c["suite"] == "RE2"})
    pick = {(svcs[(i + k) % len(svcs)], f) for i, f in enumerate(FAULTS) for k in range(3)}
    is_open = lambda c: c["rep"] == OPEN_REP and (c["suite"] == "RE3" or (c["root_cause"], c["fault"]) in pick)  # noqa: E731
    rng = random.Random(13)
    open_, done = [c for c in data["cases"] if is_open(c)], [c for c in data["cases"] if not is_open(c)]
    rng.shuffle(open_)
    rng.shuffle(done)
    for k, c in enumerate(open_):
        c.update(id=f"INC-{401 + k}", inject=NOW - 30 * MIN - k * 4 * HOUR, status="open")
    for k, c in enumerate(done):
        c.update(id=f"INC-{101 + k}", inject=NOW - 6 * DAY - k * 10 * HOUR, status="resolved")
    for c in open_ + done:
        n = c["id"].split("-")[1]
        for i, a in enumerate(c["alerts"]):
            a.update(id=f"A-{n}{i:02d}", at=c["inject"] + a["offset"])
            if a["z"] >= 1000:
                a["signal"] = a["signal"].split(" z=")[0] + " z>999"
        front = [a["at"] for a in c["alerts"] if a["service"] == data["entry"]]
        c["started"] = front[0] if front else (c["alerts"][0]["at"] if c["alerts"] else c["inject"])
    return {**data, "open": open_, "done": done}


def _rcaeval_tenant(g: Graph, tenant: str) -> None:
    cfg = RCAEVAL_TENANTS[tenant]
    data = rcaeval_cases(tenant)
    names = sorted({s for e in data["edges"] for s in e} | {a["service"] for c in data["cases"] for a in c["alerts"]}
                   | {data["entry"]})
    team = data["title"]
    stores = set(data["datastores"])
    spec = {"title": cfg["title"], "teams": {"owners": team}, "people": [],
            "services": [(n, "owners", "datastore" if n in stores else "service", 1, n == data["entry"]) for n in names],
            "calls": data["edges"]}
    _write_org(g, spec)
    g.write("MATCH (o:Org) SET o.source = $src, o.signals = $sig", {"src": data["source"], "sig": data["signals"]})
    _rcaeval_incidents(g, data, data["entry"], cfg["what"])
    _write_layers(g, data)


def build(tenant: str, *, force: bool = False) -> dict:
    g = Graph(tenant)
    if g.exists():
        if not force:
            return {"tenant": tenant, "built": False}
        g.drop()
    _write_indexes(g)
    if tenant == "kestrel":
        rng = random.Random(7)
        _write_org(g, KESTREL)
        changes, alerts, incidents = _planted_kestrel()
        every = _changes_kestrel(rng) + changes
        _write_changes(g, every)
        from . import delivery
        delivery.write_commits(g, kestrel_commits(every))
        _write_alerts(g, alerts)
        _write_incidents(g, incidents)
        _write_history(g, _history_kestrel())
        _write_runbooks(g, RUNBOOKS_KESTREL)
        _write_runtime(g, kestrel_runtime(), "synthetic", KESTREL_NODES, "platform")
        _link_config_changes(g)
        _write_journeys(g, KESTREL_JOURNEYS)
        _write_shifts(g)
        _write_experiments_kestrel(g)
        from . import chat
        chat.load_fixture(g)
        from .tools import store_signature
        for row in g.read("MATCH (i:Incident {status: 'resolved'}) RETURN i.id AS id"):
            store_signature(g, row["id"])
    elif tenant == "harbor":
        _write_org(g, HARBOR)
        _write_changes(g, [{"id": "D-1", "kind": "deploy", "service": "shipments", "at": NOW - 30 * MIN,
                            "author": "li", "summary": "shipments: new carrier adapter", "version": "1.4.0",
                            "risk": "medium"}])
        _write_alerts(g, [{"id": "A-1", "service": "shipments", "at": NOW - 25 * MIN, "severity": "page",
                           "signal": "5xx 18%"}])
        _write_incidents(g, [{"id": "INC-7", "title": "Tracking page errors", "symptom": "tracking-web",
                              "started": NOW - 24 * MIN, "status": "open", "severity": "SEV2"}])
    elif tenant == "boutique" or tenant in RCAEVAL_TENANTS:
        _boutique(g) if tenant == "boutique" else _rcaeval_tenant(g, tenant)
        from . import delivery, manifests
        _write_runtime(g, manifests.load(tenant), manifests.SOURCES[tenant])
        derive_journeys(g)
        if tenant == "boutique":
            delivery.write_boutique(g)
        # learn the silent-failure weights from this company's solved incidents (enabled only if they hold up in
        # cross-validation over that history)
        from . import learn
        learn.train(g, tenant)
        from .tools import store_signature
        for row in g.read("MATCH (i:Incident {status: 'resolved'}) RETURN i.id AS id"):
            store_signature(g, row["id"])
    else:
        raise ValueError(f"unknown tenant {tenant}")
    counts = g.read("MATCH (n) RETURN count(n) AS nodes")[0]["nodes"]
    edges = g.read("MATCH ()-[r]->() RETURN count(r) AS edges")[0]["edges"]
    return {"tenant": tenant, "built": True, "nodes": counts, "edges": edges}


TENANTS = {"kestrel": KESTREL["title"], "boutique": BOUTIQUE["title"], "harbor": HARBOR["title"],
           **{t: c["title"] for t, c in RCAEVAL_TENANTS.items()
              if (BOUTIQUE_FIXTURE.parent / c["fixture"]).exists()}}


def build_all(force: bool = False) -> list[dict]:
    return [build(t, force=force) for t in TENANTS]


if __name__ == "__main__":
    import sys
    for r in build_all(force="--force" in sys.argv):
        print(r)
