"""Offline checks of how LinkedIn is asked: the proxy chains, the time limits, and the fast alert's short searches.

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

    def __enter__(self):
        self.real = (m.time.monotonic, m.time.sleep, m.random.uniform)
        self.now = self.began = 5000.0
        self.slept = []
        m.time.monotonic = lambda: self.now
        m.time.sleep = self.sleep
        m.random.uniform = lambda low, high: low  # no jitter: every wait is its shortest
        return self

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += max(0.0, seconds)

    @property
    def passed(self):
        return self.now - self.began

    def __exit__(self, *exc):
        m.time.monotonic, m.time.sleep, m.random.uniform = self.real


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


class Board:
    """A stand-in for LinkedIn's search: for each keyword its postings, newest first, ten to a page."""

    def __init__(self, posts):
        self.posts = posts            # keyword -> [(job id, minutes since posted, Easy Apply?)]
        self.refuse = lambda proxy, url: False
        self.shuffled = False

    def answer(self, proxy, url):
        if self.refuse(proxy, url):
            return FakeResponse(429)
        keyword, easy, start, _ = asked(url)
        rows = [row for row in self.posts.get(keyword, []) if row[2] or not easy][start:start + 10]
        if self.shuffled:
            rows = rows[1:] + rows[:1]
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

# --- 7. the fast alert's searches: newest first, and no further than they are new --------------------
POSTS = [(4470001000 + n, 2 * n + 2, n in (0, 5, 12)) for n in range(25)]  # 25 postings, 2 to 50 minutes old, three of them Easy Apply
EASY_IDS = {"4470001000", "4470001005", "4470001012"}
SEARCH = "Python Developer|Hyderabad"

board = Board({"Python Developer": list(POSTS)})
setup(board.answer)
caught_up = {}
with FakeTime():
    found = search(known_ids=set(), caught_up=caught_up)
plan = [asked(url) for _, url in Net.calls]
check("first reading: every page, newest first", len(found) == 25 and all(newest for *_, newest in plan)
      and [(easy, start) for _, easy, start, _ in plan] == [(False, 0), (False, 10), (False, 20), (False, 30), (True, 0), (True, 10)], str(plan))
check("first reading: Easy Apply is told apart by the second query", {j["job_id"] for j in found if j["is_easy_apply"]} == EASY_IDS
      and all(j["apply_type"] == ("⚡ Easy Apply" if j["is_easy_apply"] else "Normal Apply") for j in found))
check("first reading: the search is now caught up, and every card it showed is remembered",
      set(caught_up) == {SEARCH} and len(caught_up[SEARCH]) == 25 and len(m.SEARCH_SEEN) == 25)
known = set(m.SEARCH_SEEN)

setup(board.answer)
with FakeTime():
    search(known_ids=known, caught_up=caught_up)
check("nothing new: one request, and the Easy Apply query is not made", [asked(url)[1:3] for _, url in Net.calls] == [(False, 0)], str(Net.calls))
check("... and the search stays caught up", set(caught_up) == {SEARCH})

board.posts["Python Developer"].insert(0, (4470002000, 1, False))
setup(board.answer)
with FakeTime():
    found = search(known_ids=known, caught_up=caught_up)
new = [j for j in found if j["job_id"] not in known]
check("one new posting: it is found, in three requests", [j["job_id"] for j in new] == ["4470002000"]
      and [asked(url)[1:3] for _, url in Net.calls] == [(False, 0), (False, 10), (True, 0)], str([asked(u)[1:3] for _, u in Net.calls]))
check("... and labelled Normal Apply, because the Easy Apply list does not hold it", new and new[0]["apply_type"] == "Normal Apply")
known.add("4470002000")

board.posts["Python Developer"].insert(0, (4470002001, 1, True))
setup(board.answer)
with FakeTime():
    found = search(known_ids=known, caught_up=caught_up)
new = [j for j in found if j["job_id"] not in known]
check("a new Easy Apply posting is labelled so", [(j["job_id"], j["apply_type"]) for j in new] == [("4470002001", "⚡ Easy Apply")], str(new)[:200])
known.add("4470002001")

board.shuffled = True
setup(board.answer)
with FakeTime():
    search(known_ids=known, caught_up=caught_up)
check("a page LinkedIn did not sort by date is not trusted: every page is read", len(Net.calls) == 4 and set(caught_up) == {SEARCH}, str(len(Net.calls)))
board.shuffled = False

setup(board.answer)
with FakeTime():
    search(known_ids=known, caught_up=caught_up, read_in_full={"Python Developer"})
check("a keyword whose turn it is to be read in full: every page, but still no Easy Apply query when nothing is new",
      [asked(url)[1:3] for _, url in Net.calls] == [(False, 0), (False, 10), (False, 20), (False, 30)], str([asked(u)[1:3] for _, u in Net.calls]))
setup(board.answer)
with FakeTime():
    search(known_ids=known, caught_up=caught_up, read_in_full={"Django"})
check("... when it is another keyword's turn, this one still ends at its first page", len(Net.calls) == 1 and set(caught_up) == {SEARCH}, str(len(Net.calls)))

# A reading that LinkedIn refused in the middle adds nothing to the search's record: the next one
# starts at the top again and reads down to the part shown before. No further: a refused scan must
# not make the next one ask for more.
board.posts["Python Developer"][0:0] = [(4470003000 + n, 1, False) for n in range(12)]  # twelve new postings: more than one page
board.refuse = lambda proxy, url: asked(url)[2] >= 10                                    # page 1 is refused
before = {name: set(cards) for name, cards in caught_up.items()}
setup(board.answer)
with FakeTime():
    found = search(known_ids=known, caught_up=caught_up, budget_seconds=60)
known |= {j["job_id"] for j in found}
check("a reading cut off by a refusal: what it found is handed on, and the search's record stays as the last complete reading left it",
      caught_up == before and len([j for j in found if j["job_id"].startswith("44700030")]) == 10, f"{len(caught_up.get(SEARCH, ()))} {len(found)}")
board.refuse = lambda proxy, url: False
setup(board.answer)
with FakeTime():
    found = search(known_ids=known, caught_up=caught_up)
new = sorted(j["job_id"] for j in found if j["job_id"] not in known)
plan = [asked(url)[1:3] for _, url in Net.calls]
check("... so the next reading finds the two postings behind the first page: from the top down to the part shown before, and no further",
      new == ["4470003010", "4470003011"] and plan == [(False, 0), (False, 10), (False, 20), (True, 0)]
      and len(caught_up[SEARCH]) == len(before[SEARCH]) + 12, f"{new} {plan}")

# Several keywords: first the newest page of every search, then the deeper pages.
KEYWORDS = ["A", "B", "C"]
FIRST_PAGES = [("A", 0), ("B", 0), ("C", 0)]


def three_keywords():
    """Fifteen postings under each of three keywords: two result pages, and an empty third."""
    return Board({name: [(4470004000 + 100 * k + n, 2 * n + 2, False) for n in range(15)] for k, name in enumerate(KEYWORDS)})


def route():
    """The requests of the last search as (keyword, first result). The Easy Apply queries are left out."""
    return [(keyword, start) for keyword, easy, start, _ in (asked(url) for _, url in Net.calls) if not easy]


def watch(known, caught_up, **more):
    return search(known_ids=known, caught_up=caught_up, keywords_list=KEYWORDS, **more)


many = three_keywords()
setup(many.answer)
caught_up = {}
with FakeTime():
    found = watch(set(), caught_up)
check("three keywords: the newest page of each is read before the second page of any",
      route() == FIRST_PAGES + [("A", 10), ("A", 20), ("B", 10), ("B", 20), ("C", 10), ("C", 20)] and len(found) == 45, str(route()))
check("... all three are caught up, and the search did not run out of time",
      len(caught_up) == 3 and m.SEARCH_STATS["cut"] == 0 and m.SEARCH_STATS["next_term"] == 0, f"{caught_up} {m.SEARCH_STATS}")
known = set(m.SEARCH_SEEN)

setup(many.answer)
with FakeTime():
    watch(known, caught_up)
check("nothing new under three keywords: three requests in all", route() == FIRST_PAGES and len(Net.calls) == 3, str(len(Net.calls)))

caught_up.pop("B|Hyderabad")                       # B was not read to its end the time before
many.posts["C"].insert(0, (4470004900, 1, False))      # and C has a new posting
setup(many.answer)
with FakeTime():
    found = watch(known, caught_up)
check("the deeper pages: a search that can end early (C, which has news) comes before a full reading (B)",
      route() == FIRST_PAGES + [("C", 10), ("B", 10), ("B", 20)], str(route()))
check("... the new posting is found, and every search is caught up again", "4470004900" in {j["job_id"] for j in found} and len(caught_up) == 3, str(caught_up))

# Out of time among the first pages: the next search begins with the keyword that was not read.
many = three_keywords()
many.refuse = lambda proxy, url: asked(url)[0] != "A"
setup(many.answer)
caught_up = {}
with FakeTime() as clock:
    found = watch(set(), caught_up, budget_seconds=20)
check("out of time at the second keyword: what the first one's newest page showed is kept, the limit is not passed",
      len(found) == 10 and clock.passed <= 20 + TINY and m.SEARCH_STATS["cut"] == 1, f"{len(found)} {clock.passed:.1f}s {m.SEARCH_STATS}")
check("... no search was read to its end, so none counts as caught up", caught_up == {}, str(caught_up))
check("... the next search begins with the second keyword", m.SEARCH_STATS["next_term"] == 1, str(m.SEARCH_STATS))
many.refuse = lambda proxy, url: False
setup(many.answer)
with FakeTime():
    watch(set(), caught_up, first_term=1)
check("a search begins with the keyword it is told to, and still asks for all of them",
      route()[:3] == [("B", 0), ("C", 0), ("A", 0)] and len(route()) == 9 and len(caught_up) == 3, str(route()))
check("... and when it finishes, the next one begins where this one began", m.SEARCH_STATS["next_term"] == 1 and m.SEARCH_STATS["cut"] == 0, str(m.SEARCH_STATS))
many.refuse = lambda proxy, url: True
before = {name: set(cards) for name, cards in caught_up.items()}
setup(many.answer)
with FakeTime() as clock:
    watch(set(), caught_up, first_term=2, budget_seconds=60)
    still_resting = m.linkedin_chain().next_link()
check("refused from the first request: it moves on by one keyword, so no keyword is stuck behind another",
      m.SEARCH_STATS["next_term"] == 0 and clock.passed <= 60 + TINY and m.SEARCH_STATS["failed"] == m.SEARCH_STATS["pages"] == 1, f"{m.SEARCH_STATS} {clock.passed:.1f}s")
check("... the waits grow while the address goes on being refused: 4, 7, 13, 25 seconds, and the next wait is not begun",
      clock.slept == [4.0, 7.0, 13.0, 25.0] and [keyword for keyword, _ in route()] == ["C"] * 5, f"{clock.slept} {route()}")
check("... and that wait is kept by the next scan: the address is not asked again before it is over",
      still_resting == (0, 25.0), str(still_resting))
check("... and the refused scan leaves every search's record as it was", caught_up == before and len(before) == 3, str(sorted(caught_up)))
many.refuse = lambda proxy, url: False
setup(many.answer)
with FakeTime():
    watch({str(job_id) for rows in many.posts.values() for job_id, _, _ in rows}, caught_up)
check("... so the scan after it has nothing more to read because of the refusal: the three newest pages, three requests",
      route() == FIRST_PAGES and len(Net.calls) == 3, str(route()))

# Out of time among the deeper pages: the first full reading of the next search goes to another keyword.
many = three_keywords()
many.refuse = lambda proxy, url: asked(url)[2] >= 10
setup(many.answer)
caught_up = {}
with FakeTime() as clock:
    found = watch(set(), caught_up, budget_seconds=20)
check("out of time among the deeper pages: the newest page of every keyword had been read first",
      route()[:3] == FIRST_PAGES and len(found) == 30 and clock.passed <= 20 + TINY, f"{route()} {len(found)} {clock.passed:.1f}s")
check("... and the next search gives its first full reading to the next keyword, not to the same one again",
      m.SEARCH_STATS["next_term"] == 1 and m.SEARCH_STATS["cut"] == 1 and caught_up == {}, f"{m.SEARCH_STATS} {caught_up}")
many.refuse = lambda proxy, url: False
setup(many.answer)
with FakeTime():
    watch(set(), caught_up, first_term=1)
check("... which it does: first pages B, C, A, then the full readings in the same order",
      route() == [("B", 0), ("C", 0), ("A", 0), ("B", 10), ("B", 20), ("C", 10), ("C", 20), ("A", 10), ("A", 20)], str(route()))

# News under every keyword while LinkedIn refuses every second page.
known = set(m.SEARCH_SEEN)
for k, name in enumerate(KEYWORDS):
    many.posts[name].insert(0, (4470004950 + k, 1, False))
many.refuse = lambda proxy, url: asked(url)[2] >= 10
before = {name: set(cards) for name, cards in caught_up.items()}
setup(many.answer)
with FakeTime():
    found = watch(known, caught_up, budget_seconds=20)
new = sorted(j["job_id"] for j in found if j["job_id"] not in known)
check("news under every keyword and no search can be finished: all three new postings are found all the same",
      new == ["4470004950", "4470004951", "4470004952"], str(new))
check("... the searches' records are left as they were", caught_up == before and len(before) == 3 and m.SEARCH_STATS["cut"] == 1, str(sorted(caught_up)))
many.refuse = lambda proxy, url: False
setup(many.answer)
with FakeTime():
    watch(known | set(new), caught_up)
check("... so the next scan reads each search from the top down to the part shown before: two pages each, and no full reading",
      route() == FIRST_PAGES + [("A", 10), ("B", 10), ("C", 10)] and len(Net.calls) == 6, str(route()))

# A posting the watcher knows from another keyword's search must not end this search early.
other = Board({"B": [(4470006100 + n, 2 * n + 30, False) for n in range(15)]})
setup(other.answer)
caught_up = {}
with FakeTime():
    search(known_ids=set(), caught_up=caught_up, keywords_list=["B"])
known = set(m.SEARCH_SEEN)
shared = [(4470006000 + n, n + 1, False) for n in range(10)]   # ten new postings that keyword A's search has shown already
other.posts["B"][0:0] = shared + [(4470006050, 12, False)]     # and beneath them one that only this keyword lists
known |= {str(job_id) for job_id, _, _ in shared}
setup(other.answer)
with FakeTime():
    found = search(known_ids=known, caught_up=caught_up, keywords_list=["B"])
check("a first page full of postings known from another keyword: the search reads on and finds the new one beneath them",
      "4470006050" in {j["job_id"] for j in found} and route() == [("B", 0), ("B", 10), ("B", 20)], str(route()))
setup(other.answer)
with FakeTime():
    search(known_ids=known, caught_up=caught_up, keywords_list=["B"])
check("... after which the search has shown them itself, and ends at its first page again", route() == [("B", 0)], str(route()))


# Made-up histories of a watcher: postings arrive, LinkedIn refuses now and then, the time is short.
# Whatever happens, a search that counts as caught up must have nothing it has not shown beneath
# something it has, because that is where the next scan stops reading.
def history(seed):
    """One history. Returns what went wrong in it, or an empty text."""
    rng = random.Random(seed)
    names = ["A", "B", "C"]
    listed = {name: [] for name in names}   # newest first: (job id, the minute it was posted, Easy Apply?)
    serial = [4480000000 + seed * 1000]
    minute = 0

    def post(count):
        for _ in range(count):
            serial[0] += 1
            for name in rng.sample(names, rng.choice([1, 1, 2, 3])):
                listed[name].insert(0, (serial[0], minute, rng.random() < 0.3))

    def scan(refusing, budget, in_full, look_back=0.0):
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
        with FakeTime() as clock:
            found = search(known_ids=set(state["known"]), caught_up=state["caught_up"], keywords_list=names, full_due=state["due"],
                           read_in_full=in_full, first_term=state["first_term"], budget_seconds=budget, look_back_hours=look_back)
        returned = {j["job_id"] for j in found}
        state["known"] |= m.SEARCH_SEEN
        state["returned"] |= returned
        state["first_term"] = m.SEARCH_STATS["next_term"]
        if clock.passed > budget + 0.5:
            return f"took {clock.passed:.1f}s of {budget}s"
        if not m.SEARCH_SEEN <= returned:
            return "a card was seen but not handed on"
        for name in names:
            shown = state["caught_up"].get(f"{name}|Hyderabad")
            if shown is None:
                continue
            marks = [str(job_id) in shown for job_id, _, _ in listed[name]]
            if marks != sorted(marks):
                return f"{name} counts as caught up with a posting it never showed beneath one it did"
        return ""

    state = {"known": set(), "caught_up": {}, "first_term": 0, "returned": set(), "due": []}
    look_back = rng.choice([0.0, 0.25])
    minute = -30
    while minute < 0:
        post(rng.choice([0, 1, 2]))
        minute += 1
    for _ in range(rng.randint(4, 9)):
        post(rng.choice([0, 0, 1, 2, 3, 12]))
        wrong = scan(rng.choice(["none", "none", "some", "deep", "all", "late"]), rng.choice([8, 15, 30, 60]),
                     {name for name in names if rng.random() < 0.2}, look_back)
        if wrong:
            return wrong
        minute += 2
    for _ in range(4):   # LinkedIn answers again, and there is time: one full reading that is still due per scan
        wrong = scan("none", 600, set())
        if wrong:
            return wrong
    everything = {str(job_id) for rows in listed.values() for job_id, _, _ in rows}
    if not everything <= state["returned"]:
        return f"{len(everything - state['returned'])} posting(s) were never handed on"
    if len(state["caught_up"]) != 3:
        return "not every search is caught up at the end"
    if state["due"]:
        return f"{len(state['due'])} full reading(s) are still due after four quiet scans"
    scan("none", 600, set())
    if len(Net.calls) != 3:
        return f"a scan with nothing new took {len(Net.calls)} requests"
    return ""


level = m.LOG.level
m.LOG.setLevel(logging.CRITICAL)   # thousands of refusals are played through; their warnings would fill the log
wrong = [(seed, problem) for seed, problem in ((seed, history(seed)) for seed in range(HISTORIES)) if problem]
m.LOG.setLevel(level)
check(f"{HISTORIES} made-up histories with refusals and short time limits: no posting is ever passed over, and every scan keeps its limit",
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
    watch(set(), {}, budget_seconds=600)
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
    watch(set(), {}, budget_seconds=600)
waits = [round(seconds, 2) for seconds in clock.slept if seconds >= 1]
check("refused once: the next few requests keep a pause that shrinks, and then there is none",
      waits == [4.0, 2.0, 1.52, 1.14] and len(Net.calls) > 8, f"{waits} {len(Net.calls)}")

# Many searches: an address is never asked so slowly that their newest pages could not be read in a round.
wide = Board({name: [(4470008000 + 100 * k + n, 2 * n + 2, False) for n in range(3)] for k, name in enumerate("ABCDEFGH")})
wide.refuse = lambda proxy, url: True
setup(wide.answer)
with FakeTime() as clock:
    search(known_ids=set(), caught_up={}, keywords_list=list("ABCDEFGH"), budget_seconds=60)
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
    watch(set(), {}, budget_seconds=60)
check("three proxies and the runner's own address, all refused throughout: each address is asked again only after its rest, which grows (4, 7, 13, 25 seconds)",
      len(asked_at) == 4 and all(times == [0.0, 4.0, 11.0, 24.0, 49.0] for times in asked_at.values()), str(list(asked_at.values())))
check("... every page has its own tries, so the scan is ended by its time limit and the next one follows at once",
      m.SEARCH_STATS["cut"] == 1 and m.SEARCH_STATS["pages"] == m.SEARCH_STATS["failed"] == 3 and clock.passed <= 60, f"{m.SEARCH_STATS} {clock.passed:.0f}s")

# LinkedIn names the wait itself (Retry-After): it is obeyed, also when it reaches into the next scan.
many = three_keywords()
many.refuse = lambda proxy, url: True
real_answer = many.answer
setup(lambda proxy, url: FakeResponse(429, headers={"Retry-After": "40"}))
with FakeTime() as clock:
    watch(set(), {}, budget_seconds=30)
    first_asked = len(Net.calls)
    check("LinkedIn says 'retry after 40 seconds' and the scan has 30 left: it asks once and stops, it does not ask again after a few seconds",
          first_asked == 1 and clock.passed < 1 and m.SEARCH_STATS["cut"] == 1, f"{first_asked} {clock.passed:.1f}s")
    watch(set(), {}, budget_seconds=60)
    check("... and the next scan waits out the rest of the 40 seconds before it asks", len(Net.calls) == 2 and 40 <= clock.passed <= 42, f"{len(Net.calls)} {clock.passed:.1f}s")

# A posting that LinkedIn shows late stands among older ones. The look-back finds it at once.
busy = Board({"Python Developer": [(4470007000 + n, n + 1, False) for n in range(30)]})   # one posting a minute
setup(busy.answer)
caught_up = {}
with FakeTime():
    search(known_ids=set(), caught_up=caught_up)
known = set(m.SEARCH_SEEN)
busy.posts["Python Developer"].insert(12, (4470007900, 13, False))   # shown late: 13 minutes old, on the second page
setup(busy.answer)
with FakeTime():
    found = search(known_ids=known, caught_up=dict(caught_up))
check("without a look-back, a search with nothing new on its first page ends there, and a posting shown late on the second is not seen",
      len(Net.calls) == 1 and "4470007900" not in {j["job_id"] for j in found}, str(len(Net.calls)))
setup(busy.answer)
with FakeTime():
    found = search(known_ids=known, caught_up=caught_up, look_back_hours=0.25)
check("with a look-back of 15 minutes the search reads on until it reaches postings that old, and finds it",
      "4470007900" in {j["job_id"] for j in found} and [start for _, _, start, _ in (asked(u) for _, u in Net.calls) if start >= 0][:3] == [0, 10, 20],
      str([asked(u)[1:3] for _, u in Net.calls]))
setup(busy.answer)
with FakeTime():
    search(known_ids=known | {"4470007900"}, caught_up=caught_up, look_back_hours=0.25)
check("... a busy search then costs two requests when nothing is new: down to the page that reaches 15 minutes back",
      [asked(u)[1:3] for _, u in Net.calls] == [(False, 0), (False, 10)], str([asked(u)[1:3] for _, u in Net.calls]))

# One full reading per scan. The turns wait in a queue, and a reading that was not completed keeps its place.
many = three_keywords()
setup(many.answer)
caught_up, due = {}, []
with FakeTime():
    watch(set(), caught_up, full_due=due)
known = set(m.SEARCH_SEEN)
check("the first reading of every search is a full one, and leaves nothing waiting", len(caught_up) == 3 and due == [], str(due))
setup(many.answer)
with FakeTime():
    watch(known, caught_up, read_in_full={"B", "C"}, full_due=due)
check("two keywords' turns in one scan: one is read in full by it, the other waits for the next scan",
      route() == FIRST_PAGES + [("B", 10), ("B", 20)] and due == ["C|Hyderabad"], f"{route()} {due}")
many.refuse = lambda proxy, url: True
setup(many.answer)
with FakeTime():
    watch(known, caught_up, read_in_full={"A"}, full_due=due, budget_seconds=20)
check("a scan that is refused: the reading that was due stays first in the queue, and the keyword whose turn came joins behind it",
      due == ["C|Hyderabad", "A|Hyderabad"], str(due))
many.refuse = lambda proxy, url: False
setup(many.answer)
with FakeTime():
    watch(known, caught_up, full_due=due)
check("... the next scan gives C its full reading, although it is nobody's turn, and A's waits one scan more",
      route() == FIRST_PAGES + [("C", 10), ("C", 20)] and due == ["A|Hyderabad"], f"{route()} {due}")
setup(many.answer)
with FakeTime():
    watch(known, caught_up, full_due=due)
check("... then A's", route() == FIRST_PAGES + [("A", 10), ("A", 20)] and due == [], f"{route()} {due}")
setup(many.answer)
with FakeTime():
    watch(known, caught_up, full_due=due)
check("... and a scan with nothing due and nothing new asks for the three newest pages and no more", route() == FIRST_PAGES and len(Net.calls) == 3, str(route()))

# Among the deeper pages, a search that holds something new goes first: its second query marks it Easy Apply.
many = three_keywords()
setup(many.answer)
caught_up = {}
with FakeTime():
    watch(set(), caught_up)
known = set(m.SEARCH_SEEN)
caught_up.pop("A|Hyderabad")                             # A must be read in full
many.posts["C"].insert(0, (4470004990, 1, True))         # C has a new Easy Apply posting
setup(many.answer)
with FakeTime():
    found = watch(known, caught_up)
steps = [(keyword, easy, start) for keyword, easy, start, _ in (asked(url) for _, url in Net.calls)]
check("the search holding a new posting is finished first, Easy Apply query and all, before another search's full reading",
      steps[:3] == [("A", False, 0), ("B", False, 0), ("C", False, 0)]
      and steps[3:7] == [("C", False, 10), ("C", True, 0), ("C", True, 10), ("A", False, 10)]
      and [j["apply_type"] for j in found if j["job_id"] == "4470004990"] == ["⚡ Easy Apply"], str(steps))

# A posting whose description did not arrive is handed back to the next scan, which asks for it directly.
POSTED = [(4470005001, 6, False), (4470005002, 9, False)]
one = Board({"Python Developer": list(POSTED)})
describing = {"on": False}


def with_postings(proxy, url):
    if "/jobPosting/" in url:
        return FakeResponse(200, POSTING) if describing["on"] else FakeResponse(429)
    return one.answer(proxy, url)


def scan(known, caught_up, carried=()):
    return m.collect_jobs(
        hours=1, target_count=0, delay=0, source="guest", keywords="Python Developer", location="Hyderabad",
        skip_ids=set(known) | {j["job_id"] for j in carried},
        search_options={"empty_pages_to_stop": 1, "budget_seconds": 60, "known_ids": set(known), "caught_up": caught_up},
        jd_budget_seconds=30, carried=list(carried),
    )


setup(with_postings)
caught_up = {}
with FakeTime():
    first = scan(set(), caught_up)
check("LinkedIn refuses the descriptions: the postings come back without one",
      sorted(j["job_id"] for j in first) == ["4470005001", "4470005002"] and not any(j["description"] for j in first), str(first)[:200])
known = set(m.SEARCH_SEEN)
describing["on"] = True
first[0]["scraped_at"] = (m.datetime.now(m.timezone.utc) - m.timedelta(minutes=30)).isoformat()   # found half an hour ago, 6 minutes old then
too_old = dict(first[1], scraped_at=(m.datetime.now(m.timezone.utc) - m.timedelta(minutes=58)).isoformat())
setup(with_postings)
with FakeTime():
    second = scan(known, caught_up, carried=[first[0], too_old])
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
