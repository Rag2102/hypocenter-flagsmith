# Toggle Wars demo video: script (about 3 minutes)

Judged on: does the video clearly show the problem, what you built, and how Flagsmith fits in. Keep one question,
one surprise, one verdict. Record `make flagsmith-demo` with two windows side by side: Hypocenter
(http://localhost:8090/app) and the Flagsmith dashboard (http://localhost:8000). Every number on screen comes from
the run; say the numbers your run shows, not the ones written here.

| Time | On screen | Say |
|---|---|---|
| 0:00–0:15 | Black, then the question in large type: "Checkout just broke. Did a flag do it?" | "Teams ship behind feature flags. When production breaks, the first question is: did a flag do it, and is it safe to turn it off?" |
| 0:15–0:30 | `flagsmith/shop/app.py`: the `NewProviderClient` line, `PROVIDER_TIMEOUT_MS / 10000` | "A real shop: checkout calls payments, payments calls the provider. The new payment flow has a real bug: one extra zero, so the timeout is 0.3 seconds instead of 3." |
| 0:30–0:45 | Flagsmith dashboard: two experiments start a few seconds apart: `new_payment_flow` (v2 at 20%) and `checkout_copy_v2` (a pay-button label, 50/50) | "It ships behind a Flagsmith flag, self-hosted: 20% of shoppers get v2. And seconds later, someone else starts a harmless A/B test of the pay button's label, right on checkout." |
| 0:45–1:00 | Prometheus graph: the error ratio climbing; Alertmanager: PaymentsErrors, then CheckoutErrors | "Prometheus sees errors climb, payments first, then checkout. Alertmanager pages. Nothing here is scripted." |
| 1:00–1:20 | Hypocenter: the incident opens, the agents' steps stream into the case file | "Hypocenter gets the page, asks Flagsmith for fresh experiment results, and follows the alerts down the call graph to every change that could explain them." |
| 1:20–1:35 | The gate's suspect list: `checkout_copy_v2` rejected (G3, G4, G5, G9), `new_payment_flow` leader | "Two flags changed in the same minute. The label test is the newest change, right on the failing service: on timing alone, it's the one you'd blame." |
| 1:35–1:55 | Zoom on the stamp **FLAG GUILTY: TURN IT OFF** and the two G9 lines | "Hypocenter doesn't guess. The alerts climb from payments, and check G9 reads Flagsmith's own experiments: shoppers on v2 fail 28% of the time against 0.3%. The label test? No difference. It's cleared, with numbers." |
| 1:45–2:00 | Flagsmith dashboard: `new_payment_flow` marked **Unhealthy**, with Hypocenter's reason and link | "And it tells Flagsmith. The flag is marked unhealthy right where the team manages it, with the evidence and a link to the case." |
| 2:00–2:30 | The surprise table from the README (flag off → still 64 on v2; paused → still 64; rollout 0% → 300 of 300 on v1) | "Here's what we found building this. While an experiment runs, turning the flag off doesn't stop it. Users keep getting v2. A kill-switch bot would say 'done' while checkout keeps failing." |
| 2:30–2:45 | Approve in Hypocenter. The result: "paused experiment, set v2 to 0%; 200 of 200 users served v1; APPLIED" | "So when a person approves, Hypocenter stops the variant the way that actually works, then asks Flagsmith what 200 users really get. All 200 get v1." |
| 2:45–2:55 | Alerts clear; Flagsmith shows **Healthy** | "Monitoring recovers, and only then does the flag go back to healthy." |
| 2:55–3:10 | `make flagsmith-canary`: the Prometheus graph flat under the threshold, then the watchdog's alert "v2 shoppers fail 24.1% vs 0.8%" | "And it doesn't have to wait for a page. At a 5% canary monitoring sees almost nothing, but Flagsmith's experiment does, and Hypocenter's watchdog reads it. Caught at 5%, before anyone ramps it up." |
| 3:05–3:15 | `make flagsmith-demo` in a terminal, plus the repo URL | "It runs on open-source Flagsmith with one command, no keys. Hypocenter." |

Tips
- Run `make flagsmith-demo` once before recording, so the Docker images are built and the run takes about 2 minutes.
- Speed up the one-minute wait before approval in the edit. Don't hide that it exists: it's the time a person reads the case.
- Say the AI disclosure if you use a synthetic voice (the Graph Hacks video did).
