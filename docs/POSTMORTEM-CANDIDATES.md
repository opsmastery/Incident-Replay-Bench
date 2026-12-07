# Public postmortem candidates for incident packs

Status: draft shortlist, 2026-11-28. Links and one-line summaries only, written in our own words. No `truth.yaml` has been written for any of these; a pack built from one keeps `review: pending` until a human approves its truth (CLAUDE.md invariant 7).

## Where to find more

| Collection | Notes |
|---|---|
| [danluu/post-mortems](https://github.com/danluu/post-mortems) | The best-known link list, grouped by cause (config, hardware, time, database, ...). Still gets new entries; PRs merge slowly. |
| [icco/postmortems](https://github.com/icco/postmortems) / [postmortems.app](https://postmortems.app) | Builds on danluu's list with categories and times; JSON metadata per entry. Code is GPL-3.0: use the links, don't vendor the code. |
| [snakescott/awesome-tech-postmortems](https://github.com/snakescott/awesome-tech-postmortems) | Curated list of postmortems and incident-analysis reading; points to lorin/major-incidents too. |
| [BYU incident database](https://byu-se.github.io/idb/) | Structured summaries of well-known incidents (Cloudflare 2019, GitHub 2018, Kinesis 2020, GitLab 2017, ...). |
| The VOID (Verica Open Incident Database) | About 10,000 public incident reports with metadata; good for finding less famous incidents. Site ownership has changed over time, so check the current URL before relying on it. |
| [kubernetes-failure-stories](https://codeberg.org/hjacobs/kubernetes-failure-stories) (k8s.af) | Kubernetes-only; many are talks rather than written postmortems. |

## How candidates are scored

- **Detail** (1–5): timestamps, named metrics or log lines, the trigger, and contributing factors. Enough to synthesize telemetry that matches the story without inventing facts.
- **Fit** (1–5): can an agent find the cause from metrics, logs, traces and changes, with the bench's tools? Low when the cause lives only in someone's memory or in hardware we can't model.
- **Fame**: how likely a model has memorized the incident. A famous incident tests recall, not diagnosis. Packs record this in `manifest.novelty`, and the scorecard should report famous and obscure packs separately.

## Shortlist

| # | Incident | Source | Detail | Fit | Fame | Why it's interesting for the bench |
|---|---|---|---|---|---|---|
| 1 | AWS Kinesis, us-east-1, 2020-11-25 | [AWS summary](https://aws.amazon.com/message/11201/) | 4 | 5 | medium | A small capacity add is the trigger but not the cause (an OS thread limit is). Dependent services such as Cognito and CloudWatch look worst, so the loudest component isn't the root cause. |
| 2 | Datadog multi-region outage, 2023-03-08 | [summary](https://www.datadoghq.com/blog/2023-03-08-multiregion-infrastructure-connectivity-issue/), [platform deep dive](https://www.datadoghq.com/blog/engineering/2023-03-08-deep-dive-into-platform-level-impact/) | 5 | 4 | medium | An automatic OS security update, not a deploy, removed container network routes in every region at once. The change isn't in the usual deploy log, so the agent has to find it. |
| 3 | Cloudflare, 2025-11-18 | [Cloudflare blog](https://blog.cloudflare.com/18-november-2025-outage/) | 5 | 5 | high | A database permissions change doubled a generated config file, and the proxy crashed on it. The file was regenerated every few minutes, so errors came and went, and responders first suspected an attack. A built-in decoy. |
| 4 | Slack, 2021-01-04 | [Slack Engineering](https://slack.engineering/slacks-outage-on-january-4th-2021/) | 4 | 4 | medium | A first-workday traffic surge saturated a managed network gateway and packets were dropped. Autoscaling and degraded monitoring made it worse. Tests reasoning about saturation versus a bad change. |
| 5 | Reddit "Pi-Day", 2023-03-14 | r/RedditEng, "You Broke Reddit: The Pi-Day Outage" (find the canonical link before use) | 4 | 4 | medium | A Kubernetes upgrade removed a node label that a network component still selected on, and pod networking collapsed. The cause is a dependency nobody had written down. |
| 6 | Google Cloud Service Control, 2025-06-12 | [Service Health report](https://status.cloud.google.com/incidents/ow5i3PPK96RduMcb1SsW) | 4 | 4 | high | A policy data change hit a dormant code path added two weeks earlier and crashed a core service in every region. Restarts then overloaded one region. The changes include an old deploy and a new data change. |
| 7 | GitHub, 2018-10-21 | [GitHub blog](https://github.blog/2018-10-30-oct21-post-incident-analysis/) | 5 | 3 | high | A 43-second network partition led to an automatic database failover across regions, leaving writes in both regions that the other didn't have. Good for scoring proposed actions: failing back would have lost data. |
| 8 | AWS DynamoDB DNS, us-east-1, 2025-10-19/20 | [AWS summary](https://aws.amazon.com/message/101925/) | 5 | 3 | high | A race in DNS automation left an endpoint with no records. Three impact phases followed, with load balancer and EC2 effects. Rich, but big; a pack would cover only the first phase. |
| 9 | Roblox, 2021-10-28 to 31 | [Roblox postmortem](https://about.roblox.com/newsroom/2022/01/roblox-return-to-service-10-28-10-31-2021) | 5 | 3 | medium | A service-discovery cluster degraded after a feature upgrade, with misleading early signals (high CPU on one node). 73 hours long; a pack would cover the first hours of diagnosis. |
| 10 | Cloudflare WAF, 2019-07-02 | [Cloudflare blog](https://blog.cloudflare.com/details-of-the-cloudflare-outage-on-july-2-2019) | 5 | 4 | very high | A new firewall rule with a backtracking regex pinned CPU worldwide. A clean "deploy, then CPU, then 502s" story, but probably memorized. Better as a sanity check than a scored pack. |
| 11 | GitLab.com database, 2017-01-31 | [GitLab postmortem](https://about.gitlab.com/blog/postmortem-of-database-outage-of-january-31/) | 5 | 2 | very high | Spam load caused replication lag, and an operator then deleted data on the wrong server. The cause is a human action, so it fits the action-policy and forbidden-action rubric better than root-cause scoring. |
| 12 | Honeycomb incident reviews (several) | e.g. [Anatomy of a Cascading Failure](https://www.honeycomb.io/blog/anatomy-of-a-cascading-failure), [RDS clogs cache refresh crash loops](https://www.honeycomb.io/blog/postmortem-rds-clogs-cache-refresh-crash-loops) | ? | likely 5 | low | Written by an observability company, so likely rich in telemetry, and not famous. Not read yet; score after reading. |

## Suggested first picks

1. **Kinesis 2020** and **Datadog 2023**: detailed, the trigger isn't the cause, and only moderately famous.
2. **Cloudflare 2025**: comes with a decoy (suspected attack) and intermittent errors; recent, so useful for testing memorization against older models.
3. **One Honeycomb review**: the low-fame control, once read and scored.

Keep **Cloudflare 2019** and **GitLab 2017** as memorization checks. Score them, but report them apart from the main results.

## Rules when building a pack from one of these

- Cite the URL in `manifest.yaml` `source:` and set `review: pending`.
- Summarize facts in our own words. Never copy the postmortem's text, graphs or timelines verbatim.
- Telemetry is synthesized to match the published timeline. Where the postmortem is silent, leave the gap or mark the value as an assumption in the pack notes; never invent a cause.
- Titles and agent-visible fields must not name the cause (invariant 6). Company names in titles may also give the incident away; consider neutral titles and service names.
