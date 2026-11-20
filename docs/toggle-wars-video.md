# Toggle Wars demo video: script (about 3 minutes)

Judged on: does the video clearly show the problem, what you built, and how Flagsmith fits in. Keep one question,
one surprise, one verdict. Record `make flagsmith-demo` with two windows side by side: Hypocenter
(http://localhost:8090/app) and the Flagsmith dashboard (http://localhost:8000). Every number on screen comes from
the run; say the numbers your run shows, not the ones written here.

| Time | On screen | Say |
|---|---|---|
| 0:00–0:15 | Black, then the question in large type: "Checkout just broke. Did a flag do it?" | "Teams ship behind feature flags. When production breaks, the first question is: did a flag do it, and is it safe to turn it off?" |
| 0:15–0:35 | Flagsmith dashboard: the `new_payment_flow` experiment, v2 at 20% | "Here's Flagsmith, self-hosted. We roll out a new payment flow to 20% of users as an experiment, and 800 shoppers check out through Flagsmith's own SDK." |
| 0:35–0:55 | Flagsmith experiment results: lift, credible interval, chance to beat control | "Flagsmith's engine already knows the answer: v2 users fail checkout far more often. But nobody's looking at an experiment page at 2 a.m. They're looking at a page." |
| 0:55–1:20 | Hypocenter: the alert arrives, the agents' steps stream into the case file | "Payments and checkout start paging. Hypocenter opens the incident and follows the alerts down the call graph to every change that could explain them." |
| 1:20–1:45 | Zoom on the stamp **FLAG GUILTY: TURN IT OFF** and G9 in the gate | "It blames the flag, and the proof isn't timing. It's check G9: Flagsmith's own experiment says the users who got v2 fail more than the ones who didn't. Nine of nine checks pass." |
| 1:45–2:00 | Flagsmith dashboard: `new_payment_flow` marked **Unhealthy**, with Hypocenter's reason and link | "And it tells Flagsmith. The flag is marked unhealthy right where the team manages it, with the evidence and a link to the case." |
| 2:00–2:30 | The surprise table from the README (flag off → still 64 on v2; paused → still 64; rollout 0% → 300 of 300 on v1) | "Here's what we found building this. While an experiment runs, turning the flag off doesn't stop it. Users keep getting v2. A kill-switch bot would say 'done' while checkout keeps failing." |
| 2:30–2:45 | Approve in Hypocenter. The result: "paused experiment, set v2 to 0%; 200 of 200 users served v1; APPLIED" | "So when a person approves, Hypocenter stops the variant the way that actually works, then asks Flagsmith what 200 users really get. All 200 get v1." |
| 2:45–2:55 | Alerts clear; Flagsmith shows **Healthy** | "Monitoring recovers, and only then does the flag go back to healthy." |
| 2:55–3:05 | The decoy: INC-302 stamp **DEPLOY GUILTY**, with "flag profile_v2_reads cleared by its experiment" | "And when a flag only looks guilty, its experiment clears it. No proof, no blame." |
| 3:05–3:15 | `make flagsmith-demo` in a terminal, plus the repo URL | "It runs on open-source Flagsmith with one command, no keys. Hypocenter." |

Tips
- Run `make flagsmith-demo` once before recording, so the Docker images are built and the run takes about 2 minutes.
- Speed up the one-minute wait before approval in the edit. Don't hide that it exists: it's the time a person reads the case.
- Say the AI disclosure if you use a synthetic voice (the Graph Hacks video did).
