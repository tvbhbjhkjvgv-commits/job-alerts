"""How long an opening waits for its fast alert, measured from the moment LinkedIn's search shows it.

Usage: python tests/test_alert_delay.py [<repo_dir>] [--all]
The whole watcher runs - the real search, the real fetching of descriptions (the concurrent pass
included), the real judging and mailing code - against a stand-in for LinkedIn and on a made-up
clock, so 50 minutes of watching take a few seconds. Nothing is contacted.

The stand-in behaves as LinkedIn's search was measured to (tools/linkedin_pages.py, on a GitHub
runner): a list holds the postings inside the time asked for and no others, ten to a page, in an
order that has nothing to do with their age. And it keeps what it computed: each of its three
data centres answers a question (keyword, seconds asked for, Easy Apply or not) that it has been
asked before with the list it computed then - the cards older by now, and nothing added.

Without --all the cases the 5-minute promise rests on are played and checked. With --all the same
table is printed for harder weather as well (30, 50 and 70 % of requests refused, an address shut
out for minutes, a watcher that repeats its question); those figures are what the README quotes,
and they are not checked.
"""
import asyncio
import importlib.util
import io
import logging
import os
import random
import selectors
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
arguments = [a for a in sys.argv[1:] if not a.startswith("--")]
EVERYTHING = "--all" in sys.argv[1:]
repo_dir = arguments[0] if arguments else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("jmr", os.path.join(repo_dir, "job_match_runner.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.LOG.setLevel(logging.CRITICAL)

failures = []


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f" | {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


SEED = 1
STACK = "Python, Django, React, PostgreSQL, REST APIs, Docker."
KEYWORDS = ["Python Developer", "Backend Developer", "Software Engineer", "Full Stack Developer", "AI Engineer"]
BUSY = "Software Engineer"   # in the "busy" cases this keyword gets a posting a minute
DEAD = "10.0.0.1"            # the proxy that cannot be reached, in the case that has one
CENTRES = 3                  # LinkedIn's data centres, each with the lists it has computed (three answered the measurement)


class World:
    """The stand-in for LinkedIn, and the clock."""
    now = 0.0
    rng = random.Random(SEED)
    posts = []            # {"id", "at": when it was posted, "shown": from when the search shows it, "keywords", "easy"}
    alerted = {}          # job id -> the moment its alert went out
    requests = 0
    refused = 0
    refuse_direct = 0.0   # share of requests refused from the runner's own address
    refuse_proxy = 0.0    # ... and from a proxy
    shut_out_until = -1.0  # until then the runner's own address is refused outright
    dead_proxy = False    # the first proxy of the list cannot be reached
    allowance = None      # (requests at a stretch, requests a minute) LinkedIn allows one address, or None: no such limit
    left = {}             # (address, kind of request) -> [requests it may still make, as of when]
    kept = {}             # (data centre, keyword, Easy Apply?, seconds asked for) -> the list as computed when first asked there
    minute = 0            # the minute on the wall when the watch begins, counted as the script counts it
    runner = 0            # every workflow run is a new runner, with an address of its own
    searches = 0          # result pages asked for (the other requests are for descriptions)


def within_allowance(proxy, url):
    """LinkedIn counts the requests of an address, searches and postings apart, and refuses what is over."""
    if World.allowance is None:
        return True
    at_a_stretch, a_minute = World.allowance
    key = (proxy or f"runner {World.runner}", "posting" if "/jobPosting/" in url else "search")
    left, since = World.left.get(key, (float(at_a_stretch), World.now))
    left = min(float(at_a_stretch), left + (World.now - since) * a_minute / 60.0)
    World.left[key] = (left - 1.0 if left >= 1.0 else left, World.now)
    return left >= 1.0


def card(post):
    minutes = max(0, int((World.now - post["at"]) // 60))
    posted = "Just now" if minutes == 0 else f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    return (
        f'<li><div class="base-card job-search-card" data-entity-urn="urn:li:jobPosting:{post["id"]}">'
        f'<a class="base-card__full-link" href="https://in.linkedin.com/jobs/view/x-at-co-{post["id"]}?position=1"></a>'
        f'<h3 class="base-search-card__title">Python Developer</h3><h4 class="base-search-card__subtitle">Company {post["id"]}</h4>'
        f'<span class="job-search-card__location">Hyderabad, Telangana, India</span>'
        f'<time class="job-search-card__listdate" datetime="2020-01-01">{posted}</time></div></li>'
    )


def answer(url, proxy):
    """(status, text) of one request at the present moment. Raises OSError for the proxy that is down."""
    World.requests += 1
    World.searches += "/jobPosting/" not in url
    if proxy and World.dead_proxy and DEAD in proxy:
        raise OSError("the proxy cannot be reached")
    share = World.refuse_proxy if proxy else World.refuse_direct
    if (not proxy and World.now < World.shut_out_until) or World.rng.random() < share or not within_allowance(proxy, url):
        World.refused += 1
        return 429, ""
    if "/jobPosting/" in url:
        job_id = url.rsplit("/", 1)[1]
        return 200, f'<div class="show-more-less-html__markup"><p>2-4 years of experience in {STACK} Work mode: Hybrid. Ref {job_id}</p></div>'
    q = parse_qs(urlsplit(url).query)
    keyword, start, easy = q["keywords"][0], int(q["start"][0]), q.get("f_AL") == ["true"]
    within = float(q["f_TPR"][0][1:])   # "r1800": the postings of the last 1800 seconds
    question = (World.rng.randrange(CENTRES), keyword, easy, q["f_TPR"][0])   # whichever data centre the request reaches
    if question not in World.kept:
        live = [p for p in World.posts if p["shown"] <= World.now and World.now - p["at"] < within and keyword in p["keywords"] and (p["easy"] or not easy)]
        live.sort(key=lambda p: p["place"])  # LinkedIn's order: not by age, and the same from request to request
        World.kept[question] = live      # ... and the same list whenever this question comes back
    return 200, "".join(card(p) for p in World.kept[question][start:start + 10])


class Response:
    def __init__(self, status, text=""):
        self.status_code, self.text, self.headers = status, text, {}


class Session:
    """Stands in for requests.Session: the search, and the descriptions asked for one at a time."""

    def get(self, url, **kwargs):
        proxy = (kwargs.get("proxies") or {}).get("https")
        try:
            World.now += 0.35  # the request itself
            return Response(*answer(url, proxy))
        except OSError:
            World.now += 3.0   # a proxy that is down costs the time it takes to notice
            raise m.requests.exceptions.ProxyError("Cannot connect to proxy") from None

    def close(self):
        pass


# ---- the descriptions asked for all at once (aiohttp), on the same made-up clock --------------------
class _SkipAhead(selectors.SelectSelector):
    """Where the event loop would wait for a timer, the made-up clock jumps to it."""

    def select(self, timeout=None):
        if timeout and timeout > 0:
            World.now += timeout
        return super().select(0)


def run_on_made_up_clock(coroutine):
    loop = asyncio.SelectorEventLoop(_SkipAhead())
    loop.time = lambda: World.now
    try:
        return loop.run_until_complete(coroutine)
    finally:
        loop.close()


class _AsyncResponse:
    def __init__(self, status, text):
        self.status, self._text = status, text

    async def text(self):
        return self._text


class _AsyncRequest:
    def __init__(self, url, proxy):
        self.url, self.proxy = url, proxy

    async def __aenter__(self):
        try:
            result = answer(self.url, self.proxy)
        except OSError:
            await asyncio.sleep(3.0)
            raise
        await asyncio.sleep(0.35)
        return _AsyncResponse(*result)

    async def __aexit__(self, *exc):
        return False


class FakeAiohttp:
    class ClientTimeout:
        def __init__(self, **kwargs):
            pass

    class TCPConnector:
        def __init__(self, **kwargs):
            pass

    class ClientSession:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def get(self, url, **kwargs):
            return _AsyncRequest(url, kwargs.get("proxy"))


def sent(subject, body, attachment=None):
    for post in World.posts:
        if post["id"] not in World.alerted and f"jobs/view/{post['id']}/" in body:
            World.alerted[post["id"]] = World.now
    return True


def sleep(seconds):
    World.now += max(0.0, seconds)


m.requests.Session = Session
m.aiohttp, m.HAS_AIOHTTP = FakeAiohttp, True
asyncio.run = run_on_made_up_clock
m.time.monotonic = lambda: World.now
m.time.sleep = sleep
m._clock_minute = lambda: World.minute + int(World.now // 60)   # the clock on the wall moves with the made-up one
SPREAD = m.FAST_WINDOW_SPREAD_SECONDS
m.send_gmail = sent
m.send_push_notification = lambda *a, **k: True
m.create_github_issue = lambda *a, **k: ""
m.SEARCH_TERMS = list(KEYWORDS)
PROXY_ENV = ("LINKEDIN_PROXIES", "LINKEDIN_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy",
             "all_proxy", "PROXY_SLOT", "PROXY_RESERVED", "LINKEDIN_DIRECT_FALLBACK")


def watch(label, refuse_direct=0.0, refuse_proxy=0.0, proxies=0, runs=2, per_hour=40, shut_out=0.0, dead_proxy=False, busy=False, late=(),
          allowance=None, minute=600, same_question=False):
    """Play `runs` workflow runs of 25 minutes. Returns the waits (seconds) of the openings shown while watched.

    late: openings that LinkedIn shows late, as (shown at second, minutes old by then); their waits come back in a second list.
    minute: the minute on the wall when the watch begins; the seconds the watcher asks for follow it.
    same_question: the watcher asks for the same number of seconds every time, as it did before this was measured.
    """
    World.now, World.posts, World.alerted, World.requests, World.refused = 0.0, [], {}, 0, 0
    World.allowance, World.left, World.runner, World.searches, World.kept, World.minute = allowance, {}, 0, 0, {}, minute
    m.FAST_WINDOW_SPREAD_SECONDS = 0 if same_question else SPREAD
    World.rng = random.Random(SEED)
    random.seed(SEED)  # the script's own jitter: a case gives the same figures whichever cases ran before it
    World.refuse_direct, World.refuse_proxy, World.shut_out_until, World.dead_proxy = refuse_direct, refuse_proxy, -1.0, dead_proxy
    work = Path(tempfile.mkdtemp(prefix="alert_delay_"))
    m.DATA_DIR, m.FAST_STATE_FILE, m.REPORT_DIR = work, work / "state.json", work / "reports"
    for name in PROXY_ENV:
        os.environ.pop(name, None)
    os.environ["GITHUB_ACTIONS"] = "true"   # as on a runner: the runner's own address is the last link of the chain
    if proxies:
        os.environ["LINKEDIN_PROXIES"] = "\n".join(f"10.0.0.{n}:8000" for n in range(1, proxies + 1))
        os.environ["PROXY_SLOT"], os.environ["PROXY_RESERVED"] = "0", "1"
    os.environ["FAST_WATCHERS"] = "2"       # one watcher of two: it stays to the end of its run

    # An hour of postings is there when the watch begins; new ones arrive all through it.
    total = runs * 26 * 60
    serial = [4471000000]

    def post(at, keywords, shown=None):
        serial[0] += 1
        World.posts.append({"id": str(serial[0]), "at": at, "shown": at if shown is None else shown,
                            "easy": World.rng.random() < 0.3, "keywords": keywords, "place": World.rng.random()})
        return World.posts[-1]["id"]

    at = -3600.0
    while at < total:
        post(at, World.rng.sample(KEYWORDS, World.rng.choice([1, 1, 2])))
        at += World.rng.expovariate(per_hour / 3600.0)
    if busy:
        for minute in range(-60, total // 60):
            post(minute * 60.0 + 7, [BUSY])
    late_ids = [post(shown - minutes * 60.0, [BUSY], shown=float(shown)) for shown, minutes in late]

    for _ in range(runs):
        m._CHAINS.clear()                    # a new run is a new runner: only the state file is carried over
        World.runner += 1
        m.ProxyChain._unreachable.clear()
        if shut_out:
            World.shut_out_until = World.now + shut_out
        sys.argv = ["job_match_runner.py", "--fast-alert", "--source", "guest", "--hours", "1", "--watch-minutes", "25", "--interval-minutes", "2"]
        m.run()
        World.now += 35.0                    # the next run starts

    end = World.now
    new = [p for p in World.posts if 0 <= p["shown"] < end - 600 and p["id"] not in late_ids]   # the last ten minutes are left out
    waits = sorted(World.alerted[p["id"]] - p["shown"] for p in new if p["id"] in World.alerted)
    never = sum(1 for p in new if p["id"] not in World.alerted)
    shown_at = {p["id"]: p["shown"] for p in World.posts}
    late_waits = [World.alerted[i] - shown_at[i] if i in World.alerted else None for i in late_ids]

    def at_share(share):
        return waits[min(len(waits) - 1, int(share * len(waits)))] / 60 if waits else float("nan")

    in_time = sum(1 for w in waits if w <= 300)
    print(f"  {label:<58} openings {len(new):3d}  never alerted {never}  median {at_share(0.5):4.1f}  nine in ten {at_share(0.9):4.1f}  "
          f"slowest {waits[-1] / 60 if waits else float('nan'):4.1f} min  within 5 min: {in_time}/{len(new)}  "
          f"requests {World.requests} ({World.refused} refused), {World.searches / (end / 60):.1f} result pages a minute")
    return {"waits": waits, "never": never, "in_time": in_time, "count": len(new), "late": late_waits,
            "pages_a_minute": World.searches / (end / 60), "refused": World.refused, "requests": World.requests}


print("Each case: two workflow runs of 25 minutes, about 40 new openings an hour over five keywords.")
calm = watch("LinkedIn answers every request")
check("LinkedIn answers: every opening is alerted within 5 minutes of being shown", calm["never"] == 0 and calm["waits"] and calm["waits"][-1] <= 300,
      f"slowest {calm['waits'][-1] / 60:.1f} min" if calm["waits"] else "none")
check("... most of them within one scan interval", calm["waits"] and calm["waits"][len(calm["waits"]) // 2] <= 120)

proxied = watch("3 proxies; the runner's own address refused throughout", refuse_direct=1.0, refuse_proxy=0.05, proxies=3)
check("with proxies, a runner whose own address is refused throughout loses nothing: every alert within 5 minutes",
      proxied["never"] == 0 and proxied["waits"] and proxied["waits"][-1] <= 300, f"slowest {proxied['waits'][-1] / 60:.1f} min" if proxied["waits"] else "none")

broken = watch("3 proxies, the watcher's own one cannot be reached", refuse_direct=1.0, refuse_proxy=0.05, proxies=3, dead_proxy=True)
check("a watcher whose own proxy is down moves to the next one: every alert within 5 minutes",
      broken["never"] == 0 and broken["waits"] and broken["waits"][-1] <= 300, f"slowest {broken['waits'][-1] / 60:.1f} min" if broken["waits"] else "none")

half = watch("no proxies, half of all requests refused", refuse_direct=0.5)
check("no proxies and half of all requests refused: no opening is lost, and at least four in five are still alerted within 5 minutes",
      half["never"] == 0 and half["in_time"] >= 0.8 * half["count"], f"{half['in_time']}/{half['count']}, never {half['never']}")

# LinkedIn shows two openings late, somewhere in a busy list: one 12 minutes old, one 40 minutes old.
busy = watch("a keyword with a posting a minute; two openings shown late", busy=True, late=[(600, 12), (900, 40)])
recent, old = busy["late"]
check("an opening shown late, 12 minutes old and somewhere in a list of thirty: alerted within 5 minutes, because the list is read to its end",
      recent is not None and recent <= 300, str(recent))
check("an opening first shown when it is 40 minutes old is beyond the minutes the fast alert asks for: it is left to the hourly report",
      old is None, str(old))
check("... and the busy keyword's other openings are alerted within 5 minutes all the same", busy["never"] == 0 and busy["waits"][-1] <= 300,
      f"slowest {busy['waits'][-1] / 60:.1f} min")

# What the first live runs met: an address that LinkedIn allows only so many requests in a while,
# and refuses when it asks for more. The watcher must find the pace that is allowed, not hammer.
limited = watch("no proxies; the address is allowed 3 requests a minute", allowance=(15, 3))
check("an address allowed 3 requests a minute (15 at a stretch): every opening is alerted within 5 minutes all the same",
      limited["never"] == 0 and limited["waits"] and limited["waits"][-1] <= 300, f"slowest {limited['waits'][-1] / 60:.1f} min" if limited["waits"] else "none")
check("... and the watcher settles near what is allowed: fewer than half of its requests are refused",
      limited["refused"] < 0.45 * limited["requests"], f"{limited['refused']} of {limited['requests']}")
quiet = watch("the same in a quiet city (15 openings an hour)", allowance=(15, 3), per_hour=15)
check("... in a quiet city fewer than a quarter are refused, and it asks for fewer than five result pages a minute",
      quiet["never"] == 0 and quiet["refused"] < 0.25 * quiet["requests"] and quiet["pages_a_minute"] < 5,
      f"{quiet['refused']} of {quiet['requests']}, {quiet['pages_a_minute']:.1f} a minute")

# LinkedIn keeps the list it computed for a question. The watcher's numbers of seconds follow the
# clock, so it is answered afresh - also where the numbers begin again, a quarter of an hour into
# this watch. A watcher that repeated its question would read the copies and send next to nothing.
turning = watch("the numbers of seconds begin again during the watch", minute=1185)
check("where the watcher's numbers of seconds begin again (from 40 minutes back to 20), every opening is alerted within 5 minutes all the same",
      turning["never"] == 0 and turning["waits"] and turning["waits"][-1] <= 300, f"slowest {turning['waits'][-1] / 60:.1f} min" if turning["waits"] else "none")
repeated = watch("the same question every scan, as the watcher did at first", same_question=True)
check("a watcher that asked the same question every scan would be handed the copies LinkedIn keeps: most openings would get no alert in time",
      repeated["in_time"] < 0.5 * repeated["count"], f"{repeated['in_time']}/{repeated['count']}")

if EVERYTHING:
    print("\nHarder weather (not checked):")
    watch("no proxies, 30% of requests refused", refuse_direct=0.3, runs=4)
    watch("no proxies, 50% refused", refuse_direct=0.5, runs=4)
    watch("no proxies, 70% refused", refuse_direct=0.7, runs=4)
    watch("no proxies, shut out for the first 6 minutes of every run", refuse_direct=0.2, shut_out=360.0, runs=4)
    watch("3 proxies that are refused 60% of the time themselves", refuse_direct=0.7, refuse_proxy=0.6, proxies=3, runs=4)
    print("An address that is allowed only so many requests (15 at a stretch, then so many a minute):")
    for a_minute in (6, 4, 3, 2, 1.5, 1):
        watch(f"no proxies, {a_minute} requests a minute allowed", allowance=(15, a_minute), runs=4)
    watch("quiet city (15 openings an hour), 3 a minute allowed", allowance=(15, 3), per_hour=15, runs=4)
    watch("3 proxies, each allowed 3 a minute; own address 2", allowance=(15, 3), proxies=3, runs=4)
    watch("busy keyword (a posting a minute), 3 a minute allowed", allowance=(15, 3), busy=True, runs=4)
    print("The seconds asked for at their most (40 minutes) and at their least (20):")
    watch("lists of the last 39 to 40 minutes, 2 a minute allowed", allowance=(15, 2), minute=1050, runs=4)
    watch("lists of the last 20 to 22 minutes, 2 a minute allowed", allowance=(15, 2), minute=0, runs=4)

print()
print("ALL PASS" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
