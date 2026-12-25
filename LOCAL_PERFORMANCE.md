# EMDC contest performance

## Follow-up on the 60-judge submission burst

Each run uses a local Gunicorn server with 0.1 CPU, 512 MiB and one worker.
Sixty authenticated judges each save, reload and then submit six sheets.
Sixty spectators each make three reads during submission. All 120 sessions
request published results at the end. See the [reproduction commands](README.md#local-contest-performance-check).

The original submission time at the 95th percentile was 11.65 seconds.
A fresh baseline before editing measured 10.34 seconds. Intermediate
two-thread versions measured 12.55 seconds with reusable individual lookups
and 13.27 seconds with one combined assignment read. An intermediate
single-thread trial with individual lookups took 9.85 seconds. Timing
varied even for sign-in, which these changes leave untouched.

The final version uses a fixed, parameterized PostgreSQL query for row
locks and another for each request's current roles and assignments. It
reduces the six-sheet submission path from eight database reads to five
in the authenticated API test, excluding session setup. It rechecks
contest status before commit. The ranking worker reuses its connection
during a burst and groups arriving submissions for one to three seconds
before recalculating. This can delay intermediate rankings by up to two
extra seconds. The grouping window excludes time spent computing ranks.

Times below are seconds. The last column measures elapsed time from
starting the mixed workload until the runner verified all stored scores,
totals and ranks, including the spectators' pauses. It is an upper bound
on when the rankings became available.

| Request threads | Run | Submit p95 | Slowest submit | Spectator read p95 | Through verification |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 1 | 6.37 | 6.78 | 6.18 | 9.51 |
| 2 | 2 | 12.53 | 12.72 | 10.22 | 17.61 |
| 2 | 3 | 12.43 | 13.44 | 11.20 | 17.60 |
| 1 | 1 | 8.86 | 9.16 | 8.85 | 11.61 |
| 1 | 2 | 9.56 | 10.34 | 9.85 | 13.01 |
| 1 | 3 | 8.83 | 9.25 | 8.53 | 12.50 |

All six runs verified 360 submissions, 2,880 score values, 60 team
totals, group and overall ranks, and publication and withdrawal of
results. None of the requests timed out. The one-thread median of the
three submission p95s was 8.86 seconds, 24% below the original run and
14% below the fresh baseline. Both comparisons change code and thread
count together. These are separate runs, not a pooled percentile.

The two-thread default had a median submission p95 of 12.43 seconds.
Only one of those three runs beat 11.65 seconds. CPU throttling occurred
in 611 of 612 active scheduling periods in one two-thread sample. Sign-in
p95 also varied from 13.56 to 17.97 seconds across those runs.

### Sensitivity to database waits

Two additional trials used the same workload and `--query-delay-ms 5`.
This adds a hypothetical five-millisecond wait per Django cursor execution
on the server. A separate check confirmed one wait per query both before
and after reconnecting. Times are seconds.

| Request threads | Submit p95 | Slowest submit | Spectator read p95 | Through verification |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 8.10 | 8.82 | 8.87 | 11.72 |
| 2 | 11.95 | 12.96 | 12.34 | 17.00 |

Both trials passed the same checks for 360 submissions, totals, rankings
and results visibility. Each setting was tested once with the extra wait.
Variation between runs can outweigh the added delay. The five milliseconds
is an assumption, not a measured Render latency.

Keep two threads by default while comparing configurations. With one
synchronous worker, a slow database call can hold up every other request.
These trials use loopback and a warm process. They cannot predict the
impact of network latency to the hosted database or establish capacity
on Render. Before changing the default, repeat the comparison with
representative database latency and include slow requests in the mix.

## Multi-team scoring and draft saves

The new frontend needs both `/api/judge/groupSheets/` and
`/api/scoreSheet/saveBatch/` on the backend. The old individual routes
remain available. When releasing these changes, update the backend first.

### Local request comparison

One authenticated judge used one group of synthetic presentation sheets in
an isolated PostgreSQL database. The table shows requests, database queries
including session checks, and uncompressed response body bytes. Each pair
uses the same teams and values. The old request pattern below uses the
improved individual sheet reader, which already saves two queries per team.

| Action | Teams | Requests before → after | Queries before → after | Response bytes before → after |
| --- | ---: | ---: | ---: | ---: |
| Open | 6 | 9 → 1 | 48 → 9 | 13,202 → 1,315 |
| Save drafts | 6 | 6 → 1 | 78 → 15 | 4,092 → 43 |
| Open | 30 | 33 → 1 | 168 → 9 | 65,001 → 6,327 |
| Save drafts | 30 | 30 → 5 | 390 → 75 | 20,481 → 236 |

These measurements use Django's in-process test client. The comparison
checked team names, sheet IDs, submission status, eight scores and comments.
It also checked saved values in storage and confirmed the drafts stayed
unsubmitted. Separate Edge checks with simulated responses covered retry,
missing teams, optional comments, clearing a score and restoring an edit
made while a save was in progress.

### Concurrent judge rehearsal

Each row is one local HTTP run on a warm server with 512 MiB of memory.
The test client and PostgreSQL ran in separate containers. Each time is
the 95th percentile in seconds for that phase. Judges signed in together,
opened their dashboards, opened one group each, saved six drafts and
reloaded them. Spectators joined during final submissions. Everyone then
requested the published results at once.

| CPU | Judges | Spectators | Sign in | Dashboard | Open group | Save six | Reload | Submit six | Published results | Sheets verified |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.1 | 30 | 90 | 3.40 | 3.00 | 2.19 | 2.49 | 2.38 | 4.95 | 5.17 | 180/180 |
| 0.1 | 60 | 60 | 6.58 | 8.28 | 5.18 | 4.47 | 3.89 | 11.65 | 10.35 | 360/360 |
| 0.5 | 60 | 60 | 0.81 | 0.86 | 0.66 | 0.70 | 0.60 | 0.96 | 0.75 | 360/360 |
| 0.5 | 150 | 150 | 2.27 | 3.23 | 2.23 | 2.34 | 2.22 | 3.41 | 3.21 | 900/900 |

The draft checks verified a zero, a blank, a unique comment and the
unsubmitted status of each sheet. After submission the runner checked all
eight scores per sheet, totals, group and overall ranks, publication and
withdrawal. To repeat, use the [local performance commands](README.md#local-contest-performance-check)
with `--group-drafts`. These runs exclude browser rendering, cold starts,
internet latency and the hosted database. Compare CPU limits within the
same workload. The timings do not establish capacity on Render.

## Hosted staging follow-up

The separate [free Render test deployment](https://dashboard.render.com/web/srv-dcito3gu01pc73ah2590)
at [ebbc334](https://github.com/EMDC-Spring-2026-Project/backend/commit/ebbc334b7005abbdf328af407226c5ba6227653f)
completed a 30-judge, 90-spectator HTTPS rehearsal. All 180 sheets, 1,440
values and 30 totals and ranks matched. The slowest six-sheet submission
took 12.09 seconds. All 120 judges signed in during a separate login-only
run in up to 13.02 seconds. The test used a warm staging server and a fresh
free Render Postgres database. The web service was then suspended.
This rehearsal predates the local tuning below. The tuned version has not
been deployed or tested on Render.

## Local simulation

At the free plan's CPU and memory limits, 120 judges signed in successfully
in separate login-only tests. The mixed tests paired 30 judges with 90
spectators and 60 judges with 60 spectators. A larger run with 150 judges used more CPU.
The live site's capacity and the cause of the reported outage remain unverified.

## Free plan check

On December 18 the Render dashboard identified `b36342d` as the live backend,
with 0.1 CPU, 512 MB of RAM and automatic deployment disabled. The application
log showed Django's development server. No production load test was run.
The live team list recalculates and writes rankings on a read, so sending
concurrent requests there could affect existing contest data.

For this comparison the app alone had the above CPU and memory limits.
The HTTP client and PostgreSQL ran separately on a local private network.
These are warm-server simulations. They do not include the actual host's
startup, shared CPU behavior, database latency or network conditions.

### December contest rehearsal

These runs replay Shashank's December workload with the updated local
frontend's API requests. The source was the uncommitted EMDC checkout
based on backend `a35545f`. The test runner uses loopback only. It verifies
the web container's limits and uses one Gunicorn worker, two threads,
a dedicated PostgreSQL 16 container and a separate HTTP client per run.
The Free, Starter and Standard CPU/RAM limits were 0.1/512 MiB,
0.5/512 MiB and 1/2 GiB respectively. The local machine had 16 logical CPUs available to Docker. Some scenarios
overlapped in independent containers, so host contention can affect timings.
The initial free setup refused a connection during startup. The runner
now waits for Gunicorn before timing. Timed requests have a 30-second
timeout with no retries, matching the report. The website's own timeouts
can differ. Cold starts, browser rendering, hosted database delays and
venue Wi-Fi are outside these measurements.

Each contest has 10 groups, 60 teams, 50 judges and 300 sheets. Each
group has a presentation, journal, machine design, run penalties and
general penalties judge. Each judge signs in, loads their dashboard,
opens and submits each of six sheets individually, and reloads the
dashboard after each save. Successful scoring runs compare stored
fields with the seeded payloads and check totals and both sets of ranks
against independently sorted expectations. The results tests separately
seed a complete contest, verify each published response including awards,
and check that withdrawing the results hides the teams.

#### Scoring

The stress test pauses 0.05–0.15 seconds before opening and submitting.
At 90 seconds judges stop starting new sheets. The elapsed time includes
finishing sheets already started. The realistic run pauses 10–30 seconds
before each open and submit. Meanwhile 200 viewers start at random within
30 seconds and check for results every 21–39 seconds after each reply.
The realistic run allows judges up to 600 seconds to start new sheets.
Times below are in seconds. Each p95 is the 95th percentile of successful
requests of that type. A submission refers to a single sheet.

| Realistic | Stored | Login p95 | Dashboard p95 | Submit median | Submit p95 | Submit max | Waiting p95 | Elapsed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Free | 300 | 5.6 | 5.699 | 0.015 | 0.327 | 1.658 | 0.552 | 289.2 |
| Starter | 300 | 0.719 | 0.708 | 0.011 | 0.017 | 0.035 | 0.004 | 280.29 |
| Standard | 300 | 0.281 | 0.254 | 0.012 | 0.018 | 0.044 | 0.004 | 279.5 |

| Stress | Opened | Stored | Submit p95 | Submit max | Elapsed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Free | 294 | 294 | 6.021 | 6.326 | 103.81 |
| Free repeat | 300 | 300 | 5.072 | 5.208 | 92.6 |
| Starter | 300 | 300 | 0.763 | 0.815 | 15.3 |
| Standard | 300 | 300 | 0.33 | 0.377 | 7.07 |
| Standard initial check | 300 | 300 | 0.229 | 0.26 | 5.41 |

The first free stress test failed the completion check. Six of 300 sheets
were never opened. All 294 attempted submissions matched in storage. On
the repeat, all 300 matched and ranks passed. No measured HTTP requests
failed. The seconds spent waiting between clicks are included in elapsed time.

#### Published results

The reveal tests spread arrivals over a minute. Each viewer requests the
complete scoreboard once. The ramp uses uninterrupted refreshes with
one outstanding request per viewer for 45 seconds per step. Times include
receiving and decoding JSON. The first table gives seconds. The second
shows successful scoreboards per second, using elapsed time including
any requests still in flight at the end of the step.

| Plan | 30 median | 30 p95 | 30 max | 150 median | 150 p95 | 150 max |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Free | 0.006 | 0.009 | 0.01 | 0.006 | 0.009 | 0.087 |
| Starter | 0.013 | 0.025 | 0.03 | 0.013 | 0.032 | 0.079 |
| Standard | 0.01 | 0.016 | 0.024 | 0.014 | 0.033 | 0.053 |

| Continuous viewers | Free | Starter | Standard |
| ---: | ---: | ---: | ---: |
| 1 | 20.83 | 148.13 | 230.96 |
| 2 | 20.66 | 131.4 | 294.42 |
| 4 | 20.62 | 136.34 | 318.15 |
| 8 | 22.65 | 136.84 | 317.01 |
| 16 | 22.16 | 132.38 | 297.32 |
| 32 | 13.24 | 139.14 | 313.16 |

#### Interpreting the comparison

Shashank's report used the older 65-request scoreboard, a three-request
dashboard and a two-request waiting screen. The updated client uses one
API request for each of those views. The replay preserves user actions
while adapting the requests to the current app. The original free simulation also used
Django's development server. The older 1 CPU run used three Gunicorn
workers. Both server configuration and code changed, so the measured
difference cannot be attributed to the hosting plan alone.

The original free test reported incomplete pages for 30 of 30 viewers.
The updated simulation delivered all 30 correctly. In the original
1 CPU test, the median 150-viewer results load was 160.588 seconds.
At 32 continuous refreshers the original 1 CPU test completed about
0.8 full page loads per second. These historical numbers come from
Shashank's report and its JSON results. They were not remeasured here.

For the contest, test Standard on isolated hosting first if the budget
allows. Starter is a credible lower-cost option. Both passed these local
workloads. Trial the same traffic against the intended database and check
the actual browser experience before committing to a capacity estimate.

See [reproduction steps](README.md#replay-the-december-60-team-scenarios).

### Paid plan simulation

Docker limited the warm web server to 0.5 CPU and 512 MiB (Starter)
or 1 CPU and 2 GiB (Standard), with swap disabled. The test runner
verified the configured limits for every run. Both used the same local
backend, one Gunicorn worker and two threads. PostgreSQL 16 and the
traffic generator ran separately on private loopback. The second
round reversed the first round's test order.

Half the participants were judges, each with a separate session.
Judges signed in together and then loaded their dashboards together.
In the scoring phase, all judges sent six presentation sheets each at
the same time as the other half of the crowd started checking results.
Each spectator made three requests with a one-second pause between
responses and the next request. After publication, everyone fetched
results at once. The timeout was 20 seconds per request.

Each row shows the slowest individual requests in seconds across the two
runs, except for the two separate Submit All maxima. The p95 column uses
the higher of the two runs' 95th percentiles for a six-sheet submission.

| People | Plan | Login | Dashboard | Submit All max, runs 1 / 2 | Submit All p95 | Spectator | Published results |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 120 | Starter | 1.35 | 1.49 | 1.45 / 1.43 | 1.35 | 1.43 | 1.33 |
| 120 | Standard | 0.48 | 0.44 | 0.50 / 0.45 | 0.48 | 0.49 | 0.42 |
| 200 | Starter | 1.88 | 2.35 | 2.69 / 2.61 | 2.51 | 2.65 | 2.16 |
| 200 | Standard | 0.72 | 0.74 | 0.79 / 0.88 | 0.80 | 0.87 | 0.84 |
| 300 | Starter | 2.53 | 3.53 | 3.94 / 3.59 | 3.65 | 3.93 | 3.70 |
| 300 | Standard | 0.90 | 1.31 | 1.26 / 1.23 | 1.20 | 1.26 | 1.33 |

All 12 runs passed. Across the runs the test checked 7,440 sheets
and 59,520 score values in storage. It also verified team totals,
group and overall ranks, public awards and withdrawal of results.
At 120 and 300 participants, teams were grouped in sixes. At 200,
the runner used one group of 100 teams, still with six sheets per judge.

Standard provided the most margin for a contest. Starter also handled
these local workloads. Confirm the choice with an isolated hosted rehearsal
using the intended database and a realistic contest mix. This test omits
internet and venue Wi-Fi latency, browser rendering, cold starts and
shared-host scheduling. It does not establish a maximum user count.

See the [local test instructions](README.md#local-contest-performance-check)
for the commands.

### Simultaneous score submissions

Each judge sent six presentation sheets together while every spectator
checked results three times. Judges and spectators started together after
login and dashboard checks. The table measures just the judge's Submit All
request. All runs used one worker and two threads at the limits above.

| Version | Judges | Spectators | Verified sheets | 95th percentile | Slowest |
| --- | ---: | ---: | ---: | ---: | ---: |
| Grouped writes | 30 | 90 | 180/180 | 14.49 s | 15.49 s |
| Grouped writes | 30 | 90 | 180/180 | 6.36 s | 6.46 s |
| Grouped writes | 60 | 60 | 360/360 | 8.66 s | 9.45 s |
| Grouped writes | 60 | 60 | 360/360 | 10 timed out | >20 s |
| Grouped writes + query reuse | 30 | 90 | 180/180 | 5.15 s | 5.15 s |
| Grouped writes + query reuse | 60 | 60 | 360/360 | 7.86 s | 8.06 s |
| Grouped writes + query reuse | 60 | 60 | 360/360 | 17.33 s | 18.12 s |

Run the two `--submit-mode batch` commands in the
[local test instructions](README.md#local-contest-performance-check).
Successful mixed runs also checked every submitted value, all team totals,
group and overall rankings, publication and withdrawal.

Before grouping the writes, two fresh 60-judge runs hit the 20-second
request timeout for 30 and 56 participants respectively. The earlier
runner combined judges and spectators and stopped before checking storage.
Those counts cannot tell us how many submissions succeeded. The runner
now reports failures by role and checks stored sheets even after a timeout.
A timeout still fails the test.

In the failed grouped run before query reuse, 10 judges and 10 spectators timed out.
All 360 sheets and their 2,880 score values matched in storage. That run
stopped before verifying rankings. Never assume a timeout means a score
was lost or saved. Check the stored sheets before retrying.

The grouped path checks permissions and validates each sheet. It writes
the changed sheets in one update. In an isolated Django API test, a new
six-sheet batch used 8 reads, 1 update and 4 savepoint statements. Sending
an identical batch again required no updates. Corrections to closed contests
still use a separate audit record for each change. Ranking calculations
now skip reading comments and use grouped updates for changed totals and ranks.

Profiling showed repeated query construction for contest state and finals
eligibility. The latest version also reuses the compiled queries, keeping
at most 64 entries per lookup. Each request still reads the database for
the latest state. No judge permissions, scores or publication decisions
are shared across requests.

In the slower repeat, the last judge had only 1.88 seconds to spare
before the 20-second timeout. Login maxima in those two runs also varied
from 7.37 to 16.46 seconds, despite identical code. The reduction in
writes is repeatable. The size of the speedup remains uncertain.
Repeat both mixed workloads on isolated hosting before using these
results for capacity planning.

### Judge dashboard follow-up

The local comparison runs used one warm Gunicorn worker with two threads.
Each judge signed in with a unique session. The comparison timed two
separate bursts on the same data, first the previous six calls with the
page's original overlap, then a single private dashboard request. The
measurements cover HTTP requests through the last response for each judge.
Browser rendering, sign-in and spectator traffic are outside this phase.

| Concurrent judges | Previous slowest | New slowest | New 95th percentile |
| ---: | ---: | ---: | ---: |
| 30 | 9.59 s | 2.68 s | 2.68 s |
| 60, first run | 18.39 s | 4.89 s | 4.68 s |
| 60, repeat | 18.19 s | 4.48 s | 4.28 s |
| 120, dashboard-only run | Not measured | 8.48 s | 8.18 s |

All 120 dashboard-only sessions signed in within 7.88 s in a separate phase.
The test verified six team and sheet assignments per judge. This run did
not include submissions. Both 60-judge comparisons went on to verify 360
submitted sheets, 60 totals and rankings while 60 spectators checked
results. Submit All still took up to 10.96 s and 9.97 s respectively.

Use `--compare-dashboard` and `--dashboard-only` as described in the
[test instructions](README.md#local-contest-performance-check). The older
measurements below predate the single dashboard request.

### Local tuning after the staging rehearsal

The server had one worker, 0.1 CPU and 512 MB. The load generator and
temporary database ran separately. Each timing is a maximum in seconds.
The login-only test used 120 judge accounts with distinct sessions. The
other rows come from a separate test with 30 judges and 90 spectators.

| Workload | Original, six threads | Only change to two threads | Tuned, run 1 | Tuned, run 2 |
| --- | ---: | ---: | ---: | ---: |
| 120 simultaneous judge logins | 15.97 | 8.06 | 9.67 | 7.49 |
| 30 simultaneous judge logins | 3.98 | 2.70 | 2.69 | 2.69 |
| Judge profile, contests, group and group teams | 7.09 | 5.08 | 4.79 | 4.60 |
| 30 Submit All requests, six sheets each | 11.88 | 7.68 | 5.57 | 5.68 |
| 270 spectator reads during scoring | 10.28 | 7.46 | 5.28 | 5.57 |
| 120 published results requests | 5.48 | 4.13 | 4.08 | 4.07 |

All four mixed runs verified 180 submissions, 1,440 values, 30 team totals,
overall and group ranks, awards and withdrawal of published results.
The two tuned runs completed the entire scoring and viewing phase in
8.08 and 8.57 seconds, including the pauses between spectator requests.
The login times exclude the initial cookie request and subsequent dashboard
reads. Separate phases cannot predict the total time to load a browser page.

The two-thread configuration leaves room to serve another request during
a database wait. A single synchronous worker was fastest on loopback
(6.18 s for 120 logins and 3.98 s for Submit All), but one slow database
call could hold up every visitor. Keep two threads for the hosted retest.
Remove any six-thread override or set `EMDC_THREADS=2` there.

Sign-in now reuses the role lookup within a request. Each batch reads
contest status across its teams, checks again before commit and updates
only modified fields on ordinary rubrics. Public reads still check the
current publication status on every request. They skip session lookups.
In an isolated check, a six-sheet submit used 30 database statements
including savepoints, down from 35. Login used 12, down from 13.

The timed load tests disable the Docker health check. Measured separately,
starting Django to test the database took 5.50 s against a 5 s timeout.
The replacement ran a PostgreSQL query in 0.40 s and returned a failure
when pointed at a closed local port. These durations exclude container startup.

### More judges in the same crowd

With 60 judges and 60 spectators, the two-thread version verified 360
submissions, 2,880 scores and 60 totals and rankings. The slowest login
took 3.79 s. The four dashboard requests in sequence took up to 9.38 s,
with team list and scoresheet reads measured separately. Submit All took
up to 9.26 s per judge (95th percentile 8.47 s). The 180 spectator reads
during scoring took up to 8.77 s and 120 published results reads took up
to 4.28 s. The entire mixed scoring phase took 11.38 s. A crowd with more
judges generates more work even when the number of people stays constant.

### Earlier concurrent sign-in and scoring

The following runs used one Gunicorn worker with six request threads. The
server checked each judge's account and role, loaded the current shared
password hash and issued a distinct session. Identical shared-password
checks can share the same verification in progress. A successful check
can also be reused for up to three seconds in the same process if the role,
stored hash and submitted password match. Hits do not extend that time.
These measurements do not cover users signing in with individual passwords.

| Workload | Verified outcome | 95th percentile | Slowest |
| --- | --- | ---: | ---: |
| 120 simultaneous judge logins, run 1 | 120 distinct sessions | 15.38 s | 15.86 s |
| 120 simultaneous judge logins, run 2 | 120 distinct sessions | 15.68 s | 16.06 s |
| 30 simultaneous judge logins before Submit All | 30 distinct sessions | 3.69 s | 3.69 s |
| Submit All with 90 spectators | 30 requests, six sheets each | 12.35 s | 12.45 s |
| Spectator requests during Submit All | 270 reads | 9.89 s | 10.66 s |
| Published results after Submit All | 120 reads | 5.17 s | 5.38 s |
| Single-sheet saves in a separate 30-judge, 90-spectator run | 180 saves | 7.40 s | 7.79 s |

The two login-only runs excluded the dashboard and scoring. Login timings
exclude obtaining the initial cookie. With 30 judges and 90 spectators,
both successful scoring runs verified all fields sent, team totals, group
and overall ranks, awards and withdrawal of publication. The single-sheet
run took up to 33.78 seconds for the six sequential saves per judge.
With Submit All, the combined scoring and viewing phase finished in 16.16
seconds. Timeouts were set at 20 seconds per HTTP request.

Reproducing the old Submit All pattern with six concurrent requests per
judge caused 89 of the 120 simulated participants to encounter a timeout
during the combined scoring and viewing phase. The test stopped before
verifying scores in that run. The count includes spectators and cannot be
used to infer how many scores reached the database.

See the [reproduction commands](README.md#local-contest-performance-check).
The new frontend requires the batch endpoint on the backend. Test on a
separate hosted copy before relying on these numbers for a live contest.

### Earlier free-plan baseline

| Team list with 30 synthetic teams | Deployed revision locally | Updated code locally |
| --- | ---: | ---: |
| Database queries per request | 911 | 4 |
| One request | 3.07 s | 0.10 s |
| 30 concurrent requests | 18 timeouts and 12 HTTP errors | 30 succeeded |
| 120 concurrent requests | Stopped after failure at 30 | 120 succeeded, slowest 7.07 s |

The deployed revision used its original dependencies and Django development
server with file reloading disabled. The updated version used three Gunicorn
workers. The server and application both changed between these runs. This
reproduces one plausible failure mode. The details of the reported incident
remain unconfirmed.

Before the login changes, 13 of 30 simultaneous judge sign-ins timed out.
The client stopped waiting at 20 seconds. This interrupted the test before
any scores were sent.

With sign-ins in six groups of five, 30 judges and 90 spectators then used
the app concurrently. All 180 sheets, team totals, overall and group rankings
were verified. All 270 spectator reads during scoring and 120 published
results requests succeeded. Individual saves took up to 9.70 seconds
(95th percentile 9.00 seconds). Published results took up to 4.87 seconds.
These measurements predate the grouped submissions and shared login changes.

## Earlier measurements on larger CPU budgets

Times are in seconds. Each value shows how long it took 95% of individual
requests to finish in one run. Sign-in excludes the initial page and cookie
request. Published results measure one server request per person after scoring.

| CPU limit | Judges | Spectators | Sign-in | Save one sheet | Published results | Verified sheets |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.5 | 30 | 120 | 9.18 | 2.01 | 1.58 | 180 |
| 1 | 120 | 30 | 14.95 | 3.91 | 1.28 | 720 |
| 2 | 120 | 30 | 8.09 | 1.03 | 0.32 | 720 |
| 2 | 150 | 50 | 10.30 | 1.24 | 0.42 | 900 |

During development, with half a CPU and 120 judges signing in together,
55 requests exceeded the test client's 20-second limit. The scoring phase
did not run in that test. With judges signing in in four groups of 30, all
720 sheets saved, but the 95th percentile for saves was 10.09 seconds.
These earlier runs preceded the additional group ranking and dashboard checks.
Timeouts alone do not establish a server crash.

## Scope and next check

These figures come from local changes on backend `a35545f` and frontend
`8f8714b`. See the [reproduction commands](README.md#local-contest-performance-check).
The runner sends real HTTP requests using separate sessions, synchronized at
the start of each phase. It uses synthetic data in an isolated PostgreSQL
database. Each judge submits six presentation sheets sequentially while
spectators make three requests each. All participants then read the published
results together. It also checks that withdrawing results hides them.

In the earlier measurements the app and test client shared a 512 MB limit.
PostgreSQL ran separately.
One Edge browser checked the user interface with simulated server replies.
The load runs exclude browser rendering, internet latency, venue Wi-Fi,
the hosting platform and the hosted database.

Before choosing a hosting plan, compare the reported incident's deployment,
actions, error messages and server logs. Repeat the same workload on an
approved staging copy with the intended hosting and database configuration.
Check processor use, memory, worker restarts, database connections, timeouts
and saved scores during sign-in and scoring separately.
