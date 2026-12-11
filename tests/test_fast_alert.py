"""Offline checks of the Hyderabad fast alert: who qualifies, the work mode, and when notifications fire.

Usage: python tests/test_fast_alert.py [<repo_dir>]   (default: the folder above tests/)
Nothing is sent and LinkedIn is not contacted: the search, mail, push and issue are replaced by recorders.
"""
import importlib.util
import io
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
repo_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("jmr", os.path.join(repo_dir, "job_match_runner.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

failures = []


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f" | {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


STACK = "Python, Django, React, PostgreSQL, REST APIs, Docker."


def job(job_id, title="Python Developer", description=f"2-4 years of experience in {STACK}", location="Hyderabad, Telangana, India", **extra):
    base = {
        "job_id": str(job_id), "source": "LinkedIn", "title": title, "company": "Acme", "location": location,
        "description": description, "job_url": f"https://www.linkedin.com/jobs/view/{job_id}/",
        "workplace_type": "Not specified", "employment_type": "Full-time", "age_hours": 0.2, "freshness_badge": "<1h ago (12m)",
    }
    base.update(extra)
    return base


# --- 1. work mode, read from the posting's own words ------------------------------------------------
MODES = [
    ("title says remote", job(1, title="Python Developer (Remote)"), "Remote"),
    ("location says hybrid", job(1, location="Hyderabad, Telangana, India (Hybrid)"), "Hybrid"),
    ("'Work mode: Hybrid' line", job(1, description=f"Work mode: Hybrid\n2-4 years of {STACK}"), "Hybrid"),
    ("three days a week in the office", job(1, description=f"You will be 3 days a week in the office. {STACK}"), "Hybrid"),
    ("work from office", job(1, description=f"This role requires work from office. {STACK}"), "On-site"),
    ("five days a week in office", job(1, description=f"5 days a week in office. {STACK}"), "On-site"),
    ("work from home", job(1, description=f"Permanent work from home. {STACK}"), "Remote"),
    ("office days and home days", job(1, description=f"Work from office on Tuesdays, work from home otherwise. {STACK}"), "Hybrid"),
    ("'hybrid search' is not a work mode", job(1, description=f"Build RAG with hybrid search and vector databases. {STACK}"), m.WORK_MODE_UNKNOWN),
    ("'remote teams' is not a work mode", job(1, description=f"Collaborate with remote teams across time zones. {STACK}"), m.WORK_MODE_UNKNOWN),
    ("nothing stated", job(1), m.WORK_MODE_UNKNOWN),
    ("work mode supplied with the record", job(1, workplace_type="Hybrid"), "Hybrid"),
]
for name, record, expected in MODES:
    got = m.work_mode_label(record)
    check(f"work mode: {name}", got == expected, f"expected {expected!r}, got {got!r}")


# --- 2. who qualifies ---------------------------------------------------------------------------------
NO_YEARS = f"We build products with {STACK}"
CLASSES = [
    ("Hyderabad, 2-4 years, full stack match", job(10), "alert"),
    ("0-2 years includes 2", job(10, description=f"Experience: 0-2 years\n{STACK}"), "alert"),
    ("2+ years", job(10, description=f"2+ years of experience in {STACK}"), "alert"),
    ("years only in the title", job(10, title="Python Developer (1-3 yrs)", description=NO_YEARS), "alert"),
    ("on-site, hybrid and remote all count", job(10, title="Python Developer (Remote)"), "alert"),
    ("Secunderabad counts as Hyderabad", job(10, location="Secunderabad, Telangana, India"), "alert"),
    ("no experience stated -> second table only", job(10, description=NO_YEARS), "no_yoe"),
    ("3+ years -> out", job(10, description=f"3+ years of experience in {STACK}"), ""),
    ("0-1 year -> out", job(10, description=f"Experience: 0-1 year\n{STACK}"), ""),
    ("Bengaluru -> out", job(10, location="Bengaluru, Karnataka, India"), ""),
    ("India-remote, not Hyderabad -> out", job(10, location="India", workplace_type="Remote"), ""),
    ("internship -> out", job(10, employment_type="Internship"), ""),
    ("contract -> out", job(10, employment_type="Contract"), ""),
    ("below 70% -> out", job(10, description="2-4 years of experience in Python, Java, Spring, Kubernetes, AWS, Kafka, Angular."), ""),
    ("Senior title with no years -> out", job(10, title="Senior Python Developer", description=NO_YEARS), ""),
    ("Java role -> out", job(10, title="Java Developer"), ""),
]
for name, record, expected in CLASSES:
    got = m.fast_alert_class(record, candidate_yoe=2.0, min_match=70)
    check(f"class: {name}", got == expected, f"expected {expected!r}, got {got!r} ({record.get('skill_match_pct')}%, {m.rejection_reason(dict(record))!r})")
seventy = job(11, description="2-4 years of experience in Python, Django, React, PostgreSQL, Docker, Git, Redis, AWS, Terraform, Kafka.")
check("70% is an alert at --fast-min-match 70, not at 80",
      m.fast_alert_class(dict(seventy), min_match=70) == "alert" and m.fast_alert_class(dict(seventy), min_match=80) == "",
      str(m.score_job(dict(seventy))["skill_match_pct"]))
check("a job at exactly 70% alerts with the default threshold", m.fast_alert_class(dict(seventy)) == "alert", str(m.FAST_ALERT_MIN_MATCH))
# The threshold is each candidate's own: the workflow hands over the candidate's file and no number of its own.
WORKFLOW = (Path(m.__file__).resolve().parent / ".github" / "workflows" / "fast-alert.yml").read_text(encoding="utf-8")
check("the workflow leaves the threshold to the candidate's file",
      "--fast-min-match" not in WORKFLOW and "min_match" not in WORKFLOW and "CANDIDATE_PROFILE: candidates-data/candidates/${{ matrix.id }}.json" in WORKFLOW)

check("name: one mode", m.fast_alert_name([{"workplace_type": "Hybrid"}]) == "Hyderabad (Hybrid) jobs apply fast", m.fast_alert_name([{"workplace_type": "Hybrid"}]))
mixed = m.fast_alert_name([{"workplace_type": m.WORK_MODE_UNKNOWN}, {"workplace_type": "On-site"}, {"workplace_type": "Hybrid"}, {"workplace_type": "On-site"}])
check("name: several modes, unknown last", mixed == f"Hyderabad (On-site, Hybrid, {m.WORK_MODE_UNKNOWN}) jobs apply fast", mixed)


# --- 3. passes: what is sent, and when ------------------------------------------------------------------
class Args:
    hours = 1.0
    delay = 0.0
    source = "guest"
    proxy = None
    keywords = None
    candidate_yoe = 2.0
    fast_min_match = 70
    dry_run = False
    watch_minutes = 0.0
    interval_minutes = 5.0


sent = {"mail": [], "push": [], "issue": []}
outcome = {"mail": True, "push": True, "issue": "https://example.invalid/issues/9"}
listing = []
calls = []


def fake_collect(**kwargs):
    calls.append(kwargs)
    skip = kwargs.get("skip_ids") or set()
    return [dict(j) for j in listing if j["job_id"] not in skip]


m.collect_jobs = fake_collect
m.send_gmail = lambda subject, body, attachment=None: (sent["mail"].append((subject, body)), outcome["mail"])[1]
m.send_push_notification = lambda title, message, click_url="", priority="high": (sent["push"].append((title, message, click_url, priority)), outcome["push"])[1]
m.create_github_issue = lambda title, body: (sent["issue"].append((title, body)), outcome["issue"])[1]
work = Path(tempfile.mkdtemp(prefix="jmr_fast_"))
m.DATA_DIR = work
m.FAST_STATE_FILE = work / "hyderabad_alert_state.json"
m.REPORT_DIR = work / "reports"


def clear():
    for box in sent.values():
        box.clear()


no_years_job = job(100, title="Software Engineer", description=NO_YEARS, company="NoYears Ltd")
alert_job = job(101, description=f"Work mode: Hybrid\n2-4 years of experience in {STACK}", company="Fits Ltd")
too_senior = job(102, description=f"5+ years of experience in {STACK}", company="Senior Ltd")
bengaluru = job(103, location="Bengaluru, Karnataka, India", company="Blr Ltd")
no_description = job(104, description="", company="Slow Ltd")

state = m.load_fast_state()
check("state starts empty", state == {"decided": {}, "alerted": {}, "queue": [], "held": []}, str(state))

listing[:] = [no_years_job, too_senior, bengaluru, no_description]
result = m.fast_alert_pass(state, Args)
check("pass 1 searches Hyderabad only", calls[-1]["location"] == "Hyderabad", str(calls[-1].get("location")))
check("pass 1: a job without stated experience does not start an alert", not sent["mail"] and not sent["push"] and not sent["issue"], str(sent))
check("pass 1: that job is held for the next alert", [r["job_id"] for r in state["held"]] == ["100"] and not state["queue"], str(state["held"]))
check("pass 1: judged jobs are remembered", set(state["decided"]) == {"100", "102", "103"}, str(sorted(state["decided"])))
check("pass 1: a job whose description did not arrive is asked for again", "104" not in state["decided"] and result["waiting"] == 1, str(result))

listing[:] = [no_years_job, too_senior, bengaluru, dict(no_description, description=f"1-3 years of experience in {STACK}"), alert_job]
result = m.fast_alert_pass(state, Args)
check("pass 2 skips what pass 1 judged", calls[-1]["skip_ids"] == {"100", "102", "103"}, str(calls[-1].get("skip_ids")))
check("pass 2: one push, one mail, one issue", (len(sent["push"]), len(sent["mail"]), len(sent["issue"])) == (1, 1, 1), str({k: len(v) for k, v in sent.items()}))
subject, body = sent["mail"][0] if sent["mail"] else ("", "")
check("mail name is 'Hyderabad (<work mode>) jobs apply fast'", subject == f"Hyderabad (Hybrid, {m.WORK_MODE_UNKNOWN}) jobs apply fast", subject)
table_1, _, table_2 = body.partition("2. Also qualified")
check("table 1 lists both jobs whose experience fits", "jobs/view/101/" in table_1 and "jobs/view/104/" in table_1 and "1. Apply now (2)" in table_1, table_1[-400:])
check("table 2 lists the job without stated experience", "jobs/view/100/" in table_2 and "jobs/view/100/" not in table_1, table_2[:300])
check("rejected jobs are in neither table", "jobs/view/102/" not in body and "jobs/view/103/" not in body)
check("push is urgent and opens a job", sent["push"] and sent["push"][0][3] == "urgent" and "linkedin.com/jobs/view/10" in sent["push"][0][2], str(sent["push"]))
check("issue has both tables", sent["issue"] and "jobs/view/101/" in sent["issue"][0][1] and "jobs/view/100/" in sent["issue"][0][1] and sent["issue"][0][0].startswith("Hyderabad (Hybrid"), str(sent["issue"])[:200])
check("after sending, nothing is left waiting", not state["queue"] and not state["held"] and {"100", "101", "104"} <= set(state["alerted"]), str(state["alerted"].keys()))

clear()
m.save_fast_state(state)
state = m.load_fast_state()
repost = dict(alert_job, job_id="201", job_url="https://www.linkedin.com/jobs/view/201/")
listing[:] = [no_years_job, alert_job, repost]
m.fast_alert_pass(state, Args)
check("pass 3 (state reloaded from disk): nothing is sent twice, not even a re-post under a new id", not sent["mail"] and not sent["push"] and not sent["issue"], str(sent))

# Only jobs without stated experience, for a whole day: never an alert, and they drop off after FAST_HELD_HOURS.
listing[:] = [job(300, title="Backend Developer", description=NO_YEARS, company="Quiet Ltd")]
m.fast_alert_pass(state, Args)
check("held job waits", [r["job_id"] for r in state["held"]] == ["300"] and not sent["mail"])
state["held"][0]["posted_at"] = (datetime.now(timezone.utc) - timedelta(hours=m.FAST_HELD_HOURS + 1)).isoformat()
listing[:] = []
m.fast_alert_pass(state, Args)
check("held job older than the limit is dropped, still without an alert", not state["held"] and not sent["mail"] and not sent["push"])

# Delivery problems.
clear()
outcome.update(mail=False, push=False, issue="")
listing[:] = [job(400, company="Retry Ltd")]
result = m.fast_alert_pass(state, Args)
check("nothing could be delivered: the alert stays queued", [r["job_id"] for r in state["queue"]] == ["400"] and "400" not in state["alerted"] and result["mail_failed"], str(result))
outcome.update(mail=True, push=True, issue="https://example.invalid/issues/10")
clear()
listing[:] = []
m.fast_alert_pass(state, Args)
check("next pass delivers the queued alert once", len(sent["mail"]) == 1 and "jobs/view/400/" in sent["mail"][0][1] and not state["queue"], str(len(sent["mail"])))

clear()
outcome.update(mail=False)
listing[:] = [job(500, company="PushOnly Ltd")]
sys.argv = ["job_match_runner.py", "--fast-alert", "--source", "guest"]
code = m.run()
check("mail refused but push went out: not sent again, run marked failed", code == 1 and len(sent["push"]) == 1 and "500" in m.load_fast_state()["alerted"], f"{code} {len(sent['push'])}")
outcome.update(mail=True)

# The watcher as the workflow starts it.
clear()
listing[:] = [job(600, title="AI Engineer", description=f"This is an on-site role. 1-3 years of experience in {STACK}", company="Cli Ltd")]
sys.argv = ["job_match_runner.py", "--fast-alert", "--source", "guest", "--candidate-yoe", "2.0", "--fast-min-match", "70", "--watch-minutes", "0"]
code = m.run()
check("--fast-alert: exit 0 and one alert", code == 0 and len(sent["mail"]) == 1, f"{code} {len(sent['mail'])}")
check("--fast-alert: subject carries the work mode", sent["mail"] and sent["mail"][0][0] == "Hyderabad (On-site) jobs apply fast", str([s[0] for s in sent["mail"]]))
clear()
listing[:] = []
code = m.run()
check("--fast-alert with nothing new: silent (no hourly-style 'no eligible jobs' mail)", code == 0 and not sent["mail"] and not sent["push"] and not sent["issue"], str(sent))


def crash(**kwargs):
    raise RuntimeError("LinkedIn exploded")


m.collect_jobs = crash
code = m.run()
check("--fast-alert: a crashed scan exits 1 without a failure mail", code == 1 and not sent["mail"], f"{code} {sent['mail']}")
m.collect_jobs = fake_collect

# Dry run: preview on disk, nothing sent, state file untouched.
clear()
before = m.FAST_STATE_FILE.read_text(encoding="utf-8")
listing[:] = [job(700, company="Preview Ltd")]
sys.argv = ["job_match_runner.py", "--fast-alert", "--source", "guest", "--dry-run"]
code = m.run()
preview = m.REPORT_DIR / "hyderabad_alert_preview.html"
check("--dry-run: nothing sent", code == 0 and not sent["mail"] and not sent["push"] and not sent["issue"], str(sent))
check("--dry-run: preview written", preview.exists() and "jobs/view/700/" in preview.read_text(encoding="utf-8"))
check("--dry-run: state file untouched", m.FAST_STATE_FILE.read_text(encoding="utf-8") == before)


# --- 5. the watcher's beat: a scan every two minutes, and an alert within five ------------------------
class Clock:
    """A clock that only moves when the script sleeps or a stand-in scan says how long it took."""
    now = began = 9000.0


def run_watcher(minutes, took=(), watchers="3", stats=None, found=None, cut=()):
    """Run the watcher as the workflow does, on the made-up clock. Returns what every scan was started with.

    took: how long each scan takes (30 seconds when not given); found: what a scan returns, by its number;
    cut: the numbers of the scans whose search ran out of time.
    """
    scans = []
    took = list(took)

    def timed_collect(**kwargs):
        number = len(scans)
        scans.append({"at": Clock.now - Clock.began, **kwargs})
        Clock.now += took.pop(0) if took else 30.0
        m.SEARCH_STATS.update(stats or {"pages": 4, "failed": 0, "next_term": number + 1})
        m.SEARCH_STATS["cut"] = int(number in cut)
        m.SEARCH_SEEN.update({f"99{number}"})
        return [dict(j) for j in (found or {}).get(number, [])]

    def sleep(seconds):
        Clock.now += max(0.0, seconds)

    real = (m.collect_jobs, m.time.monotonic, m.time.sleep)
    m.collect_jobs, m.time.monotonic, m.time.sleep = timed_collect, lambda: Clock.now, sleep
    Clock.began = Clock.now
    os.environ["FAST_WATCHERS"] = watchers
    sys.argv = ["job_match_runner.py", "--fast-alert", "--source", "guest", "--watch-minutes", str(minutes), "--interval-minutes", "2"]
    try:
        m.run()
    finally:
        m.collect_jobs, m.time.monotonic, m.time.sleep = real
        os.environ.pop("FAST_WATCHERS", None)
    return scans


scans = run_watcher(12)
check("the watcher scans every two minutes, from its start to the end of its watch",
      [s["at"] for s in scans] == [0.0, 120.0, 240.0, 360.0, 480.0, 600.0, 720.0], str([s["at"] for s in scans]))
check("the last scan of a run begins less than one interval before the end, so every watcher finishes together",
      scans[-1]["at"] + 120 > 12 * 60 >= scans[-1]["at"])
options = [s["search_options"] for s in scans]
check("each scan may search for a minute and fetch descriptions for half a minute, no longer",
      all(o["budget_seconds"] == m.FAST_SEARCH_BUDGET_SECONDS == 60 for o in options) and all(s["jd_budget_seconds"] == m.FAST_JD_BUDGET_SECONDS == 30 for s in scans))
slowest_scan = m.FAST_SEARCH_BUDGET_SECONDS + m.FAST_JD_BUDGET_SECONDS + m.FAST_BRAIN_SECONDS
check("the limits add up to five minutes: one interval to wait for the next scan, plus the slowest scan there can be (timed in test_alert_delay.py)",
      "INTERVAL_MINUTES: '2'" in WORKFLOW and slowest_scan <= 120 and 2 * 60 + slowest_scan <= 5 * 60, str(slowest_scan))
check("every scan asks each search for the postings of the last 20 minutes and upwards only: a list short enough to be read to its end",
      all(o["recent_minutes"] == m.FAST_WINDOW_MINUTES == 20 for o in options) and all(s["hours"] == 1.0 for s in scans))
check("... with a number of seconds that follows the clock, so that LinkedIn is never asked the same question twice and cannot hand out a copy it kept",
      all(o["spread_seconds"] == m.FAST_WINDOW_SPREAD_SECONDS == 1200 for o in options))
check("... the numbers stay below the hour the watcher looks at, and so does the number a search is asked once more with after a copy",
      m.FAST_WINDOW_MINUTES * 60 + 2 * m.FAST_WINDOW_SPREAD_SECONDS <= 3600 and m.FAST_COPY_TOLERANCE_MINUTES >= 2,
      f"{m.FAST_WINDOW_MINUTES} {m.FAST_WINDOW_SPREAD_SECONDS}")
check("a scan is told which cards the earlier scans dealt with", "990" in options[1]["known_ids"] and {"990", "991", "992"} <= options[3]["known_ids"],
      str(sorted(options[3]["known_ids"]))[-80:])
check("... and the note of a list that could not be finished is the same one from scan to scan",
      options[0]["in_progress"] is options[6]["in_progress"] and options[0]["in_progress"] == {})
worth = options[0]["worth_marking"]
check("... and the Easy Apply query is kept for a posting that could still become an alert: its title and its place must fit",
      worth(job(1)) is True and worth(job(1, title="Java Developer")) is False and worth(job(1, location="Pune, Maharashtra, India")) is False,
      f"{worth(job(1))} {worth(job(1, title='Java Developer'))} {worth(job(1, location='Pune, Maharashtra, India'))}")
check("... a card as the search hands it over (no description yet) can be judged that way",
      worth({"job_id": "5", "title": "Python Developer", "company": "Acme", "location": "Hyderabad, Telangana, India", "description": "",
             "workplace_type": "Not specified"}) is True)
check("... and to start with the keyword the scan before it did not reach", [o["first_term"] for o in options] == [0, 1, 2, 3, 4, 5, 6], str([o["first_term"] for o in options]))
check("the watcher takes the proxy kept for fast alerts", m.PROXY_FAST_JOB is True)

scans = run_watcher(8, took=[150.0, 20.0])
check("a scan that took longer than the interval is followed at once; after that the beat is two minutes again",
      [s["at"] for s in scans] == [0.0, 150.0, 270.0, 390.0], str([s["at"] for s in scans]))

slow_description = job(801, description="", company="Slow Description Ltd")
scans = run_watcher(8, found={1: [slow_description], 2: [slow_description], 3: [job(801, company="Slow Description Ltd")]})
handed = [[j["job_id"] for j in s["carried"]] for s in scans]
check("a posting still waiting for its description is handed to the next scan, and again while it waits",
      handed == [[], [], ["801"], ["801"], []], str(handed))
check("... the search is told to pass it over: the scan asks for its description directly",
      "801" in scans[2]["skip_ids"] and "801" in scans[2]["search_options"]["known_ids"] and "801" not in scans[1]["skip_ids"])
check("... once the description has arrived it is judged like any other, and alerted",
      "801" in scans[4]["skip_ids"] and any("Slow Description Ltd" in body for _, body in sent["mail"]), str(len(sent["mail"])))

clear()
scans = run_watcher(8, took=[70.0, 70.0, 20.0], cut={0, 1})
check("a scan whose search ran out of time is followed by the next at once; the two-minute beat returns after it",
      [s["at"] for s in scans] == [0.0, 70.0, 140.0, 260.0, 380.0], str([s["at"] for s in scans]))
scans = run_watcher(4, took=[5.0, 20.0], cut={0})
check("... but never sooner than half a minute after it began, so that scans cannot follow each other without a pause",
      [s["at"] for s in scans] == [0.0, m.FAST_HURRY_GAP_SECONDS, 150.0] and m.FAST_HURRY_GAP_SECONDS == 30, str([s["at"] for s in scans]))

clear()
refused = {"pages": 1, "failed": 1, "next_term": 0}
scans = run_watcher(12, stats=refused)
check("refused by LinkedIn, one watcher of several: it stays, so its candidate is never left unwatched", len(scans) == 7, str(len(scans)))
scans = run_watcher(12, stats=refused, watchers="1")
check("refused twice in a row, the only watcher: it stops, so the next run starts from a new address", len(scans) == 2, str(len(scans)))
scans = run_watcher(12, stats={"pages": 6, "failed": 2, "next_term": 0}, watchers="1")
check("some pages refused, others answered: the watcher carries on", len(scans) == 7, str(len(scans)))

print()
print("ALL PASS" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
