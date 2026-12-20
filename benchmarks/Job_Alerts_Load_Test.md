# Job Alerts candidate load test

20 December 2026 · Local development environment · Synthetic data

**10,000 stored candidates with one search each** produced 50,000 matches and 50,000 pending alert items. The international run used 60 sample jobs and took 194.945 seconds. A separate web test completed 1,000 registrations and confirmations with 10 concurrent clients. The highest dashboard load tested was 100 concurrent clients.

There is no fixed account ceiling in the new registration code. Use these results to plan a staging test. Production capacity still depends on the host, how many searches each person saves, feed size, queue delays and provider limits. The existing GitHub Pages site runs a different application.

## Matching

| Profiles | Workload | Previous time | Updated time | Match rows |
| ---: | --- | ---: | ---: | ---: |
| 100 | Repeated preferences, India | 4.243 s | 0.465 s | 500 |
| 1,000 | Repeated preferences, India | 37.371 s | 1.191 s | 5,000 |
| 1,000 | Distinct skill lists, India | Unmeasured | 20.208 s | 5,000 |
| 10,000 | Repeated preferences, India | Unmeasured | 11.538 s | 50,000 |
| 10,000 | Distinct skill lists, four countries | Unmeasured | 194.945 s | 50,000 |

The previous code at `e25792b` processed one search at a time. The updated matcher groups up to 100 searches per call, reuses scores for equivalent public searches and writes results in batches. At 1,000 candidates with repeated preferences, the measured speedup was 31.4×. Distinct searches cost considerably more. Private Naukri listings bypass the shared score cache.

Each run used three job titles, four cities, five separate openings per title and city, and profiles with 2 or 2.5 years of experience. The repeated workload had 24 combinations. Distinct profiles added a unique synthetic skill to each account to force score cache misses. The international cities were Hyderabad, London, Toronto and Seattle. The international run also changed geography, so the difference between the two largest runs cannot be attributed to one variable alone.

## Registration and confirmation

| Operation | Completed | Clients | Time | Per second | 95th percentile | Errors |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Get CSRF cookie and register | 1,000 | 10 | 7.002 s | 142.8 | 110.4 ms | 0 |
| Confirm and set password | 1,000 | 10 | 46.587 s | 21.5 | 918.5 ms | 0 |

In a preliminary run, a second rate limit still applied to the shared loopback IP. The server throttled 640 of 1,000 registration flows. The successful benchmark raised both rates inside the isolated harness only. The application retains its normal limits. All confirmations used Django-generated test tokens with email disabled. The larger matching runs used database seeding for most or all accounts.

## Dashboard with 10,000 international profiles

Each level sent 500 authenticated requests to the matches endpoint. Each response was checked for five results, the requesting account's search name and the expected score. The 95th percentile is the time within which 95% of the requests finished.

| Concurrent clients | Requests per second | Median | 95th percentile | Errors |
| ---: | ---: | ---: | ---: | ---: |
| 10 | 142.9 | 62.8 ms | 110.4 ms | 0 |
| 50 | 142.0 | 317.7 ms | 599.2 ms | 0 |
| 100 | 139.2 | 664.0 ms | 779.9 ms | 0 |

Throughput levelled off around 140 requests per second. Adding more clients increased waiting time. This short test used local HTTP and a closed loop, with each client sending its next request after the last one finished. It excludes browser rendering, internet latency and external autocomplete calls.

## Delivery, coverage and limits

In the repeated 10,000-profile run, 1,000 simulated message bundles took 46.996 seconds. A second delivery call for each message resulted in zero duplicate transport attempts. The international run checked 100 bundles in 1.819 seconds. A separate small smoke test exercised PostgreSQL, Redis, Celery, console delivery and database restoration. No real emails were sent.

The platform suite passed 37 tests each on SQLite and PostgreSQL. Browser checks included saving London and the entire United States, then importing a direct Naukri link from a sample email. All 191 clear experience cases passed. Six of nine ambiguous examples passed the existing informational checks. The experience rules are unchanged.

Timing used Python 3.12, Django 5.2, PostgreSQL 16.2 and Gunicorn with two workers and four threads each. Each row is a single observation on a shared development host. Matching ran in process, outside the queue. These tests exclude live job feeds, real mail delivery, hours of sustained demand, the accuracy of live employer postings and the maximum number of simultaneous users. Before launch, repeat on staging with representative job volumes, multiple searches per user and a controlled mail destination. Monitor slow requests, database connections, pending alerts, queue age and provider rejections.

## Reproduce

Use the [platform setup](../PLATFORM.md) from the repository root. Prepare a fresh, empty, disposable PostgreSQL database named `alerts_bench` on loopback for **each** run. Set local credentials for a test role with permission to create the schema. The harness refuses a nonempty database and leaves its test data in place.

```bash
export PGHOST=127.0.0.1 PGDATABASE=alerts_bench
python -m tools.load_platform --candidates 10000 --international --distinct --reads 500 --concurrency 10 50 100 --outbox 100
```

Use a separate fresh database for the registration workload.

```bash
python -m tools.load_platform --candidates 1000 --signup 1000 --distinct --concurrency 10 50 100
```

See [the aggregate measurements](2026-12-20.json) and [the benchmark script](../tools/load_platform.py) inside the source archive. The data includes the preliminary throttled run.
