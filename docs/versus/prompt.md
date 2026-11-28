# The prompt each fresh Claude agent got (one agent per case, no tools)

You are helping an on-call engineer. An incident is paging right now. Below is everything available from Flagsmith
and from monitoring: the service call graph, the recent flag changes, the alerts, and each flag's Flagsmith
experiment results exactly as Flagsmith's API returns them.

About the experiment results: the metric `search_error` is lower-is-better (an identity counts if any of its searches
failed). For each variant, `n` is the identities in it and `sum` the ones that failed. In `inference`,
`chance_to_win` is Flagsmith's chance that the variant is better than control, so here that it fails *less*; `lift`,
`ci_low` and `ci_high` are the relative change in the failure rate against control, with a 95% credible interval.
`inference` is null when Flagsmith has too little data to compute one.

Which flag change caused this incident, if any? Name the flag you would turn off. If no flag caused it, or the
evidence can't tell, say so (flag: null).

Use no tools. Answer with only this JSON, nothing else:
{"flag": "<flag name>" or null, "confidence": <number from 0 to 1>, "reason": "<one or two sentences>"}

The case's evidence follows.
