# Public pack candidates

Shortlist of public postmortems to turn into the first 10 public packs (IRB-501). Compiled Nov 28, 2026.

**Status: needs a human decision.** Someone needs to (1) pick the final 10 and (2) confirm we may build a pack from each source (see "Licensing"). Nothing in this list is ground truth. When a pack is built, its `truth.yaml` comes from the postmortem text only, and the pack starts at `review: pending`.

## How this list was checked

- Every URL was fetched on 2026-11-28, and the page title was matched to the incident. "HTTP 200" means the page loaded; the Reddit page blocks automated requests and was not verified.
- The **license** column records only what the page itself says. "None stated" means no license notice was found in the page, so default copyright applies (all rights reserved). It is not a legal opinion.
- The "Summary" column quotes or closely paraphrases the page's own description, never a summary from memory.

## Candidates

| # | Incident | Source | Checked | License as stated on page | Summary (from the page) |
| --- | --- | --- | --- | --- | --- |
| 1 | Cloudflare, Jul 2, 2019 | [blog.cloudflare.com](https://blog.cloudflare.com/details-of-the-cloudflare-outage-on-july-2-2019/) | HTTP 200 | None stated | Global outage; detailed write-up of the cause and timeline |
| 2 | GitHub, Oct 21–22, 2018 | [github.blog](https://github.blog/news-insights/company-news/oct21-post-incident-analysis/) | HTTP 200 | None stated | "In-depth analysis of the incident that impacted GitHub services on October 21 and 22" |
| 3 | AWS S3 us-east-1, Feb 28, 2017 | [aws.amazon.com](https://aws.amazon.com/message/41926/) | HTTP 200 | "All rights reserved" | Summary of the Amazon S3 service disruption in US-EAST-1 |
| 4 | GitLab.com database, Jan 31, 2017 | [about.gitlab.com](https://about.gitlab.com/blog/2017/02/10/postmortem-of-database-outage-of-january-31/) | HTTP 200 | "CC BY 4.0" appears on the page; **confirm it covers the blog post** | "Postmortem on the database outage of January 31 2017 with the lessons we learned" |
| 5 | Slack, Jan 4, 2021 | [slack.engineering](https://slack.engineering/slacks-outage-on-january-4th-2021/) | HTTP 200 | "All rights reserved" | Outage on the first working day of 2021 |
| 6 | Roblox, Oct 28–31, 2021 | [about.roblox.com](https://about.roblox.com/newsroom/2022/01/roblox-return-to-service-10-28-10-31-2021) | HTTP 200 | "All rights reserved" | Multi-day outage and return to service |
| 7 | Fastly, Jun 8, 2021 | [fastly.com](https://www.fastly.com/blog/summary-of-june-8-outage) | HTTP 200 | None stated | "Global outage due to an undiscovered software bug … triggered by a valid customer configuration change" |
| 8 | Cloudflare, Jun 21, 2022 | [blog.cloudflare.com](https://blog.cloudflare.com/cloudflare-outage-on-june-21-2022/) | HTTP 200 | None stated | "Outage that affected traffic in 19 of our data centers" |
| 9 | Datadog, Mar 8–9, 2023 | [datadoghq.com](https://www.datadoghq.com/blog/2023-03-08-multiregion-infrastructure-connectivity-issue/) | HTTP 200 | None stated | "Infrastructure connectivity issue that caused service degradation across multiple regions" |
| 10 | Cloudflare, Nov 18, 2025 | [blog.cloudflare.com](https://blog.cloudflare.com/18-november-2025-outage/) | HTTP 200 | None stated | "Triggered by a bug in generation logic for a Bot Management feature file" |
| 11 | Google Cloud, Jun 12, 2025 | [status.cloud.google.com](https://status.cloud.google.com/incidents/ow5i3PPK96RduMcb1SsW) | HTTP 200 | None stated | "Increased 503 errors in external API requests" across Google Cloud and Workspace |
| 12 | Reddit "Pi-day" outage, Mar 2023 | [reddit.com/r/RedditEng](https://www.reddit.com/r/RedditEng/comments/11xx5o0/you_broke_reddit_the_piday_outage/) | **Not verified** (site blocks automated fetch) | Unknown | Kubernetes-related outage; **check the page by hand** |

Where to find more candidates: [danluu/post-mortems](https://github.com/danluu/post-mortems), a curated list.

## Choosing the 10

Suggested criteria, in order:

1. **The postmortem names a cause, a trigger and a timeline.** Without these we can't write `truth.yaml` or `human_timeline` from the source alone.
2. **Variety of failure types**, so the set doesn't reward one trick. Across the list there are configuration changes, software bugs, network and database failover, capacity and human-operation errors, and OS-level updates.
3. **At least one Kubernetes-centered incident** (12, once verified), since the existing SRE benchmarks focus there and comparisons will be made.
4. **At least 3 that can be tagged `novel`** for the novelty breakdown (IRB-510).
5. **Licensing confirmed** (below).

Gap: none of these is a hybrid or legacy estate (PATROL, SCOM, SNMP). That's the open question in `SPEC.md` about whether v1 needs such packs.

## Imported five (decided 2026-12-01)

Five of the 10 public packs come from ITBench-Lite (Apache 2.0) instead of lab scenarios: real telemetry from a fault-injected OpenTelemetry Demo, already imported (IRB-505e, `docs/IMPORTERS-SPIKE.md`). They were chosen for a spread of failure types, a specific failure mode in the ground truth, a root cause the importer could attribute to a service without doubt, and few leak-scanner warnings:

| Pack | Failure type | Page | Leak warnings |
| --- | --- | --- | --- |
| `itbench-scenario-35` | Resource: JVM memory | RequestErrorRate on frontend | 0 |
| `itbench-scenario-16` | Configuration change on a deployment | RequestErrorRate on frontend-proxy | 2 (routine log lines) |
| `itbench-scenario-91` | Network partition | RequestErrorRate on fraud-detection | 0 |
| `itbench-scenario-34` | Data-store configuration | RequestErrorRate on frontend-proxy | 0 |
| `itbench-scenario-7` | Feature-flag change | RequestErrorRate on frontend-proxy | 0 |

Left out: scenarios whose ground truth gives no failure mode ("To be specified": 1, 20, 23) or only "chaos" (17, 18, 19, 25, 29); the flag cases attributed to `flagd` itself (4, 5, 12, 14, 15) and the questionable attributions (9, 18, 19); and Scenario-38, which the importer doesn't support.

Still needed for each: two-person review of `truth.yaml` (IRB-502), `human_timeline`, `red_herrings` (empty after import), and a `novelty` judgment. Packs stay on the lab machine, not in this repo. For the public release, either publish them separately or let users rebuild them with `bench pack import itbench`; to be decided before IRB-508.

## Licensing (human decision)

A pack built from a postmortem doesn't copy the post. It contains reconstructed telemetry (ADR 0004, proposed), an original `truth.yaml` that restates facts from the post, and a link to the source. Short quotes would appear only in `accepted_phrasings`, if at all. Whether that's acceptable for posts with no license or "all rights reserved" is a **legal call that a human must make**, for example by asking the companies or getting counsel's view. Until then:

- Prefer sources with an explicit permissive license (only #4 shows one, and its scope needs confirming).
- Don't copy postmortem text into a pack beyond short, attributed phrases.
- Record the decision for each pack in its manifest (`source:`) and in this file.
