"""Offline checks of how LinkedIn is asked: the proxy chains, the time limits, and the fast alert's half-hour searches.

Usage: python tests/test_linkedin_requests.py [<repo_dir>]   (default: the folder above tests/)
LinkedIn is not contacted. Requests go to stand-in sessions, and in the last part to three small
servers started on this machine (127.0.0.1) that play a web page and the proxies in front of it.
"""
import base64
import importlib.util
import io
import logging
import os
import random
import re
import socket
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
repo_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("jmr", os.path.join(repo_dir, "job_match_runner.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

failures = []
TINY = 1e-6  # the made-up clock adds up floating-point seconds
HISTORIES = int(os.environ.get("TEST_HISTORIES", "150"))  # made-up histories of a watcher that part 7 plays through


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f" | {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


# Everything the script logs while these checks run. The log on GitHub is public, so at the end
# none of it may hold a proxy's address, user name or password.
class Recorder(logging.Handler):
    lines = []        # cleared before a check that reads it
    everything = []   # never cleared

    whole = logging.Formatter("%(message)s")   # the message, and under it the traceback when one is logged

    def emit(self, record):
        Recorder.lines.append(record.getMessage())
        Recorder.everything.append(Recorder.whole.format(record))


m.LOG.addHandler(Recorder())
SECRETS = ["10.1.1.", "10.9.9.9", "user1", "secret1", "user2", "secret2", "user3", "p@ss", "p%40ss", "127.0.0.1:"]

PROXY_1 = "http://user1:secret1@10.1.1.1:8001"
PROXY_2 = "http://user2:secret2@10.1.1.2:8002"
PROXY_3 = "socks5://10.1.1.3:1080"
POOL_TEXT = f"""
# three proxies, written the three ways people have them
{PROXY_1}
10.1.1.2:8002:user2:secret2
{PROXY_3}
"""


class FakeTime:
    """A clock that only moves when the script sleeps, so that waits can be measured exactly."""

    def __init__(self, start=5000.0, minute=0):
        self.start = start
        self.minute = minute   # the minute on the wall when the clock starts, counted as the script counts it

    def __enter__(self):
        self.real = (m.time.monotonic, m.time.sleep, m.random.uniform, m._clock_minute)
        self.now = self.began = self.start
        self.slept = []
        m.time.monotonic = lambda: self.now
        m.time.sleep = self.sleep
        m.random.uniform = lambda low, high: low  # no jitter: every wait is its shortest
        m._clock_minute = lambda: self.minute + int(self.passed // 60)   # the clock on the wall moves with the made-up one
        return self

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += max(0.0, seconds)

    @property
    def passed(self):
        return self.now - self.began

    def __exit__(self, *exc):
        m.time.monotonic, m.time.sleep, m.random.uniform, m._clock_minute = self.real


class FakeResponse:
    def __init__(self, status=200, text="", headers=None):
        self.status_code, self.text, self.headers = status, text, headers or {}


class Net:
    """Stands in for the network: answer(proxy, url) decides each request, calls remembers them."""
    answer = None
    calls = []


class FakeSession:
    def get(self, url, **kwargs):
        proxy = (kwargs.get("proxies") or {}).get("https")
        Net.calls.append((proxy, url))
        result = Net.answer(proxy, url)
        if isinstance(result, Exception):
            raise result
        return result

    def close(self):
        pass


REAL_SESSION = m.requests.Session
m.requests.Session = FakeSession
PROXY_ENV = ("LINKEDIN_PROXIES", "LINKEDIN_PROXY", "PROXY_SLOT", "PROXY_RESERVED", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY",
             "https_proxy", "http_proxy", "all_proxy", "LINKEDIN_DIRECT_FALLBACK", "GITHUB_ACTIONS")


def setup(answer=None, fast=False, **env):
    """Start from nothing: no chains built, only the given settings, and a network that answers as told."""
    for name in PROXY_ENV:
        os.environ.pop(name, None)
    os.environ["GITHUB_ACTIONS"] = "true"   # as on a runner, where the runner's own address ends every chain
    for name, value in env.items():
        os.environ[name] = str(value)
    m._CHAINS.clear()
    m.ProxyChain._unreachable.clear()
    m.PROXY_FAST_JOB = fast
    m.SEARCH_STATS.update(pages=0, failed=0, next_term=0, cut=0)
    m.SEARCH_SEEN.clear()
    Net.answer, Net.calls = answer, []


def card(job_id, posted="5 minutes ago", title="Python Developer"):
    return (
        f'<li><div class="base-card job-search-card" data-entity-urn="urn:li:jobPosting:{job_id}">'
        f'<a class="base-card__full-link" href="https://in.linkedin.com/jobs/view/python-developer-at-acme-{job_id}?position=1"></a>'
        f'<h3 class="base-search-card__title">{title}</h3><h4 class="base-search-card__subtitle">Acme</h4>'
        f'<span class="job-search-card__location">Hyderabad, Telangana, India</span>'
        f'<time class="job-search-card__listdate" datetime="2020-01-01">{posted}</time></div></li>'
    )


def asked(url):
    """(keyword, Easy Apply only?, first result, newest first?) of one search request."""
    q = parse_qs(urlsplit(url).query)
    return q["keywords"][0], q.get("f_AL") == ["true"], int(q["start"][0]), q.get("sortBy") == ["DD"]


def window(url):
    """The time a search request asks for, as LinkedIn takes it: "r1800" is the last 1800 seconds."""
    return parse_qs(urlsplit(url).query)["f_TPR"][0]


class Board:
    """A stand-in for LinkedIn's search: for each keyword its postings in the order they are listed
    (which, as on LinkedIn, need not be their order of age), ten to a page. A request is answered
    with the postings that are inside the time it asks for.
    """

    def __init__(self, posts):
        self.posts = posts            # keyword -> [(job id, minutes since posted, Easy Apply?)]
        self.refuse = lambda proxy, url: False

    def answer(self, proxy, url):
        if self.refuse(proxy, url):
            return FakeResponse(429)
        keyword, easy, start, _ = asked(url)
        within = int(window(url)[1:]) / 60
        rows = [row for row in self.posts.get(keyword, []) if (row[2] or not easy) and row[1] < within][start:start + 10]
        return FakeResponse(200, "".join(card(job_id, f"{minutes} minutes ago") for job_id, minutes, _ in rows))


def search(**more):
    options = dict(hours=1, target_count=0, delay=0, keywords_list=["Python Developer"], locations_list=["Hyderabad"], empty_pages_to_stop=1)
    options.update(more)
    return m.scrape_linkedin_guest_jobs(**options)


# --- 1. reading the list of proxies ----------------------------------------------------------------
READ = [
    ("http://user1:secret1@10.1.1.1:8001", "http://user1:secret1@10.1.1.1:8001"),
    ("10.1.1.1:8001", "http://10.1.1.1:8001"),
    ("user1:secret1@10.1.1.1:8001", "http://user1:secret1@10.1.1.1:8001"),
    ("10.1.1.1:8001:user1:secret1", "http://user1:secret1@10.1.1.1:8001"),
    ("10.1.1.1:8001:user1:p@ss:w/1", "http://user1:p%40ss%3Aw%2F1@10.1.1.1:8001"),
    ("gate.proxyseller.net:9000:name-country-in:pw", "http://name-country-in:pw@gate.proxyseller.net:9000"),
    ("socks5://10.1.1.3:1080", "socks5://10.1.1.3:1080"),
    ("SOCKS5H://user:pw@10.1.1.3:1080", "SOCKS5H://user:pw@10.1.1.3:1080"),
    ("https://10.1.1.4", "https://10.1.1.4"),
    ("  10.1.1.1:8001  ", "http://10.1.1.1:8001"),
    ("user1:12#x@10.1.1.1:8001", "http://user1:12%23x@10.1.1.1:8001"),
    ("http://user1:a/b?c#d@10.1.1.1:8001", "http://user1:a%2Fb%3Fc%23d@10.1.1.1:8001"),
    ("http://user1:p@ss@10.1.1.1:8001", "http://user1:p%40ss@10.1.1.1:8001"),
    ("http://user1:p%40ss@10.1.1.1:8001/", "http://user1:p%40ss@10.1.1.1:8001"),
    ("http://user1@10.1.1.1:8001", "http://user1@10.1.1.1:8001"),
    ("socks5://[2001:db8::1]:1080", "socks5://[2001:db8::1]:1080"),
]
for text, wanted in READ:
    check(f"a proxy is read: {text.strip()}", m._proxy_url(text) == wanted, str(m._proxy_url(text)))
for text in ["", "none", "NULL", "host:port", "user:pass@host:port", "proxy.example.com:8080", "justaword", "10.1.1.1",
             "10.1.1.1:port", "10.1.1.1:99999", "ftp://10.1.1.1:21", "http://", None,
             "http://10.1.1.1:8001/some/page", "http://:secret1@10.1.1.1:8001", "10.1.1.1:8001?x=1", "http://10.1.1.1:80 80"]:
    check(f"not a proxy: {text!r}", m._proxy_url(text) is None, str(m._proxy_url(text)))

setup()
pool = m.proxy_pool(POOL_TEXT)
check("the list: one per line, comments and blank lines skipped, every way of writing understood",
      pool == [PROXY_1, PROXY_2, PROXY_3], str(len(pool)))
check("the list: blanks separate too, and a proxy given twice counts once",
      m.proxy_pool(f"{PROXY_1}  10.1.1.2:8002:user2:secret2\t{PROXY_3}\n{PROXY_1}") == [PROXY_1, PROXY_2, PROXY_3])
check("the list: a comma is part of a password, not a separator",
      m.proxy_pool("10.1.1.2:8002:user2:sec,ret") == ["http://user2:sec%2Cret@10.1.1.2:8002"], str(len(m.proxy_pool("10.1.1.2:8002:user2:sec,ret"))))
Recorder.lines.clear()
check("the list: an entry that is not a proxy is left out, the others stay",
      m.proxy_pool(f"{PROXY_1}\n10.1.1.2:8002,10.1.1.3:8003\nnot-a-proxy") == [PROXY_1], str(Recorder.lines))
check("the list: the warning counts the bad entries and quotes none of them",
      any("2 entries" in line for line in Recorder.lines) and not any("8003" in line or "not-a-proxy" in line for line in Recorder.lines),
      str(Recorder.lines))
os.environ["LINKEDIN_PROXIES"] = POOL_TEXT
check("the list comes from the LINKEDIN_PROXIES secret", m.proxy_pool() == [PROXY_1, PROXY_2, PROXY_3])
check("no secret, no list", (os.environ.pop("LINKEDIN_PROXIES"), m.proxy_pool())[1] == [])

# --- 2. which proxies a job uses, and in which order -----------------------------------------------
check("no proxies: nothing to use", m.proxy_order(0, 3, 2, fast=True) == [] and m.proxy_order(0, 0) == [])
check("watcher 0 of 3, six proxies: its own, then the shared ones, then the other watchers'",
      m.proxy_order(6, 0, 3, fast=True) == [0, 3, 4, 5, 1, 2], str(m.proxy_order(6, 0, 3, fast=True)))
check("watcher 1 of 3: its own is the second", m.proxy_order(6, 1, 3, fast=True) == [1, 4, 5, 3, 2, 0], str(m.proxy_order(6, 1, 3, fast=True)))
check("watcher 2 of 3: its own is the third", m.proxy_order(6, 2, 3, fast=True)[0] == 2)
check("hourly jobs: only the proxies no watcher owns, each starting at its own",
      [m.proxy_order(6, slot, 3) for slot in range(4)] == [[3, 4, 5], [4, 5, 3], [5, 3, 4], [3, 4, 5]],
      str([m.proxy_order(6, slot, 3) for slot in range(4)]))
check("fewer proxies than watchers: the watchers share them, the hourly jobs get none",
      [m.proxy_order(2, slot, 3, fast=True)[0] for slot in range(3)] == [0, 1, 0] and m.proxy_order(2, 0, 3) == [])
check("no watcher at all: the hourly jobs use every proxy", m.proxy_order(3, 1, 0) == [1, 2, 0], str(m.proxy_order(3, 1, 0)))
check("a watcher started by hand, with nothing kept for it: every proxy, from its own number on",
      m.proxy_order(3, 4, 0, fast=True) == [1, 2, 0], str(m.proxy_order(3, 4, 0, fast=True)))
sound = True
for count in range(1, 8):
    for reserved in range(0, 9):
        kept = min(reserved, count)
        starts = [m.proxy_order(count, slot, reserved, fast=True)[0] for slot in range(kept)]
        sound = sound and len(set(starts)) == kept  # as many different first proxies as there are watchers (and proxies)
        for slot in range(0, 10):
            watcher, hourly = m.proxy_order(count, slot, reserved, fast=True), m.proxy_order(count, slot, reserved)
            sound = sound and sorted(watcher) == list(range(count))             # a watcher can reach every proxy, each once
            sound = sound and sorted(hourly) == list(range(kept, count))         # an hourly job never touches a watcher's proxy
            sound = sound and (not kept or watcher[0] == slot % kept)
check("every size of list and number of watchers: the orders are complete, without repeats, and keep the watchers' proxies apart", sound)

# --- 3. a chain: rest, move on, come back ----------------------------------------------------------
with FakeTime() as clock:
    chain = m.ProxyChain(["http://a.test:1", "http://b.test:2"])
    check("a chain ends with the runner's own address", len(chain) == 3 and chain.links[-1] is None
          and chain.names == ["proxy 1", "proxy 2", m.ProxyChain.DIRECT], str(chain.names))
    check("it starts at its first link", chain.next_link() == (0, 0.0))
    chain.refused(0, 10)
    check("a refused link rests and the next one is used at once", chain.next_link() == (1, 0.0))
    chain.refused(1, 20)
    check("... and then the runner's own address", chain.next_link() == (2, 0.0))
    chain.refused(2, 30)
    check("every link resting: wait for the one that is rested first", chain.next_link() == (0, 10.0), str(chain.next_link()))
    check("refusals in a row are counted over all links", chain.refusals == 3 and chain.streak(0) == 1)
    clock.now += 10
    check("a rested link is used again, so the job goes back to the front of its chain", chain.next_link() == (0, 0.0))
    chain.worked(0)
    check("an answer ends the run of refusals", chain.refusals == 0 and chain.streak(0) == 0)
    chain.failed(0)
    check("a proxy that could not be reached rests half a minute", chain.next_link() == (1, 10.0) and 29 < chain.rests_until(0) - clock.now <= 30,
          f"{chain.next_link()} {chain.rests_until(0) - clock.now:.0f}s")
    clock.now += 31
    chain.failed(0)
    clock.now += 500
    check("... and ten minutes after failing twice in a row", chain.next_link()[0] == 1 and chain.rests_until(0) - clock.now > 90, str(chain.next_link()))
    alone = m.ProxyChain()
    alone.failed(0, 5)
    check("the runner's own address has no such long rest: only the wait it is given", alone.next_link() == (0, 5.0), str(alone.next_link()))

# --- 4. each job's own chain -----------------------------------------------------------------------
setup()
check("nothing set: the runner's own address only", m.linkedin_chain().links == [None])
setup(LINKEDIN_PROXY="10.9.9.9:3128")
check("the single proxy of before still works, with the runner's own address behind it",
      m.linkedin_chain().links == ["http://10.9.9.9:3128", None], str(len(m.linkedin_chain())))
setup(LINKEDIN_PROXIES=POOL_TEXT, LINKEDIN_PROXY="10.9.9.9:3128", PROXY_SLOT=1, PROXY_RESERVED=2, fast=True)
check("fast alert, watcher 1 of 2, three proxies: proxy 2 first, then the shared one, then the other watcher's",
      m.linkedin_chain().names == ["proxy 2", "proxy 3", "proxy 1", m.ProxyChain.DIRECT]
      and m.linkedin_chain().links == [PROXY_2, PROXY_3, PROXY_1, None], str(m.linkedin_chain().names))
setup(LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=5, PROXY_RESERVED=2)
check("hourly job: only the proxy no watcher owns", m.linkedin_chain().names == ["proxy 3", m.ProxyChain.DIRECT], str(m.linkedin_chain().names))
setup(LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=0, PROXY_RESERVED=3)
Recorder.lines.clear()
check("hourly job when the watchers hold every proxy: the runner's own address, and the log says so",
      m.linkedin_chain().links == [None] and any("kept for the fast alert" in line for line in Recorder.lines), str(Recorder.lines))
setup(LINKEDIN_PROXIES=POOL_TEXT)
first = m.linkedin_chain().names
setup(LINKEDIN_PROXIES=POOL_TEXT)
check("started by hand, without a number: the same chain every time", m.linkedin_chain().names == first and len(first) == 4, str(first))
searching, reading = m.linkedin_chain(None, "search"), m.linkedin_chain(None, "posting")
searching.refused(0, 500)
check("searching and reading a posting keep separate accounts: a refused search does not rest the other",
      searching is not reading and reading.links == searching.links and reading.next_link() == (0, 0.0) and searching.next_link()[0] == 1)
check("one chain per kind of request, built once", m.linkedin_chain(None, "search") is searching)
with FakeTime() as clock:
    searching.failed(1, 0)
    check("... but a proxy that cannot be reached is left alone by both", reading.rests_until(1) - clock.now == 30 and searching.rests_until(1) - clock.now == 30,
          f"{reading.rests_until(1) - clock.now:.0f}s")
    reading.worked(1)
    check("... until either of them gets an answer through it", searching.rests_until(1) <= clock.now)

setup(LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=0, PROXY_RESERVED=0, GITHUB_ACTIONS="")
Recorder.lines.clear()
check("on a machine that is not a GitHub runner, a job with proxies keeps to them: its own address is not in the chain",
      m.linkedin_chain().links == [PROXY_1, PROXY_2, PROXY_3] and any("own address is not used" in line for line in Recorder.lines), str(Recorder.lines))
setup(LINKEDIN_PROXY="10.9.9.9:3128", GITHUB_ACTIONS="")
check("... the same with the single proxy of before", m.linkedin_chain().links == ["http://10.9.9.9:3128"])
setup(LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=0, PROXY_RESERVED=3, GITHUB_ACTIONS="")
check("... and an hourly job there whose proxies are all kept for watchers uses them all the same", m.linkedin_chain().links == [PROXY_1, PROXY_2, PROXY_3])
setup(LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=0, PROXY_RESERVED=0, GITHUB_ACTIONS="", LINKEDIN_DIRECT_FALLBACK="1")
check("... unless LINKEDIN_DIRECT_FALLBACK=1 allows the own address", m.linkedin_chain().links == [PROXY_1, PROXY_2, PROXY_3, None])
setup(GITHUB_ACTIONS="")
check("... and with no proxy set, the own address is all there is", m.linkedin_chain().links == [None])
setup(lambda proxy, url: m.requests.exceptions.ProxyError("down"), LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=0, PROXY_RESERVED=0, GITHUB_ACTIONS="")
with FakeTime() as clock:
    found = [m.scrape_linkedin_guest_jobs(hours=1, target_count=0, delay=0, keywords_list=["Python Developer"], locations_list=["Hyderabad"], budget_seconds=60)
             for _ in range(2)]
check("every proxy down and no own address to fall back on: each is tried twice, half a minute apart, and then left alone",
      found == [[], []] and [proxy for proxy, _ in Net.calls] == [PROXY_1, PROXY_2, PROXY_3] * 2 and 30 <= clock.passed < 31, f"{len(Net.calls)} {clock.passed:.1f}s")
check("... and nothing is asked from this machine's own address", all(proxy is not None for proxy, _ in Net.calls))

# --- 5. a search through the chain -----------------------------------------------------------------
PAGE = card(4470000001, "12 minutes ago") + card(4470000002, "40 minutes ago")


def first_page_only(proxy, url):
    return FakeResponse(200, PAGE if "f_AL=true" not in url and url.endswith("start=0") else "")


setup(lambda proxy, url: FakeResponse(429) if proxy == PROXY_1 else first_page_only(proxy, url),
      LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=0, PROXY_RESERVED=0)
with FakeTime() as clock:
    found = search()
check("proxy 1 refuses: the search goes on through proxy 2 and finds the jobs", [j["job_id"] for j in found] == ["4470000001", "4470000002"],
      str([j["job_id"] for j in found]))
check("... proxy 1 was asked once and then left alone", [proxy for proxy, _ in Net.calls].count(PROXY_1) == 1 and Net.calls[0][0] == PROXY_1
      and all(proxy == PROXY_2 for proxy, _ in Net.calls[1:]), str(len(Net.calls)))
check("... and nothing waited: the only pauses are the short ones between two pages", max(clock.slept) < 1 and clock.passed < 3, str(clock.slept))
check("the hourly search through proxies: Easy Apply first, no sorting asked for",
      asked(Net.calls[1][1])[1] is True and not any(asked(url)[3] for _, url in Net.calls), str([asked(u) for _, u in Net.calls]))

hourly = Board({"Python Developer": [(4470000500 + n, 3 * n + 3, n % 4 == 0) for n in range(14)]})
setup(hourly.answer)
with FakeTime() as clock:
    found = search(empty_pages_to_stop=2)
check("the hourly search without proxies, request by request: Easy Apply to its end, then everything, each until two empty pages",
      [asked(url)[1:] for _, url in Net.calls] == [(True, 0, False), (True, 10, False), (True, 20, False),
                                                   (False, 0, False), (False, 10, False), (False, 20, False), (False, 30, False)]
      and all(proxy is None for proxy, _ in Net.calls) and len(found) == 14 and sum(j["is_easy_apply"] for j in found) == 4,
      str([asked(u)[1:] for _, u in Net.calls]))
check("... with only the short pause between two pages", clock.slept == [0.4, 0.4, 0.4], str(clock.slept))

setup(lambda proxy, url: FakeResponse(429), LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=0, PROXY_RESERVED=0)
with FakeTime() as clock:
    found = search(budget_seconds=60)
used = [proxy for proxy, _ in Net.calls]
check("every address refuses: each one is tried, the runner's own last", used[:4] == [PROXY_1, PROXY_2, PROXY_3, None], str(len(used)))
check("... and the search gives up when its tries are used up, well inside its time limit", found == [] and clock.passed <= 60 + TINY, f"{clock.passed:.1f}s")
check("... counted as a search LinkedIn refused", m.SEARCH_STATS["pages"] >= 1 and m.SEARCH_STATS["failed"] == m.SEARCH_STATS["pages"], str(m.SEARCH_STATS))


def broken(proxy, url):
    if proxy == PROXY_1:
        return m.requests.exceptions.ProxyError("HTTPSConnectionPool(host='10.1.1.1', port=8001): Cannot connect to proxy user1:secret1")
    return first_page_only(proxy, url)


setup(broken, LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=0, PROXY_RESERVED=0)
Recorder.lines.clear()
with FakeTime() as clock:
    found = search()
    first_rest = m.linkedin_chain().rests_until(0) - clock.now
    found_again = search()
    clock.now += 40
    search()
    second_rest = m.linkedin_chain().rests_until(0) - clock.now
check("a proxy that is down: the search goes on through the next one", len(found) == 2 and len(found_again) == 2)
check("... it rests half a minute, and ten minutes when it is still down then", 25 < first_rest <= 30 and 500 < second_rest <= 600, f"{first_rest:.0f}s {second_rest:.0f}s")
check("... it was tried twice in all, not at every request", [proxy for proxy, _ in Net.calls].count(PROXY_1) == 2)
check("... and the log names the kind of error and the proxy's number, nothing else",
      any("proxy 1: ProxyError" in line for line in Recorder.lines) and not any("Cannot connect" in line for line in Recorder.lines), str(Recorder.lines))

setup(lambda proxy, url: FakeResponse(429) if len(Net.calls) <= 2 else first_page_only(proxy, url))
Recorder.lines.clear()
with FakeTime() as clock:
    found = search()
waits = [seconds for seconds in clock.slept if seconds >= 1]
check("one address, as before: after a refusal it waits, longer the second time, then carries on",
      len(found) == 2 and waits == [4.0, 7.0] and sum("Waiting" in line for line in Recorder.lines) == 2, f"{waits} {Recorder.lines}")

setup(lambda proxy, url: FakeResponse(429))
with FakeTime() as clock:
    found = search(budget_seconds=60, keywords_list=["A", "B", "C"])
check("one address that is refused throughout: the waits are part of the time limit, which is kept",
      found == [] and 40 < clock.passed <= 60 + TINY, f"{clock.passed:.1f}s")
setup(lambda proxy, url: FakeResponse(429))
with FakeTime() as clock:
    search(budget_seconds=30, keywords_list=["A", "B", "C"])
check("... a wait that would end after the limit is not begun", 20 < clock.passed <= 30 + TINY, f"{clock.passed:.1f}s")


def wrong_password(proxy, url):
    return FakeResponse(407) if proxy == PROXY_1 else first_page_only(proxy, url)


setup(wrong_password, LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=0, PROXY_RESERVED=0)
with FakeTime() as clock:
    found = search()
check("a proxy that does not accept its user name or password is passed over like one that is down",
      len(found) == 2 and [proxy for proxy, _ in Net.calls].count(PROXY_1) == 1 and clock.passed < 3, f"{len(found)} {clock.passed:.1f}s")

# --- 6. job descriptions through the chain ---------------------------------------------------------
POSTING = '<div class="show-more-less-html__markup"><p>3 years of experience in Python and Django.</p></div>'


def waiting_jobs():
    return [{"job_id": str(4470000100 + n), "title": "Python Developer", "location": "Hyderabad, Telangana, India", "description": ""} for n in range(3)]


m.HAS_AIOHTTP = False  # the quick concurrent pass would use the real network; the one-at-a-time pass is what is checked
setup(lambda proxy, url: FakeResponse(429) if proxy == PROXY_1 else FakeResponse(200, POSTING),
      LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=0, PROXY_RESERVED=0)
jobs = waiting_jobs()
with FakeTime() as clock:
    m.enrich_linkedin_jds(jobs, hours=1)
check("descriptions: proxy 1 refuses, proxy 2 delivers all of them", all("Django" in j["description"] for j in jobs), str([j["description"][:20] for j in jobs]))
check("... without the long wait that follows a refusal on a single address", clock.passed < 12 and [p for p, _ in Net.calls].count(PROXY_1) == 1, f"{clock.passed:.1f}s")
check("... and the search's chain was not touched", m.linkedin_chain(None, "search").next_link() == (0, 0.0))

setup(lambda proxy, url: FakeResponse(429), LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=0, PROXY_RESERVED=0)
jobs = waiting_jobs()
with FakeTime() as clock:
    m.enrich_linkedin_jds(jobs, hours=1, budget_seconds=30)
check("descriptions, fast alert: refused everywhere, it stops inside its 30 seconds", not any(j["description"] for j in jobs) and clock.passed <= 30 + TINY, f"{clock.passed:.1f}s")
setup(lambda proxy, url: FakeResponse(429))
jobs = waiting_jobs()
with FakeTime() as clock:
    m.enrich_linkedin_jds(jobs, hours=1)
check("descriptions, hourly, one address: it keeps trying for its usual minutes and no longer", 60 < clock.passed <= 480 + TINY, f"{clock.passed:.1f}s")


def asked_for(ages, **limit):
    """The order in which three postings of these ages (in hours) are asked for."""
    setup(lambda proxy, url: FakeResponse(200, POSTING))
    jobs = waiting_jobs()
    for record, age in zip(jobs, ages):
        record["age_hours"] = age
    with FakeTime():
        m.enrich_linkedin_jds(jobs, hours=1, **limit)
    return [url.rsplit("/", 1)[1][-3:] for _, url in Net.calls], jobs


order, jobs = asked_for((0.5, 0.1, 0.3), budget_seconds=30)
check("descriptions, fast alert: the newest posting is asked for first, the oldest last", order == ["101", "102", "100"], str(order))
check("... and the list it was given keeps its order", [j["job_id"][-3:] for j in jobs] == ["100", "101", "102"] and all(j["description"] for j in jobs))
order, _ = asked_for((0.5, 0.1, 0.3))
check("descriptions, hourly: in the order the postings were found, as before", order == ["100", "101", "102"], str(order))

# --- 7. the fast alert's searches: the last half hour, each list read to its end --------------------
# LinkedIn's lists are in no order of age, so the stand-in gives them in the order they are written here.
POSTS = [(4470001000 + n, (7 * n) % 29 + 1, n in (0, 5, 12)) for n in range(25)]  # 25 postings, 1 to 29 minutes old, three of them Easy Apply
EASY_IDS = {"4470001000", "4470001005", "4470001012"}
SEARCH = "Python Developer|Hyderabad"
WHOLE_LIST = [(False, 0), (False, 10), (False, 20)]


def never(record):
    return False


def plan():
    """The requests of the last search as (Easy Apply only?, first result)."""
    return [asked(url)[1:3] for _, url in Net.calls]


def fast(known, **more):
    """One search as the fast alert makes it: the postings of the last half hour."""
    return search(known_ids=known, recent_minutes=30, **more)


board = Board({"Python Developer": list(POSTS)})
setup(board.answer)
Recorder.lines.clear()
with FakeTime():
    found = fast(set())
check("the list of the last half hour is read to its end: three requests for 25 postings, and none for a page after the one that was not full",
      len(found) == 25 and plan()[:3] == WHOLE_LIST, str(plan()))
check("... every request asks for the last 30 minutes, newest first", all(window(url) == "r1800" and asked(url)[3] for _, url in Net.calls),
      str([window(url) for _, url in Net.calls]))
check("... something was new, so the Easy Apply query follows and tells Easy Apply apart", plan()[3:] == [(True, 0)]
      and {j["job_id"] for j in found if j["is_easy_apply"]} == EASY_IDS
      and all(j["apply_type"] == ("⚡ Easy Apply" if j["is_easy_apply"] else "Normal Apply") for j in found), str(plan()))
check("... every card it showed is remembered, and nothing is left for the next scan",
      len(m.SEARCH_SEEN) == 25 and m.SEARCH_STATS["cut"] == 0 and m.SEARCH_STATS["next_term"] == 0, str(m.SEARCH_STATS))
check("... and the log says how the search went: the cards of each page, their ages, and what was new",
      any("How each search went: Python Developer: 3 page(s) [10 10 5] for 30 min, 1-29 min old, 25 new (1 3 4 5 6 7 8 10 ... min old)"
          " + 1 for Easy Apply [3]." in line for line in Recorder.lines), str([line for line in Recorder.lines if "How each" in line]))
known = set(m.SEARCH_SEEN)

setup(board.answer)
with FakeTime():
    found = fast(known)
check("nothing new: the whole list is read again, because a new posting can stand anywhere in it - and the Easy Apply query is not made",
      plan() == WHOLE_LIST and len(found) == 25, str(plan()))

board.posts["Python Developer"].insert(14, (4470002000, 3, False))   # a new posting in the middle of the second page
setup(board.answer)
with FakeTime():
    found = fast(known)
new = [j for j in found if j["job_id"] not in known]
check("one new posting, on the second page beneath known ones: it is found", [j["job_id"] for j in new] == ["4470002000"]
      and plan() == WHOLE_LIST + [(True, 0)], str(plan()))
check("... and labelled Normal Apply, because the Easy Apply list does not hold it", new and new[0]["apply_type"] == "Normal Apply")
known.add("4470002000")

board.posts["Python Developer"].insert(22, (4470002001, 2, True))    # and an Easy Apply one on the third
setup(board.answer)
with FakeTime():
    found = fast(known)
new = [j for j in found if j["job_id"] not in known]
check("a new Easy Apply posting is labelled so", [(j["job_id"], j["apply_type"]) for j in new] == [("4470002001", "⚡ Easy Apply")], str(new)[:200])
known.add("4470002001")

# The second query costs a request, so it is kept for a posting that could still become an alert.
board.posts["Python Developer"].insert(3, (4470002002, 1, True))
setup(board.answer)
with FakeTime():
    found = fast(known, worth_marking=never)
check("a new posting that cannot become an alert (its title or its place does not fit): it is handed on, and no Easy Apply query is made for it",
      "4470002002" in {j["job_id"] for j in found} and plan() == WHOLE_LIST, str(plan()))
setup(board.answer)
with FakeTime():
    found = fast(known, worth_marking=lambda record: record["job_id"] == "4470002002")
check("... one that can: the query is made", plan() == WHOLE_LIST + [(True, 0)]
      and [j["apply_type"] for j in found if j["job_id"] == "4470002002"] == ["⚡ Easy Apply"], str(plan()))


def faulty(record):
    raise ValueError("no such field")


setup(board.answer)
with FakeTime():
    found = fast(known, worth_marking=faulty)
check("... and when that cannot be told, the query is made rather than left out", plan() == WHOLE_LIST + [(True, 0)] and len(found) == 28, str(plan()))

# A posting can appear between the two queries: the Easy Apply list then holds a card the first list did not.
between = Board({"Python Developer": [(4470002300, 4, False), (4470002301, 9, True)]})


def and_one_more(proxy, url):
    if asked(url)[1] and len(between.posts["Python Developer"]) == 2:
        between.posts["Python Developer"].append((4470002302, 1, True))
    return between.answer(proxy, url)


setup(and_one_more)
with FakeTime():
    found = fast(set())
check("a posting that appears between the two queries is handed on as well, with its Easy Apply mark",
      sorted((j["job_id"], j["apply_type"]) for j in found)
      == [("4470002300", "Normal Apply"), ("4470002301", "⚡ Easy Apply"), ("4470002302", "⚡ Easy Apply")] and "4470002302" in m.SEARCH_SEEN,
      str([(j["job_id"], j["apply_type"]) for j in found]))

# While LinkedIn is limiting the address, the second query would have to wait its turn. It is left out.
limited = Board({"Python Developer": [(4470002400, 4, True), (4470002401, 9, False)]})
limited.refuse = lambda proxy, url: len(Net.calls) == 1   # the first request is refused, the others are answered
setup(limited.answer)
Recorder.lines.clear()
with FakeTime() as clock:
    found = fast(set())
check("the address was refused a moment ago and is resting: the posting is handed on at once, without the Easy Apply query",
      plan() == [(False, 0), (False, 0)] and sorted(j["job_id"] for j in found) == ["4470002400", "4470002401"]
      and not any(j["is_easy_apply"] for j in found) and clock.passed < 5, f"{plan()} {clock.passed:.1f}s")
check("... and the log says that it was left out", any("no Easy Apply query (the address is resting)" in line for line in Recorder.lines),
      str([line for line in Recorder.lines if "How each" in line]))

# What is asked for: the last half hour, and never more than the alert's own window.
aged = Board({"Python Developer": [(4470002100, 12, False), (4470002101, 31, False), (4470002102, 45, False)]})
setup(aged.answer)
with FakeTime():
    found = fast(set(), worth_marking=never)
check("a posting older than the half hour is not in the list asked for", [j["job_id"] for j in found] == ["4470002100"] and len(Net.calls) == 1, str(found)[:200])
setup(aged.answer)
with FakeTime():
    found = search(known_ids=set(), worth_marking=never)
check("without a number of minutes the fast alert's search asks for the whole window", len(found) == 3 and [window(u) for _, u in Net.calls] == ["r3600"])
setup(aged.answer)
with FakeTime():
    found = search(known_ids=set(), worth_marking=never, recent_minutes=90)
check("... and it never asks for more than the window", len(found) == 3 and [window(u) for _, u in Net.calls] == ["r3600"])

# A list without end is not what a half hour can hold: the reading stops at its page limit, and says so.
endless = Board({"Python Developer": [(4470002200 + n, 5, False) for n in range(130)]})
setup(endless.answer)
Recorder.lines.clear()
with FakeTime():
    found = fast(set(), worth_marking=never)
check("a list that does not end is read no further than its page limit (ten pages), and the log says so",
      len(found) == 100 == m.FAST_LIST_MAX_PAGES * m.LINKEDIN_PAGE_CARDS and len(Net.calls) == 10
      and any("STOPPED AT ITS PAGE LIMIT" in line for line in Recorder.lines), f"{len(found)} {len(Net.calls)}")

# Several keywords: one search after the other, each list to its end.
KEYWORDS = ["A", "B", "C"]
ALL_PAGES = [("A", 0), ("A", 10), ("B", 0), ("B", 10), ("C", 0), ("C", 10)]


def three_keywords():
    """Fifteen postings under each of three keywords, in no order of age: a full page, and a page of five."""
    return Board({name: [(4470004000 + 100 * k + n, (11 * n) % 28 + 1, False) for n in range(15)] for k, name in enumerate(KEYWORDS)})


def route():
    """The requests of the last search as (keyword, first result). The Easy Apply queries are left out."""
    return [(keyword, start) for keyword, easy, start, _ in (asked(url) for _, url in Net.calls) if not easy]


def watch(known, **more):
    return fast(known, keywords_list=KEYWORDS, **more)


many = three_keywords()
setup(many.answer)
with FakeTime():
    found = watch(set(), worth_marking=never)
check("three keywords: one list after the other, each read to its end, six requests in all", route() == ALL_PAGES and len(Net.calls) == 6 and len(found) == 45, str(route()))
check("... the search did not run out of time, and the next one begins where this one began",
      m.SEARCH_STATS["cut"] == 0 and m.SEARCH_STATS["next_term"] == 0, str(m.SEARCH_STATS))
known = set(m.SEARCH_SEEN)

setup(many.answer)
with FakeTime():
    watch(known)
check("nothing new under three keywords: the same six requests, and no Easy Apply query", route() == ALL_PAGES and len(Net.calls) == 6, str(len(Net.calls)))

# A posting that may be sent is not kept waiting for the other searches.
many.posts["B"].insert(12, (4470004900, 2, True))
setup(many.answer)
Recorder.lines.clear()
with FakeTime():
    found = watch(known)
steps = [(keyword, easy, start) for keyword, easy, start, _ in (asked(url) for _, url in Net.calls)]
check("a search shows a posting that may be sent: its Easy Apply query is made, and the scan ends its search there",
      steps == [("A", False, 0), ("A", False, 10), ("B", False, 0), ("B", False, 10), ("B", True, 0)]
      and [j["apply_type"] for j in found if j["job_id"] == "4470004900"] == ["⚡ Easy Apply"], str(steps))
check("... the next scan follows at once and begins with the keyword that was not read",
      m.SEARCH_STATS["cut"] == 1 and m.SEARCH_STATS["next_term"] == 2
      and any("stopped after 2 of 3 keyword(s) to send what it found" in line for line in Recorder.lines), str(m.SEARCH_STATS))
known.add("4470004900")
setup(many.answer)
with FakeTime():
    watch(known, first_term=2)
check("a search begins with the keyword it is told to, and still reads all of them",
      route() == [("C", 0), ("C", 10), ("A", 0), ("A", 10), ("B", 0), ("B", 10)], str(route()))
check("... and when it finishes, the next one begins where this one began", m.SEARCH_STATS["next_term"] == 2 and m.SEARCH_STATS["cut"] == 0, str(m.SEARCH_STATS))
many.posts["C"].insert(4, (4470004901, 2, False))
setup(many.answer)
with FakeTime():
    found = watch(known)
check("a posting that may be sent under the last keyword: nothing is left to read, so the next scan keeps its usual time",
      route() == ALL_PAGES and "4470004901" in {j["job_id"] for j in found} and m.SEARCH_STATS["cut"] == 0, f"{route()} {m.SEARCH_STATS}")

# Out of time: the next scan begins with the keyword this one stopped at.
many = three_keywords()
many.refuse = lambda proxy, url: asked(url)[0] != "A"
setup(many.answer)
with FakeTime() as clock:
    found = watch(set(), worth_marking=never, budget_seconds=20)
check("out of time at the second keyword: what the first one's list showed is kept, and the limit is not passed",
      len(found) == 15 and clock.passed <= 20 + TINY and m.SEARCH_STATS["cut"] == 1, f"{len(found)} {clock.passed:.1f}s {m.SEARCH_STATS}")
check("... the next search begins with the second keyword", m.SEARCH_STATS["next_term"] == 1, str(m.SEARCH_STATS))
many.refuse = lambda proxy, url: True
setup(many.answer)
with FakeTime() as clock:
    watch(set(), first_term=2, budget_seconds=60)
    still_resting = m.linkedin_chain().next_link()
check("refused from the first request: it moves on by one keyword, so no keyword is stuck behind another",
      m.SEARCH_STATS["next_term"] == 0 and clock.passed <= 60 + TINY and m.SEARCH_STATS["failed"] == m.SEARCH_STATS["pages"] == 1, f"{m.SEARCH_STATS} {clock.passed:.1f}s")
check("... the waits grow while the address goes on being refused: 4, 7, 13, 25 seconds, and the next wait is not begun",
      clock.slept == [4.0, 7.0, 13.0, 25.0] and [keyword for keyword, _ in route()] == ["C"] * 5, f"{clock.slept} {route()}")
check("... and that wait is kept by the next scan: the address is not asked again before it is over",
      still_resting == (0, 25.0), str(still_resting))

# A list the time ran out on is carried on by the next scan where it stopped.
board = Board({"Python Developer": list(POSTS)})
board.refuse = lambda proxy, url: asked(url)[2] >= 10
note = {}
setup(board.answer)
with FakeTime() as clock:
    found = fast(set(), worth_marking=never, in_progress=note, budget_seconds=20)
    stopped_at = clock.now
    check("out of time in the middle of a list: what its first page showed is handed on, and the note says where the list stands",
          len(found) == 10 and {key: note.get(key) for key in ("search", "window", "start")} == {"search": SEARCH, "window": "r1800", "start": 10}
          and 0 <= stopped_at - note["at"] <= 20, f"{len(found)} {note}")
    check("... the next scan follows at once and begins with the same keyword", m.SEARCH_STATS["cut"] == 1 and m.SEARCH_STATS["next_term"] == 0, str(m.SEARCH_STATS))
    known = set(m.SEARCH_SEEN)
    board.refuse = lambda proxy, url: False
    Net.calls = []
    Recorder.lines.clear()
    found = fast(known, worth_marking=never, in_progress=note)
    check("... and carries the list on from there: two requests, not three, and the note is done with",
          plan() == [(False, 10), (False, 20)] and len([j for j in found if j["job_id"] not in known]) == 15 and note == {}, f"{plan()} {note}")
    check("... which the log shows", any("Python Developer: 2 page(s) [10 5] for 30 min from result 11 on" in line for line in Recorder.lines),
          str([line for line in Recorder.lines if "How each" in line]))

# The time can also run out in the pause between two pages, with no request refused.
board.refuse = lambda proxy, url: False
note = {}
setup(board.answer)
Recorder.lines.clear()
with FakeTime() as clock:
    found = fast(set(), worth_marking=never, in_progress=note, delay=2, budget_seconds=1)
    check("out of time in the pause after a full page: the list does not count as read, and the note says where it stands",
          plan() == [(False, 0)] and len(found) == 10 and {key: note.get(key) for key in ("search", "window", "start")} == {"search": SEARCH, "window": "r1800", "start": 10}
          and m.SEARCH_STATS["cut"] == 1 and m.SEARCH_STATS["next_term"] == 0 and m.SEARCH_STATS["failed"] == 0, f"{plan()} {note} {m.SEARCH_STATS}")
    check("... which the log shows as cut short", any("Python Developer: 1 page(s) [10] for 30 min" in line and "cut short" in line for line in Recorder.lines),
          str([line for line in Recorder.lines if "How each" in line]))
    known = set(m.SEARCH_SEEN)
    Net.calls = []
    found = fast(known, worth_marking=never, in_progress=note)
    check("... and the next scan reads the rest of it: two requests, and nothing is left over",
          plan() == [(False, 10), (False, 20)] and len([j for j in found if j["job_id"] not in known]) == 15 and note == {} and m.SEARCH_STATS["cut"] == 0,
          f"{plan()} {note} {m.SEARCH_STATS}")

for name, spoil in (("a note older than two minutes", lambda note, clock: setattr(clock, "now", clock.now + m.FAST_RESUME_SECONDS + 1)),
                    ("a note about another search", lambda note, clock: note.update(search="Django|Hyderabad")),
                    ("a note about another number of minutes", lambda note, clock: note.update(window="r3600"))):
    board.refuse = lambda proxy, url: asked(url)[2] >= 10
    note = {}
    setup(board.answer)
    with FakeTime() as clock:
        fast(set(), worth_marking=never, in_progress=note, budget_seconds=20)
        spoil(note, clock)
        board.refuse = lambda proxy, url: False
        Net.calls = []
        fast(set(), worth_marking=never, in_progress=note)
    check(f"{name} is not gone by: the list is read from the top", plan() == WHOLE_LIST and note == {}, f"{plan()} {note}")

board.refuse = lambda proxy, url: asked(url)[2] >= 10
note = {}
setup(board.answer)
with FakeTime() as clock:
    fast(set(), worth_marking=never, in_progress=note, budget_seconds=20)
    before = dict(note)
    board.refuse = lambda proxy, url: True
    fast(set(), worth_marking=never, in_progress=note, budget_seconds=5)
    check("a scan that is refused before it gets anywhere leaves the note as it was", note == before and note["start"] == 10, str(note))
    board.refuse = lambda proxy, url: False
    Net.calls = []
    fast(set(), worth_marking=never, in_progress=note)
    check("... so the scan after it still carries the list on", plan() == [(False, 10), (False, 20)] and note == {}, str(plan()))

# A page that is not answered after all its tries ends that list, not the scan.
many = three_keywords()
many.refuse = lambda proxy, url: asked(url)[0] == "A" and asked(url)[2] >= 10
note = {}
setup(many.answer)
with FakeTime():
    found = watch(set(), worth_marking=never, in_progress=note, budget_seconds=600)
check("a page LinkedIn does not answer after all its tries ends that list only: the other searches are read",
      route() == [("A", 0)] + [("A", 10)] * 5 + ALL_PAGES[2:] and len(found) == 40, str(route()))
check("... the search waits for its next turn: nothing is noted to be carried on, and nothing is left for a scan to follow at once",
      note == {} and m.SEARCH_STATS["cut"] == 0 and m.SEARCH_STATS["failed"] == 1, f"{note} {m.SEARCH_STATS}")


# --- 7b. LinkedIn keeps the list it computed for a question: the fast alert never asks the same one twice ---
class Keeper(Board):
    """LinkedIn as it was measured on 11 December 2026: the list computed for a question (keyword,
    seconds asked for, Easy Apply or not) is kept and handed out again whenever that question
    comes back - its cards older by then, and nothing added. posts: keyword -> [(job id, the
    minute it was posted on the made-up clock, Easy Apply?)].
    """

    def __init__(self, posts, clock):
        super().__init__(posts)
        self.clock = clock
        self.kept = {}

    def listed(self, keyword, easy, seconds, at):
        """The list as LinkedIn computes it at minute `at`."""
        return [row for row in self.posts.get(keyword, []) if (row[2] or not easy) and 0 <= at - row[1] < seconds / 60]

    def answer(self, proxy, url):
        if self.refuse(proxy, url):
            return FakeResponse(429)
        keyword, easy, start, _ = asked(url)
        now = self.clock.passed / 60
        question = (keyword, easy, window(url))
        if question not in self.kept:
            self.kept[question] = self.listed(keyword, easy, int(window(url)[1:]), now)
        return FakeResponse(200, "".join(card(job_id, f"{int(now - posted)} minutes ago") for job_id, posted, _ in self.kept[question][start:start + 10]))


def windows():
    return [window(url) for _, url in Net.calls]


def watcher(known, **more):
    """One search as the watcher makes it: the last 20 minutes and upwards, the seconds following the clock."""
    return search(known_ids=known, recent_minutes=20, spread_seconds=1200, **more)


COMING = {"Python Developer": [(4470005001, -12, False), (4470005002, -3, True), (4470005003, 2.5, False)]}  # the third is posted while watched
for name, ask, expected in (("the watcher", watcher, (["r1200"], ["r1203"])),
                            ("a search that repeats its question", lambda known, **more: search(known_ids=known, recent_minutes=20, **more), (["r1200"], ["r1200"]))):
    with FakeTime() as clock:
        keeper = Keeper(COMING, clock)
        setup(keeper.answer)
        ask(set(), worth_marking=never)
        first = windows()
        known = set(m.SEARCH_SEEN)
        clock.now += 180   # three minutes later
        Net.calls = []
        found = ask(known, worth_marking=never)
        new = {j["job_id"] for j in found if j["job_id"] not in known}
    if ask is watcher:
        check("the seconds the watcher asks for follow the clock: three minutes on, three seconds more", (first, windows()) == expected, f"{first} {windows()}")
        check("... so LinkedIn has to answer afresh, and the posting that came meanwhile is found", new == {"4470005003"}, str(new))
    else:
        check("the same question asked again is handed the copy LinkedIn kept: the posting that came meanwhile is not in it "
              "(which is what LinkedIn does, and why the watcher does not repeat itself)", (first, windows()) == expected and new == set(), f"{windows()} {new}")

# All the pages of one list are asked with the list's own number, and so is its Easy Apply query.
board = Board({"Python Developer": list(POSTS)})
setup(board.answer)
with FakeTime() as clock:
    found = search(known_ids=set(), recent_minutes=30, spread_seconds=1200, delay=30)
    check("a list whose reading runs into the next minute keeps its number: every page and the Easy Apply query ask for the same seconds",
          plan() == WHOLE_LIST + [(True, 0)] and set(windows()) == {"r1800"} and clock.passed > 90 and len(found) == 25, f"{plan()} {windows()} {clock.passed:.0f}s")

# ... and a list the next scan carries on is carried on with the number it was begun with.
board.refuse = lambda proxy, url: asked(url)[2] >= 10
note = {}
setup(board.answer)
with FakeTime() as clock:
    search(known_ids=set(), recent_minutes=30, spread_seconds=1200, worth_marking=never, in_progress=note, budget_seconds=20)
    known = set(m.SEARCH_SEEN)
    clock.now = clock.began + 70   # the next scan begins a minute later
    board.refuse = lambda proxy, url: False
    Net.calls = []
    found = search(known_ids=known, recent_minutes=30, spread_seconds=1200, worth_marking=never, in_progress=note)
    check("a list carried on by the next scan is asked for with the number it was begun with, though the clock has moved on",
          plan() == [(False, 10), (False, 20)] and windows() == ["r1800", "r1800"] and note == {} and len(found) == 15, f"{plan()} {windows()} {note}")
board.refuse = lambda proxy, url: asked(url)[2] >= 10
note = {}
setup(board.answer)
with FakeTime() as clock:
    search(known_ids=set(), recent_minutes=30, spread_seconds=1200, worth_marking=never, in_progress=note, budget_seconds=20)
    clock.now = clock.began + 200   # too long ago to go by
    board.refuse = lambda proxy, url: False
    Net.calls = []
    search(known_ids=set(), recent_minutes=30, spread_seconds=1200, worth_marking=never, in_progress=note)
    check("... a note too old to go by: the list is read from the top, with the number of the minute it is now",
          plan() == WHOLE_LIST and set(windows()) == {"r1803"} and note == {}, f"{plan()} {windows()}")
for name, noted in (("seconds this search never asks for", "r3100"), ("no number of seconds at all", "the last half hour")):
    note = {"search": SEARCH, "window": noted, "start": 10, "at": 5000.0}
    setup(board.answer)
    with FakeTime():
        search(known_ids=set(), recent_minutes=30, spread_seconds=1200, worth_marking=never, in_progress=note)
    check(f"... a note with {name} is not gone by", plan() == WHOLE_LIST and set(windows()) == {"r1800"} and note == {}, f"{plan()} {windows()}")

# The numbers begin again after their spread, and stay below the whole window.
for minute, recent, expected in ((1199, 20, "r2399"), (1200, 20, "r1200"), (2 * 1200 + 7, 20, "r1207"), (599, 50, "r3599"), (600, 50, "r3000")):
    setup(Board({"Python Developer": [(4470005100, 5, False)]}).answer)
    with FakeTime(minute=minute):
        search(known_ids=set(), recent_minutes=recent, spread_seconds=1200, worth_marking=never)
    check(f"minute {minute} on the clock, {recent} minutes at least: the search asks for {expected[1:]} seconds", windows() == [expected], str(windows()))

# A list with a card older than the time asked for is a copy all the same: asked once more, further on.
STALE = {"Python Developer": [(4470005201, -30, False), (4470005202, -22, False), (4470005203, -8, False), (4470005204, 2.5, False)]}
SEEN_BEFORE = {"4470005201", "4470005202", "4470005203"}


def kept_copy(clock, made_at=-12, seconds=1203):
    """A LinkedIn that was asked the watcher's next question twelve minutes before the clock starts, by somebody else."""
    keeper = Keeper(STALE, clock)
    keeper.kept[("Python Developer", False, f"r{seconds}")] = keeper.listed("Python Developer", False, seconds, made_at)
    return keeper


with FakeTime() as clock:
    keeper = kept_copy(clock)
    setup(keeper.answer)
    clock.now += 180
    Recorder.lines.clear()
    found = watcher(set(SEEN_BEFORE))
    new = {j["job_id"] for j in found if j["job_id"] not in SEEN_BEFORE}
    check("handed a copy (a card 33 minutes old in a list of 20): the search is asked once more, with a number the clock never arrives at",
          windows()[:2] == ["r1203", "r2403"] and plan()[:2] == [(False, 0), (False, 0)], f"{windows()} {plan()}")
    check("... and that answer holds the posting the copy did not", new == {"4470005204"} and m.SEARCH_STATS["cut"] == 0, f"{new} {m.SEARCH_STATS}")
    check("... its Easy Apply query asks with the second number too", plan()[2:] == [(True, 0)] and windows()[2:] == ["r2403"], f"{plan()} {windows()}")
    check("... and the log says what happened",
          any("Python Developer: 1 page(s) [2] for 20 min, 25-33 min old, A COPY LINKEDIN HAD KEPT; asked again: 1 page(s) [4] for 40 min, 0-33 min old, 1 new (0 min old)" in line
              for line in Recorder.lines), str([line for line in Recorder.lines if "How each" in line]))
with FakeTime() as clock:
    keeper = kept_copy(clock, made_at=1, seconds=1203)   # a copy two minutes old: its oldest card is 22 minutes old by now
    keeper.posts = {"Python Developer": [(4470005211, -19, False), (4470005212, -8, False)]}
    keeper.kept[("Python Developer", False, "r1203")] = keeper.listed("Python Developer", False, 1203, 1)
    setup(keeper.answer)
    clock.now += 180
    watcher(set(), worth_marking=never)
    check("a card two minutes over the time asked for is no proof of a copy: the search is not asked twice", windows() == ["r1203"], str(windows()))
with FakeTime() as clock:
    keeper = kept_copy(clock, seconds=1200)
    setup(keeper.answer)
    found = search(known_ids=set(SEEN_BEFORE), recent_minutes=20, worth_marking=never)
    check("a search that has only the one number is not asked twice either", windows() == ["r1200"] and len(found) == 2, str(windows()))
with FakeTime() as clock:
    keeper = kept_copy(clock)
    keeper.refuse = lambda proxy, url: window(url) == "r2403"
    setup(keeper.answer)
    clock.now += 180
    found = watcher(set(), worth_marking=never, budget_seconds=600)
    check("the second asking is refused through all its tries: what the copy showed is kept, and the search waits for its next turn",
          len(found) == 2 and windows()[0] == "r1203" and set(windows()[1:]) == {"r2403"} and m.SEARCH_STATS["cut"] == 0 and m.SEARCH_STATS["failed"] == 1,
          f"{len(found)} {windows()} {m.SEARCH_STATS}")
with FakeTime() as clock:
    keeper = kept_copy(clock)
    keeper.refuse = lambda proxy, url: window(url) == "r2403"
    setup(keeper.answer)
    clock.now += 180
    found = watcher(set(), worth_marking=never, budget_seconds=10)
    check("the time runs out on the second asking: the search does not count as read, and the next scan begins with it",
          len(found) == 2 and m.SEARCH_STATS["cut"] == 1 and m.SEARCH_STATS["next_term"] == 0, f"{len(found)} {m.SEARCH_STATS}")
with FakeTime() as clock:
    keeper = kept_copy(clock)
    keeper.posts = {"Python Developer": STALE["Python Developer"] + [(4470005300 + n, -10, False) for n in range(12)]}   # the current list fills a page
    setup(keeper.answer)
    clock.now += 180
    found = watcher(set(), worth_marking=never, delay=2, budget_seconds=4)
    check("... also when it runs out in the pause after a full page of the second asking, with nothing refused",
          windows() == ["r1203", "r2403"] and len(found) == 10 and m.SEARCH_STATS["cut"] == 1 and m.SEARCH_STATS["failed"] == 0, f"{windows()} {len(found)} {m.SEARCH_STATS}")
check("the minute the numbers follow is the one on the clock", abs(m._clock_minute() - int(time.time() // 60)) <= 1 and isinstance(m._clock_minute(), int))


# --- 7c. the hourly report's search asks a new question too ----------------------------------------
# Its question would be "the last 3600 seconds", hour after hour, and LinkedIn answered that one
# with lists two to three hours old (measured on 11 December 2026). So it asks for a few seconds
# more, which follow the clock: one more every ten minutes, beginning again after 600 - and at
# least one, because the round number is the question everybody asks.
def kept_warnings():
    return [line for line in Recorder.lines if "lists it had kept" in line]


def shown():
    """What the log says the hourly search was shown: every such line of the last search."""
    return [line for line in Recorder.lines if "for the hourly search" in line]


HOUR = Board({"Python Developer": [(4470006000 + n, 4 * n + 2, n % 3 == 0) for n in range(13)]})   # 2 to 50 minutes old: two pages, five of them Easy Apply
for minute, hours, expected in ((0, 1, "r3601"), (9, 1, "r3601"), (10, 1, "r3602"), (70, 1, "r3608"), (79, 1, "r3608"), (80, 1, "r3609"),
                                (5999, 1, "r4200"), (6000, 1, "r3601"), (6070, 1, "r3608"), (70, 24, "r86408"), (5999, 24, "r87000")):
    setup(HOUR.answer)
    Recorder.lines.clear()
    with FakeTime(minute=minute):
        found = search(hours=hours)
    check(f"the hourly search at minute {minute}, for {hours} hour(s): every request asks for {expected}",
          set(windows()) == {expected} and len(Net.calls) == 5 and len(found) == 13 and sum(j["is_easy_apply"] for j in found) == 5
          and any(f"f_TPR={expected})" in line for line in Recorder.lines) and not kept_warnings(),
          f"{windows()} {len(found)} {Recorder.lines[:1]}")
    check("... and the log says what it was shown: the cards of both queries, and how old the youngest and the oldest are",
          shown() == ["LinkedIn listed 18 card(s) for the hourly search, 2 to 50 minutes old."], str(shown()))
check("... ten minutes to a second and 600 seconds in all, so the same question comes round after 100 hours",
      m.HOURLY_WINDOW_STEP_MINUTES == 10 and m.HOURLY_WINDOW_SPREAD_SECONDS == 600)
setup(HOUR.answer)
with FakeTime(minute=69) as clock:
    found = search(delay=200, budget_seconds=3600)
check("the number is settled once: a search that runs on into the next ten minutes asks every page of both queries with the one it began with",
      windows() == ["r3607"] * 5 and clock.passed > 600 and len(found) == 13, f"{windows()} {clock.passed:.0f}s")
setup(HOUR.answer)
with FakeTime(minute=70):
    search(known_ids=set(), worth_marking=never)
check("the watcher's numbers are its own: asked for the whole window, it asks for exactly that", set(windows()) == {"r3600"}, str(windows()))

LATER = {"Python Developer": [(4470006101, -50, False), (4470006102, -20, True), (4470006103, -5, False),
                              (4470006104, 30, False), (4470006105, 55, True)]}   # the last two are posted during the hour that follows
for name, spread, numbers, second_expected, warned, second_shown in (
        ("the hourly search", 600, (["r3608"], ["r3614"]), {"4470006104": False, "4470006105": True}, [],
         "LinkedIn listed 3 card(s) for the hourly search, 5 to 30 minutes old."),
        ("an hourly search that repeats its question", 1, (["r3601"], ["r3601"]), {},
         ["LinkedIn listed 4 card(s) older than the 60 minutes asked for, out of 4: lists it had kept, not current ones."],
         "LinkedIn listed 4 card(s) for the hourly search, 65 to 110 minutes old.")):
    real_spread = m.HOURLY_WINDOW_SPREAD_SECONDS
    m.HOURLY_WINDOW_SPREAD_SECONDS = spread
    try:
        with FakeTime(minute=70) as clock:
            keeper = Keeper(LATER, clock)
            setup(keeper.answer)
            Recorder.lines.clear()
            first = search()
            first_numbers, first_warned = sorted(set(windows())), kept_warnings()
            clock.now += 3600   # the next report, an hour later
            setup(keeper.answer)
            Recorder.lines.clear()
            second = search()
            second_numbers = sorted(set(windows()))
    finally:
        m.HOURLY_WINDOW_SPREAD_SECONDS = real_spread
    check(f"{name}, two reports an hour apart: the first one finds the hour's three postings",
          {j["job_id"]: j["is_easy_apply"] for j in first} == {"4470006101": False, "4470006102": True, "4470006103": False} and not first_warned,
          f"{[j['job_id'] for j in first]} {first_warned}")
    check(f"{name}: the numbers asked for are {numbers[0][0]}, then {numbers[1][0]}", (first_numbers, second_numbers) == numbers, f"{first_numbers} {second_numbers}")
    check(f"{name}: the second report " + ("finds the two postings of its own hour" if second_expected else "is handed the lists of an hour ago, and nothing in them is of its hour"),
          {j["job_id"]: j["is_easy_apply"] for j in second} == second_expected, str([j["job_id"] for j in second]))
    check(f"{name}: " + ("and the log says what it was handed" if warned else "and the log has nothing to say about kept lists"), kept_warnings() == warned, str(kept_warnings()))
    check(f"{name}: the log shows the ages of what the second report was shown - " + ("nothing younger than the copy" if warned else "down to the newest posting"),
          shown() == [second_shown], str(shown()))


def one_list(*posted):
    """LinkedIn answering the search for everything with one page of cards that show these ages, and the Easy Apply one with none."""
    cards = "".join(card(4470006200 + n, text) for n, text in enumerate(posted))
    return lambda proxy, url: FakeResponse(200, cards if "f_AL=true" not in url and url.endswith("start=0") else "")


for minute, hours, posted, kept, warned in (
        (0, 1, ("12 minutes ago", "59 minutes ago", "1 hour ago"), 2, None),            # a card says "1 hour ago" from 60 minutes on
        (0, 1, ("12 minutes ago", "63 minutes ago"), 1, None),                          # three minutes over: LinkedIn's own slack
        (0, 1, ("12 minutes ago", "64 minutes ago"), 1, "1 card(s) older than the 60 minutes asked for, out of 2"),
        (0, 1, ("2 hours ago", "12 minutes ago", "3 hours ago"), 1, "2 card(s) older than the 60 minutes asked for, out of 3"),
        (5999, 1, ("12 minutes ago", "73 minutes ago"), 1, None),                       # asked for 4200 seconds: 70 minutes
        (5999, 1, ("12 minutes ago", "74 minutes ago"), 1, "1 card(s) older than the 70 minutes asked for, out of 2"),
        (0, 24, ("12 minutes ago", "23 hours ago", "1 day ago"), 2, None),
        (0, 24, ("12 minutes ago", "2 days ago"), 1, "1 card(s) older than the 1440 minutes asked for, out of 2")):
    setup(one_list(*posted))
    Recorder.lines.clear()
    with FakeTime(minute=minute):
        found = search(hours=hours)
    check(f"an hourly list of {hours} hour(s) showing {', '.join(posted)}: " + ("taken as current" if warned is None else "the log says a kept list was handed out"),
          len(found) == kept and (kept_warnings() == [] if warned is None else len(kept_warnings()) == 1 and warned in kept_warnings()[0]),
          f"{len(found)} {kept_warnings()}")
setup(one_list("12 minutes ago", "2 hours ago"))
Recorder.lines.clear()
with FakeTime():
    search(known_ids=set(), worth_marking=never)
check("that line is the hourly report's: the watcher deals with a kept list in its own way", kept_warnings() == [], str(kept_warnings()))
check("... and so is the line that says what was shown: the watcher has its own for every scan",
      shown() == [] and any("How each search went" in line for line in Recorder.lines), str(Recorder.lines[-3:]))
setup(lambda proxy, url: FakeResponse(200, ""))
Recorder.lines.clear()
with FakeTime():
    found = search()
check("an hourly search that is shown nothing says so, and no ages", found == [] and shown() == ["LinkedIn listed 0 card(s) for the hourly search."], str(shown()))
no_age =card(4470006301, "12 minutes ago") + re.sub(r"<time.*?</time>", "", card(4470006302))
setup(lambda proxy, url: FakeResponse(200, no_age if "f_AL=true" not in url and url.endswith("start=0") else ""))
Recorder.lines.clear()
with FakeTime():
    found = search()
check("a card that shows no age at all is kept by the hourly search as before, and is no sign of a kept list",
      [j["job_id"] for j in found] == ["4470006301", "4470006302"] and kept_warnings() == [], f"{[j['job_id'] for j in found]} {kept_warnings()}")
check("... it is counted among the cards shown, and the ages named are those of the cards that state one",
      shown() == ["LinkedIn listed 2 card(s) for the hourly search, 12 to 12 minutes old."], str(shown()))


# Made-up histories of a watcher: postings arrive anywhere in the lists, LinkedIn refuses now and
# then, the time is short, scans follow each other closely or not. Whatever happens: a scan keeps
# its limit, hands on every card it saw, a list that counts as read to its end has shown all of
# its cards, the note of an unfinished list belongs to the keyword the next scan begins with -
# and once LinkedIn answers again, every posting of the last half hour is handed on.
def history(seed):
    """One history. Returns what went wrong in it, or an empty text."""
    rng = random.Random(seed)
    names = ["A", "B", "C"]
    listed = {name: [] for name in names}   # in LinkedIn's order, which is none: (job id, the minute it was posted, Easy Apply?)
    serial = [4480000000 + seed * 1000]
    may_be_sent = set()
    minute = 0

    def post(count):
        for _ in range(count):
            serial[0] += 1
            if rng.random() < 0.4:
                may_be_sent.add(str(serial[0]))
            for name in rng.sample(names, rng.choice([1, 1, 2, 3])):
                listed[name].insert(rng.randint(0, len(listed[name])), (serial[0], minute, rng.random() < 0.3))

    def scan(refusing, budget, gap):
        board = Board({name: [(job_id, minute - at + 1, easy) for job_id, at, easy in rows] for name, rows in listed.items()})
        answered = [0]

        def refuse(proxy, url):
            answered[0] += 1
            return {"none": False, "all": True, "some": rng.random() < 0.4, "deep": asked(url)[2] >= 10,
                    "late": answered[0] > late_from}[refusing]

        late_from = rng.randint(1, 6)
        board.refuse = refuse
        setup(board.answer)
        m.SEARCH_STATS["next_term"] = 0
        with FakeTime(state["clock"] + gap) as clock:
            found = fast(set(state["known"]), keywords_list=names, first_term=state["first_term"], budget_seconds=budget,
                         in_progress=state["note"], worth_marking=lambda record: record["job_id"] in may_be_sent)
        state["clock"] = clock.now
        returned = {j["job_id"] for j in found}
        state["known"] |= m.SEARCH_SEEN
        state["returned"] |= returned
        state["first_term"] = m.SEARCH_STATS["next_term"]
        if clock.passed > budget + 0.5:
            return f"took {clock.passed:.1f}s of {budget}s"
        if not m.SEARCH_SEEN <= returned:
            return "a card was seen but not handed on"
        for entry in m.SEARCH_TRACE:
            if entry["how"] == "complete":
                shown = {str(job_id) for job_id, age, _ in board.posts[entry["term"]] if age < 30}
                rest = [str(job_id) for job_id, age, _ in board.posts[entry["term"]] if age < 30][entry["from"]:]
                if not set(rest) <= m.SEARCH_SEEN:
                    return f"{entry['term']} counts as read to its end, but {len(set(rest) - m.SEARCH_SEEN)} of its {len(shown)} cards were not shown"
        if state["note"]:
            if not m.SEARCH_STATS["cut"]:
                return "a list is noted as unfinished although nothing is left for the next scan"
            if state["note"]["search"] != f"{names[state['first_term']]}|Hyderabad":
                return f"the unfinished list is {state['note']['search']}, but the next scan begins with {names[state['first_term']]}"
        return ""

    state = {"known": set(), "first_term": 0, "returned": set(), "note": {}, "clock": 5000.0}
    minute = -20
    while minute < 0:
        post(rng.choice([0, 1, 2]))
        minute += 1
    for _ in range(rng.randint(4, 9)):
        post(rng.choice([0, 0, 1, 2, 3, 12]))
        wrong = scan(rng.choice(["none", "none", "some", "deep", "all", "late"]), rng.choice([8, 15, 30, 60]), rng.choice([0, 5, 30, 30, 200]))
        if wrong:
            return wrong
        minute += 2
    # LinkedIn answers again and there is time. A scan still stops at a posting that may be sent,
    # so it can take a few of them until every list has been read from its top.
    for _ in range(6):
        wrong = scan("none", 600, 30)
        if wrong:
            return wrong
    in_reach = {name: [str(job_id) for job_id, at, _ in rows if minute - at + 1 < 30] for name, rows in listed.items()}
    missed = {job_id for rows in in_reach.values() for job_id in rows} - state["returned"]
    if missed:
        return f"{len(missed)} posting(s) of the last half hour were never handed on"
    if state["note"]:
        return "a list is still noted as unfinished after six quiet scans"
    wrong = scan("none", 600, 30)
    if wrong:
        return wrong
    needed = sum(len(rows) // 10 + 1 for rows in in_reach.values())   # a list that ends with a full page takes one request more
    if len(Net.calls) != needed or m.SEARCH_STATS["cut"]:
        return f"a scan with nothing new took {len(Net.calls)} requests where the lists take {needed}"
    return ""


level = m.LOG.level
m.LOG.setLevel(logging.CRITICAL)   # thousands of refusals are played through; their warnings would fill the log
wrong = [(seed, problem) for seed, problem in ((seed, history(seed)) for seed in range(HISTORIES)) if problem]
m.LOG.setLevel(level)
check(f"{HISTORIES} made-up histories with refusals and short time limits: no posting of the last half hour is passed over, and every scan keeps its limit",
      not wrong, str(wrong[:3]))

# The waits follow the address, not the page: after an answer they start short again.
many = three_keywords()
turn = {"n": 0}


def every_other(proxy, url):
    turn["n"] += 1
    return turn["n"] % 2 == 1


many.refuse = every_other
setup(many.answer)
with FakeTime() as clock:
    watch(set(), worth_marking=never, budget_seconds=600)
waits = [round(seconds, 2) for seconds in clock.slept if seconds >= 1]
check("refused every other time: after each refusal the address is asked half as often, and an answer eases that only a little",
      waits[:8] == [4.0, 2.0, 5.8, 3.44, 8.68, 5.74, 13.29, 9.43] and max(waits) == 25.0, str(waits[:12]))

# ... and once LinkedIn answers again, the address is back at full speed after a few requests.
many = three_keywords()
turn = {"n": 0}


def only_the_first(proxy, url):
    turn["n"] += 1
    return turn["n"] == 1


many.refuse = only_the_first
setup(many.answer)
with FakeTime() as clock:
    watch(set(), worth_marking=never, budget_seconds=600)
waits = [round(seconds, 2) for seconds in clock.slept if seconds >= 1]
check("refused once: the next few requests keep a pause that shrinks, and then there is none",
      waits == [4.0, 2.0, 1.52, 1.14] and len(Net.calls) == 7, f"{waits} {len(Net.calls)}")

# Many searches: an address is never asked so slowly that one request for each could not be made in a round.
wide = Board({name: [(4470008000 + 100 * k + n, 2 * n + 2, False) for n in range(3)] for k, name in enumerate("ABCDEFGH")})
wide.refuse = lambda proxy, url: True
setup(wide.answer)
with FakeTime() as clock:
    fast(set(), keywords_list=list("ABCDEFGH"), budget_seconds=60)
check("eight searches, all refused: the waits stop growing at ten seconds (80 seconds for a round of eight), and the limit is kept",
      clock.slept == [4.0, 7.0, 11.0, 11.0, 11.0, 11.0] and clock.passed <= 60 and m.FAST_ROUND_SECONDS == 80, f"{clock.slept} {clock.passed:.0f}s")

# Several addresses, and LinkedIn refuses them all. Each is asked again only when its rest is over,
# and it is the clock that ends the scan, not a count of refusals: the next scan then follows at once.
asked_at = {}


def refuse_all(proxy, url):
    asked_at.setdefault(proxy, []).append(clock.passed)
    return FakeResponse(429)


setup(refuse_all, fast=True, LINKEDIN_PROXIES=POOL_TEXT, PROXY_SLOT=0, PROXY_RESERVED=1)
with FakeTime() as clock:
    watch(set(), budget_seconds=60)
check("three proxies and the runner's own address, all refused throughout: each address is asked again only after its rest, which grows (4, 7, 13, 25 seconds)",
      len(asked_at) == 4 and all(times == [0.0, 4.0, 11.0, 24.0, 49.0] for times in asked_at.values()), str(list(asked_at.values())))
check("... every page has its own tries, so the scan is ended by its time limit and the next one follows at once",
      m.SEARCH_STATS["cut"] == 1 and m.SEARCH_STATS["pages"] == m.SEARCH_STATS["failed"] == 3 and clock.passed <= 60, f"{m.SEARCH_STATS} {clock.passed:.0f}s")

# LinkedIn names the wait itself (Retry-After): it is obeyed, also when it reaches into the next scan.
setup(lambda proxy, url: FakeResponse(429, headers={"Retry-After": "40"}))
with FakeTime() as clock:
    watch(set(), budget_seconds=30)
    first_asked = len(Net.calls)
    check("LinkedIn says 'retry after 40 seconds' and the scan has 30 left: it asks once and stops, it does not ask again after a few seconds",
          first_asked == 1 and clock.passed < 1 and m.SEARCH_STATS["cut"] == 1, f"{first_asked} {clock.passed:.1f}s")
    watch(set(), budget_seconds=60)
    check("... and the next scan waits out the rest of the 40 seconds before it asks", len(Net.calls) == 2 and 40 <= clock.passed <= 42, f"{len(Net.calls)} {clock.passed:.1f}s")

# A posting that LinkedIn shows late stands among older and younger ones, on any page.
busy = Board({"Python Developer": [(4470007000 + n, (9 * n) % 28 + 1, False) for n in range(28)]})
setup(busy.answer)
with FakeTime():
    fast(set(), worth_marking=never)
known = set(m.SEARCH_SEEN)
busy.posts["Python Developer"].insert(17, (4470007900, 13, False))   # shown late: 13 minutes old already, in the middle of the second page
setup(busy.answer)
with FakeTime():
    found = fast(known)
check("a posting LinkedIn shows late, 13 minutes old and far down the list: it is found all the same, because the list is read to its end",
      "4470007900" in {j["job_id"] for j in found}, str(plan()))
busy.posts["Python Developer"].insert(5, (4470007901, 40, False))    # first shown when it is 40 minutes old
setup(busy.answer)
with FakeTime():
    found = fast(known | {"4470007900"})
check("a posting first shown when it is older than the half hour is not in the fast alert's list: that one it does not see",
      "4470007901" not in {j["job_id"] for j in found} and "4470007901" not in m.SEARCH_SEEN)
setup(busy.answer)
with FakeTime():
    found = search()
check("... it is left to the hourly report, which reads the whole hour", "4470007901" in {j["job_id"] for j in found}
      and all(window(url) == "r3601" for _, url in Net.calls))

# A posting whose description did not arrive is handed back to the next scan, which asks for it directly.
POSTED = [(4470005001, 6, False), (4470005002, 9, False)]
one = Board({"Python Developer": list(POSTED)})
describing = {"on": False}


def with_postings(proxy, url):
    if "/jobPosting/" in url:
        return FakeResponse(200, POSTING) if describing["on"] else FakeResponse(429)
    return one.answer(proxy, url)


def scan(known, carried=()):
    return m.collect_jobs(
        hours=1, target_count=0, delay=0, source="guest", keywords="Python Developer", location="Hyderabad",
        skip_ids=set(known) | {j["job_id"] for j in carried},
        search_options={"empty_pages_to_stop": 1, "budget_seconds": 60, "known_ids": set(known), "recent_minutes": 30, "in_progress": {}},
        jd_budget_seconds=30, carried=list(carried),
    )


setup(with_postings)
with FakeTime():
    first = scan(set())
check("LinkedIn refuses the descriptions: the postings come back without one",
      sorted(j["job_id"] for j in first) == ["4470005001", "4470005002"] and not any(j["description"] for j in first), str(first)[:200])
known = set(m.SEARCH_SEEN)
describing["on"] = True
first[0]["scraped_at"] = (m.datetime.now(m.timezone.utc) - m.timedelta(minutes=30)).isoformat()   # found half an hour ago, 6 minutes old then
too_old = dict(first[1], scraped_at=(m.datetime.now(m.timezone.utc) - m.timedelta(minutes=58)).isoformat())
setup(with_postings)
with FakeTime():
    second = scan(known, carried=[first[0], too_old])
requests_made = ["posting " + url.rsplit("/", 1)[1] if "/jobPosting/" in url else "search" for _, url in Net.calls]
check("handed back to the next scan: its description is asked for directly, and the search stays one request",
      requests_made == ["search", "posting 4470005001"] and [j["job_id"] for j in second] == ["4470005001"] and "Django" in second[0]["description"],
      f"{requests_made} {[j['job_id'] for j in second]}")
check("... its age is counted from when it was posted, not from when it was handed back", 0.55 < second[0]["age_hours"] < 0.65, str(second[0]["age_hours"]))
check("... and one that has left the search window meanwhile is dropped", "4470005002" not in {j["job_id"] for j in second})

# --- 8. real requests through real proxies, on this machine ----------------------------------------
m.requests.Session = REAL_SESSION


class Page(BaseHTTPRequestHandler):
    """The web page at the end: answers every request and counts it."""

    def do_GET(self):
        self.server.hits.append(self.path)
        body = b"the page itself"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Proxy(BaseHTTPRequestHandler):
    """A forwarding proxy for plain HTTP. One that refuses answers 429 itself and forwards nothing."""

    def do_GET(self):
        self.server.hits.append(self.headers.get("Proxy-Authorization", ""))
        if self.server.refusing:
            body, status = b"", 429
        else:
            straight = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with straight.open(self.path, timeout=10) as upstream:
                body, status = upstream.read(), 200
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def serve(handler, refusing=False):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.hits, server.refusing = [], refusing
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def closed_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


page, refuser, forwarder = serve(Page), serve(Proxy, refusing=True), serve(Proxy)
try:
    setup(LINKEDIN_PROXIES="\n".join([
        f"127.0.0.1:{refuser.server_address[1]}",                    # answers 429
        f"127.0.0.1:{closed_port()}",                                # nothing listens there
        f"127.0.0.1:{forwarder.server_address[1]}:user3:p@ss:w3",    # works, and wants a user name and password
    ]), PROXY_SLOT=0, PROXY_RESERVED=0)
    chain = m.linkedin_chain()
    url = f"http://127.0.0.1:{page.server_address[1]}/jobs"
    patient = m.LinkedInBackoff(base_delay=30.0)  # a refused link rests at least half a minute: longer than this part takes
    began = time.monotonic()
    response = m._get_search_page(chain, url, patient, time.monotonic() + 60, "a page on this machine")
    took = time.monotonic() - began
    check("real proxies: the page arrives", response is not None and response.text == "the page itself", str(response))
    check("... through the third proxy, after the first refused and the second was down",
          len(refuser.hits) == 1 and len(forwarder.hits) == 1 and len(page.hits) == 1, f"{len(refuser.hits)} {len(forwarder.hits)} {len(page.hits)}")
    check("... with the user name and password of a 'host:port:user:password' line",
          forwarder.hits == ["Basic " + base64.b64encode(b"user3:p@ss:w3").decode()], str(len(forwarder.hits)))
    check("... and without resting: the two bad proxies cost seconds, not a wait", took < 20, f"{took:.1f}s")
    response = m._get_search_page(chain, url, patient, time.monotonic() + 60, "a page on this machine")
    check("the next request goes straight to the proxy that works: the refusing one is left to rest",
          response is not None and len(refuser.hits) == 1 and len(forwarder.hits) == 2 and len(page.hits) == 2,
          f"{len(refuser.hits)} {len(forwarder.hits)} {len(page.hits)}")
    forwarder.refusing = True
    chain.refused(3, 600)  # this machine's own address, which would simply reach the page, is taken out by hand
    began = time.monotonic()
    try:
        m._get_search_page(chain, url, patient, time.monotonic() + 2, "a page on this machine")
        outcome = "answered"
    except m._SearchCutShort:
        outcome = "cut short"
    check("every address resting and two seconds left: the request is given up, not waited for",
          outcome == "cut short" and time.monotonic() - began < 10 and len(page.hits) == 2, f"{outcome} {time.monotonic() - began:.1f}s")
finally:
    for server in (page, refuser, forwarder):
        server.shutdown()
        server.server_close()

# --- 9. the public log -----------------------------------------------------------------------------
leaks = [line for line in Recorder.everything if any(secret in line for secret in SECRETS)]
check("nothing the script logged in all of the above holds a proxy's address, user name or password", not leaks, str(leaks[:3]))

print()
print("ALL PASS" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
