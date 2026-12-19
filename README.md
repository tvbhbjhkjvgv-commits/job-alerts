# Job Alerts

**Multi-user application** — See [PLATFORM.md](PLATFORM.md) for the new Django and React dashboard, local demo, deployment and migration guide. The instructions below describe the legacy GitHub Pages and Actions setup.

Job alerts for several people at once. Each person (a "candidate") has their own skills, roles,
cities and years of experience, and gets their own mails. Three alerts can be switched on or off
per candidate:

| Alert | What it does | How often |
|---|---|---|
| **LinkedIn hourly** | New LinkedIn postings from the last hour in the candidate's cities, mailed when one reaches the candidate's skill match | Every hour |
| **Fast alert** | One city of the candidate's choice is searched on LinkedIn; a fitting new opening is sent at once | Every 2 minutes; the alert follows within 5 minutes of the opening showing in LinkedIn's search ([what can delay it](#how-fast-the-fast-alert-is)) |
| **Career pages** | New openings read from companies' own career sites, checked against the candidate's years of experience | Every hour |

Everything runs on GitHub Actions. This repository holds the code and is public; the candidates'
settings (names, email addresses, skills) are in a second, **private** repository, `job-alerts-data`.
Job names and logs here show only a candidate's id (for example `c8f3k2ab`), never a name or an address.

## Adding a candidate (about a minute)

1. Open the settings page: `https://<owner>.github.io/job-alerts/`.
2. The first time, open **Connection**, enter the settings repository (`<owner>/job-alerts-data`) and a GitHub token, and press **Connect**. See [The token](#the-token).
3. Press **+ Add a candidate** and drop the person's resume on the page (PDF, DOCX or TXT). The name, email, skills, roles, city and years are filled in from it. The resume is read inside the browser and is not uploaded.
4. Check every field. The resume is a starting point: correct the years, remove skills the person would not claim, add the cities they want.
5. Tick the alerts the person should get, and press **Save**.

The next scans pick the new candidate up by themselves. To pause someone, untick **Active**; to remove them, **Delete this candidate**.

### Free trial and the welcome mail

A new candidate starts on a **free trial** of 7 days (the length can be changed per person).

- **Welcome mail.** When the candidate is saved, they are sent one mail saying their alerts are active, which alerts they get, and the day the trial ends. It goes out at once when the page's token may start workflows (see [The token](#the-token)); otherwise with the next hourly run. It is sent once, and only within a day of the trial starting.
- **When the trial ends** the scans skip the person by themselves; nothing more is sent. Their name shows "trial ended" in the list.
- **To keep someone on:** open them on the page and either raise the trial length, press **Start a new trial from today** (which also sends a new welcome mail), or set Access to **Full access**, which has no end date.

### What the candidate receives

Each alert mail is a title and the job tables, nothing else: match percentage, the job with its link and company, where, the years asked for, when it was posted, and which of the person's skills the posting names (with a line for each "any one of" list the person meets). The table is sized to fit a mail window, so it reads without scrolling sideways. Nothing about how or where the scans run is in any mail.

### What each setting does

| Setting | Effect |
|---|---|
| Roles | The LinkedIn search words, and the job titles that are kept. A title is kept when it has every word of one role, in any order. |
| Skills | The match percentage is the share of a posting's skills that are in this list. A list the posting asks **any one of** ("any one of Python / C / JS / Node / C# / Go", "at least one of AWS, Azure or GCP", "Java / Python (any one)") is met by one skill from this list: the others in it are not counted as missing, and the mail says "Any one asked, you have: ...". |
| Must-have skills | A posting that names none of these is dropped. Leave empty for no such rule. |
| Python developer rules | For Python and GenAI developers. Also drops jobs that mention Python but are really Java, .NET, Node, data-engineering or DevOps jobs. |
| Job families to leave out | For everyone else: a job whose title belongs to a ticked family (Java, .NET, QA / testing, ...) is dropped, unless the title also names a must-have skill. |
| Words that rule a title out | Any title containing one of these words is dropped. |
| Cities, remote jobs | Where the jobs may be. Remote means remote and open to people in India. |
| Years of experience | A posting is kept when its stated years include this figure ("2-4 years" for 3; not "5+"). Interns, contracts and part-time jobs are always dropped. Titles such as Staff, Principal and Architect are dropped below 8 years; Senior and Lead titles that state no years are dropped below 5. |
| Skill match needed | The lowest match percentage that is sent, per alert. |
| Mail every hour | Off: a LinkedIn mail goes out only when there is a new match. On: a status mail every hour as well. |
| Companies | The career sites read for this candidate. None ticked means all of them. |
| Phone push topic | Optional. A topic on [ntfy.sh](https://ntfy.sh); the candidate subscribes to it in the ntfy app to get a push with each alert. |

## One-time setup

Already done for this repository unless noted.

1. **Two repositories** under the same owner: this one (public) and `job-alerts-data` (private, holding `candidates/<id>.json`).
2. **Read access for the scans.** A read-only deploy key on `job-alerts-data`, with its private half stored here as the secret `DATA_REPO_KEY`.
3. **The sending mailbox (to do by the owner).** Two secrets here, under Settings -> Secrets and variables -> Actions:
   - `GMAIL_ADDRESS`: the Gmail address the alerts are sent from.
   - `GMAIL_APP_PASSWORD`: an app password for that mailbox (Google account -> Security -> 2-Step Verification -> App passwords).
   Until both exist no mail can be sent, and a run that has something to send ends in red.
4. **The hourly timer.** An environment named `hourly-timer` with a 55-minute wait timer (the timer waits there without using a runner).
5. **The settings page.** GitHub Pages serving the `docs/` folder of the `main` branch.
6. **Start the scans** (once, after step 3): enable and run "Timer Watchdog", or run "Hourly Timer" and "Fast Alert" from the Actions tab. They keep themselves going from then on.

### The token

The settings page saves each candidate as a file in `job-alerts-data`, so it needs a token that may write there. Create a fine-grained token (GitHub -> Settings -> Developer settings -> Personal access tokens -> Fine-grained tokens) with access to **only** `job-alerts-data` and the permission **Contents: read and write**. The page keeps it in the browser it was typed into; "Forget token" removes it.

For the welcome mail to go out the moment a candidate is saved, also give the token access to `job-alerts` with the permission **Actions: read and write**. Without it everything still works; the welcome mail then goes out with the next hourly run.

## How it runs

- **Career pages: one job for everyone.** `company_portals.py --all` reads every site once, then judges and mails each candidate in turn; the reading does not grow with the number of candidates.
- **LinkedIn report and fast alert: one job per candidate.** `tools/matrix.py` reads the candidates' files and lists who gets which of these (the LinkedIn report also runs one search job per candidate and place).
- Every run is for exactly one candidate: `--profile candidates-data/candidates/<id>.json` replaces the built-in settings with that person's (see `apply_profile` in `job_match_runner.py`).
- What each candidate has already been sent is kept per candidate in the Actions cache, so nobody is mailed the same opening twice.
- `hourly-timer.yml` starts the LinkedIn report and the career-site scan once an hour; `fast-alert.yml` restarts itself; `timer-watchdog.yml` restarts either chain if it stops.

To stop everything: disable "Timer Watchdog", then cancel the waiting "Hourly Timer" and "Fast Alert" runs.

### How fast the fast alert is

A watcher scans its candidate's city every 2 minutes (`INTERVAL_MINUTES` in `fast-alert.yml`). From the moment LinkedIn's search shows an opening, its alert is out within 5 minutes, as long as LinkedIn answers the watcher or one of its proxies:

- at most one interval, 2 minutes, until the next scan asks;
- plus that scan. It is kept to about 2 minutes at its very slowest: a minute of searching, half a minute for the job descriptions, 25 seconds for the AI reader (`FAST_SEARCH_BUDGET_SECONDS` and its neighbours in `job_match_runner.py`). A normal scan takes well under a minute.

How a scan searches:

- **Each search asks for the last 20 to 40 minutes only, and reads that list to its end.** LinkedIn's result pages are not in order of age, not even when the newest are asked for first, so a new posting can stand anywhere and only a list read to its end can be relied on. A list of so few minutes is short, usually one page, so a search mostly costs one request.
- **No question is asked twice.** LinkedIn keeps the list it computed for a question and hands that same list out again whenever the question comes back, to anybody and for a long time; a watcher that repeats its question every two minutes mostly reads an old copy, and a new posting is not in it. Measured from runners on 11 December 2026: asked for "the last 1800 seconds", which the watchers had been asking for an hour, a search returned six cards 41 to 60 minutes old and nothing newer; asked at the same moment for the last 2116 seconds, which nobody had asked for, it returned the current list, with a posting one minute old. Even one second more (1801) was answered afresh. So the number of seconds a search asks for follows the clock: 20 minutes (`FAST_WINDOW_MINUTES`) plus one second for every minute, beginning again after 1200 (`FAST_WINDOW_SPREAD_SECONDS`), which is 20 hours. Should a list hold a card older than the time asked for all the same, it is a copy, and the search is asked once more with a number further on; the log then says "A COPY LINKEDIN HAD KEPT".
- **One search after the other, each in its turn.** When a scan runs out of time, the next one begins with the keyword it stopped at, and carries a half-read list on from the page it had reached. So every search gets its turn, however few requests LinkedIn allows.
- **A posting that could be an alert is not kept waiting.** As soon as a search shows one, the scan stops searching, fetches the description, judges it and sends; the next scan follows at once with the searches that are left.
- **Descriptions are asked for newest posting first.** A posting whose description did not arrive is handed to the next scan, which asks for it directly instead of searching for it again.
- **A scan that ran out of time is followed by the next at once** (though never sooner than 30 seconds after it began). So a watcher that LinkedIn is refusing keeps trying instead of sitting out the rest of its 2 minutes.

What this cannot shorten:

- **LinkedIn's own delay.** The 5 minutes count from when the opening appears in LinkedIn's public search, not from when the employer pressed "post". Where it was measured, that was a minute or a few.
- **A posting first shown late.** One that is already older than the minutes asked for (20 to 40) when LinkedIn first shows it is not in the list the fast alert reads. It comes with the hourly report, whose search asks a new question every time as well: its hour plus a few seconds that change every ten minutes (`HOURLY_WINDOW_SPREAD_SECONDS`). Its old question, "the last 3600 seconds", was answered three times out of three with lists two to three hours old on 11 December 2026, while the same search asked for the last 3973 seconds returned seven postings of the last hour. Should the report be handed such a list again, its log says "lists it had kept".
- **What an address is allowed.** LinkedIn lets one address ask only so often and refuses the rest (HTTP 429), and the addresses of GitHub's runners are used by everybody's jobs in turn. In the runs of 11 December 2026 one runner was answered about 3 times a minute, another about once a minute, a third hardly at all. A watcher needs one answer per keyword for a round of its searches, so five keywords take under 2 minutes on the first of those addresses and about 4 on the second. After a refusal the watcher waits before it asks again (4 seconds at first, up to 25 while the refusals go on, and as long as LinkedIn says when it names a time), and once it is answered it speeds up again only little by little. Measured on the stand-in described below: an address allowed 3 requests a minute, or 2, or 1.5, still gets every alert out within 5 minutes; one allowed a single request a minute, 56 alerts of 59 (the slowest took 10 minutes); with half of all requests refused whatever the pace, every alert in the runs played; with seven in ten refused, three alerts in four. An address that is shut out altogether delivers when LinkedIn answers again. Proxies (below) are the cure: with them a refused address costs no time.
- **The Easy Apply mark.** It comes from a second query, made only for a posting whose title and place fit the candidate. While LinkedIn is limiting the watcher's address that query would have to wait its turn, so it is left out and the alert goes out without the mark rather than later.
- **The change of runs.** Every 25 minutes one run ends and the next begins, which adds about half a minute once.

The figures above are measured, not estimated. `tools/linkedin_pages.py` (the "LinkedIn Pages" workflow) asks LinkedIn a few dozen times from a runner and prints what its lists look like: how many cards a list holds, how old they are, and whether a question that is asked again is answered afresh or from a copy. `python tests/test_alert_delay.py --all` then runs the whole watcher against a stand-in that behaves that way (it keeps its copies too), on a made-up clock, and prints how long every opening waited. In it every posting is one the candidate could be sent, which is the most work a watcher can have. The first part of it runs with the other tests on every change; it also plays a watcher that repeats its question, which is sent next to nothing.

### Proxies (optional)

LinkedIn limits how often one address may ask, and the addresses of GitHub's runners are often refused (HTTP 429). Without proxies each job asks from its runner's own address and waits after a refusal. With a list of proxies each job has other addresses to move on to.

To switch it on, save the list as the secret `LINKEDIN_PROXIES` (Settings -> Secrets and variables -> Actions), one proxy per line, in any of these forms:

```
http://user:password@host:port
host:port:user:password
host:port
socks5://user:password@host:port
```

Out of that list every scan job gets a chain of its own:

- **Fast alert:** watcher 1 starts at proxy 1, watcher 2 at proxy 2, and so on. No other job starts with a watcher's proxy.
- **LinkedIn hourly:** the search and report jobs share the proxies after the watchers', each job starting at a different one as far as there are enough.
- **When a proxy is refused or cannot be reached** it rests, and the job moves to the next proxy at once, without waiting. It comes back to its own proxy once that has rested. On GitHub the runner's own address is the last link of every chain, so a scan still works when every proxy is down.
- **On a computer of your own** it is the other way round: a proxy that is set is never passed over, so the computer's own address is not used. `LINKEDIN_DIRECT_FALLBACK=1` allows it.
- **Career pages** use no proxy: they are read once for everyone, from the companies' own hiring systems, and are not refused.

How many: one per candidate with the fast alert on is the least that helps; add one per candidate and city of the hourly search to give every job its own. With fewer proxies than watchers, the watchers share them and the hourly jobs keep using the runners' own addresses. Residential or mobile proxies work best; LinkedIn refuses many data-centre addresses, for the same reason it refuses GitHub's.

The log is public, so a proxy is only ever named by its place in the list ("proxy 3"); its address, user name and password are never written. The older single-proxy secret `LINKEDIN_PROXY` still works when no list is set; on GitHub the runner's own address now stands behind it too.

A password that holds `@`, `#`, `/` or `?` can be written as it is. An entry that cannot be read as a proxy is left out, and the log says how many were.

### The AI reader (optional, free)

The scans recognise skills from a fixed list of about 220 names. A posting can name any product or tool, so `brain.py` can also have a free AI model read each posting and name the skills it asks for; skills no list has then count towards the match percentage. It is off until a key is set.

To switch it on, create a free key and save it as a secret here (Settings -> Secrets and variables -> Actions):

| Secret | Where the free key comes from | What is known about the free allowance |
|---|---|---|
| `GEMINI_API_KEY` | Google AI Studio (aistudio.google.com -> Get API key) | Google does not publish it; it shows the live limits inside AI Studio. Tried first: `gemini-3.5-flash-lite` (answers in under a second), then `gemini-3.6-flash`. |
| `GROQ_API_KEY` | Groq (console.groq.com -> API Keys) | Published: 1,000 requests and 200,000 tokens a day per model, 8,000 tokens a minute. Roughly 130 postings a day per model, three models. |

Then run the **AI Reader Check** workflow: it asks every configured model to read one sample posting and lists which of them answer.

How it behaves:

- **Fastest model that reads correctly first, then the next.** (Measured on 2026-11-21: the two newest free Gemini models did not answer within 40 seconds, so they are left out; the lists can be changed, see below.) When a model has used up its free allowance the next one is used; when all are used up the postings left are read by the built-in list alone. A scan never fails or waits long for it (at most two minutes an hour, 25 seconds in a fast-alert pass, 40 postings a run).
- **Only postings still in the running are sent**: right title, right place, and years that do not already rule the candidate out.
- **Only the posting's title and text are sent.** Nothing about any candidate is. On Google's free plan, what is sent may be used to improve Google's products; a job posting is public text.
- **The model is not trusted blindly.** A skill counts only when the posting's own text contains it. The years are still read by the rules; the model's figure is used only where the rules found no figure at all.
- **Models are retired often.** If a log says a model is no longer served, put the current model names (comma-separated, best first) in the repository variables `BRAIN_GEMINI_MODELS` / `BRAIN_GROQ_MODELS`; no code change is needed.

Expect match percentages to move once it is on: a posting that asks for five tools the list never knew now shows them as missing.

### Limits to know about

- **GitHub Actions is for the owner and a few friends.** GitHub's terms do not allow running a paid service on it, and a free account runs at most 20 jobs at once.
- **Career pages have no practical limit on candidates; LinkedIn and the fast alert do.** The figures below are for candidates with those two switched on.
- **About 10 to 12 candidates with all three alerts on.** Each fast alert holds one of the 20 job slots all day; each candidate's hourly work is about 18 minutes of jobs (a search per place at 2 to 7 minutes, a report, a career-site scan). At 12 candidates the hourly work finishes in about half an hour; at 16 it no longer fits in the hour and the runs queue up. With the fast alert off for most people the same account carries more, until LinkedIn starts refusing the searches. These figures are worked out from measured job times, not from a load test.
- **Each candidate is a separate set of requests** to LinkedIn and to the career sites. The scans are polite (pauses, time limits, and an address that is refused is asked less and less often), but the load grows with every candidate.
- **A resume is not proof.** The page guesses years of experience from the resume's wording and dates and shows both; the saved figure is whatever is in the field.

## Career sites read

NTT DATA, Amazon, Cognizant, Tiger Analytics, Infor, JPMorgan Chase, Capgemini, LTIMindtree, EY, Tech Mahindra, Wipro, Infosys and Accenture.

**Job boards (65 more companies).** Many companies publish their openings through their hiring system's public API (Greenhouse, Lever, Ashby, SmartRecruiters), which exists so that careers pages and other programs can read them. One request returns a company's whole list, so reading it costs the same for one candidate or a thousand. The companies read this way are listed in `BOARDS` in `company_portals.py` (Okta, Zscaler, Databricks, MongoDB, Stripe, Paytm, Meesho, CRED, Razorpay, Bosch, ServiceNow, Freshworks, OpenAI and others); each had openings in India when it was added. To add one, find the company's name in its careers-page address (for example `boards.greenhouse.io/<name>` or `jobs.lever.co/<name>`) and add a line. Not covered, and named as such in every career-site mail: EPAM, Cimpress, Sify and Hetero (their job boards do not answer a script).

Tech Mahindra jobs have no link of their own: the row links to the openings page and the "Posted" cell gives the job reference number to type into "Job Reference ID" there.

## Developing

```
pip install -r requirements.txt
python tests/test_profiles.py          # candidate files, the general rules, the candidate list
python tests/test_role_fit.py          # the Python developer rules, score, duplicates
python tests/test_experience.py        # the years-of-experience reader
python tests/test_pipeline.py          # report, mail and failure paths
python tests/test_fast_alert.py
python tests/test_linkedin_requests.py # proxy chains, time limits, the fast alert's searches (contacts only this machine)
python tests/test_alert_delay.py       # how long an opening waits for its fast alert; --all prints the figures quoted above
python tests/test_company_portals.py
python tests/test_shared_scan.py       # the career scan for all candidates in one run
python tests/test_brain.py             # the optional AI reader (no model is contacted)
node tests/test_page.js                # the settings page's resume reader
python tools/build_page_data.py        # after changing skills, cities or career sites: rewrites docs/data.js
```

A scan can be tried for one candidate without sending anything:

```
python company_portals.py --profile path/to/candidate.json --dry-run
python job_match_runner.py --profile path/to/candidate.json --fast-alert --dry-run
```
