#!/usr/bin/env python3
"""Measure how LinkedIn's kept copies of a search are told apart: a few dozen requests, no more.

The fast alert asks each search for the postings of the last half hour and reads that list to its
end. Its log of 11 December 2026 showed that LinkedIn keeps the list it computed for a question
and hands the same list out again when the same question comes back - to anybody, and for a long
time: cards 40 minutes old in a list of "the last 30 minutes", and once the very list another
machine had been given 48 minutes earlier. A watcher that asks the same question every two
minutes then mostly reads an old copy, and a new posting is not in it.

A question nobody has asked before is answered afresh. This measures what makes a question a new
one for LinkedIn. For two searches that the watchers have asked all day it reads, a few seconds
apart, the old question (f_TPR=r1800) and the same search changed in one way at a time:

  1. one second more (r1801);
  2. a number of seconds further off;
  3. the old number of seconds with the extra parameters LinkedIn's own pages send along
     (position, pageNum), and with a parameter LinkedIn does not know;
  4. the keyword in small letters;
  5. the number of seconds an earlier run of this measurement asked for.

and prints, for each list: how many cards, how old they are, how many are older than the time
asked for (those can only come from a copy), and which postings two lists share.

It reads no candidate, sends nothing, and prints no title or company: only counts, ages in minutes
and the last five digits of posting numbers. It asks slowly, and stops at the eighth refusal.

    python tools/linkedin_pages.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import job_match_runner as core  # noqa: E402

FIRST = ("Software Engineer", "Hyderabad")
SECOND = ("Data Analyst", "Bengaluru")
MAX_REQUESTS = 36
MAX_REFUSALS = 8
PAUSE = 15.0
WAIT_AFTER_REFUSAL = 40.0
PAGE_SIZE = 10
# What the run before this one asked for (Software Engineer / Hyderabad, 19:28 UTC on 11 December 2026):
# is the list it was given then still handed out?
EARLIER_NUMBER = 2116
# What an answer says about where it came from. Names only that carry no secret.
HEADERS_SHOWN = ("age", "cache-control", "expires", "x-cache", "via", "x-li-pop", "x-li-fabric", "x-li-proto")

made = 0
refusals = 0
began = time.monotonic()
headers_printed = 0


def page(term: str, city: str, window: str, start: int, extra: str = ""):
    """One result page, asked as the fast alert asks: (status, [(job id, age in hours or None)])."""
    global made, refusals, headers_printed
    url = core._search_url(term, city, window, False, start, True) + extra
    response = None
    for _ in range(3):
        if made >= MAX_REQUESTS or refusals >= MAX_REFUSALS:
            return 0, []
        made += 1
        try:
            response = core.requests.get(url, headers=core._get_browser_headers(), timeout=25)
        except core.requests.RequestException as exc:
            print(f"      request failed: {type(exc).__name__}")
            time.sleep(PAUSE)
            return -1, []
        time.sleep(PAUSE)
        if response.status_code not in (429, 999, 403):
            break
        refusals += 1
        print(f"      refused (HTTP {response.status_code}) at request {made}, {time.monotonic() - began:.0f}s in; "
              f"Retry-After: {response.headers.get('Retry-After', 'not given')}")
        time.sleep(WAIT_AFTER_REFUSAL)
    if response is None or response.status_code != 200:
        return (response.status_code if response is not None else 0), []
    if headers_printed < 6:
        headers_printed += 1
        shown = [f"{name}: {response.headers[name][:60]}" for name in HEADERS_SHOWN if name in response.headers]
        print(f"      headers: {'; '.join(shown) if shown else 'none of ' + ', '.join(HEADERS_SHOWN)}")
    cards = []
    items = core.BeautifulSoup(response.text, "html.parser").find_all("li") if response.text.strip() else []
    for item in items:
        parsed = core._card_record(item, 1.0, city, False, False)
        if parsed is not None:
            cards.append((parsed[0], parsed[1]))
    return 200, cards


def minutes(age) -> str:
    return "?" if age is None else str(round(age * 60))


def whole_list(name: str, term: str, city: str, seconds: int, extra: str = "", pages: int = 4):
    """Every page of one list. Returns {job id: age in hours}, or None when it could not be read to its end."""
    asked_at = time.monotonic() - began
    print(f"-- {name}: f_TPR=r{seconds}{' with ' + extra if extra else ''}, asked {asked_at:.0f}s in")
    found = {}
    start = 0
    complete = False
    for _ in range(pages):
        status, cards = page(term, city, f"r{seconds}", start, extra)
        if status != 200:
            print(f"   start={start}: HTTP {status}")
            break
        for job_id, age in cards:
            found.setdefault(job_id, age)
        if len(cards) < PAGE_SIZE:
            complete = True
            break
        start += PAGE_SIZE
    ages = sorted(age for age in found.values() if age is not None)
    late = [age for age in ages if age * 60 > seconds / 60 + 1.5]
    print(f"   {len(found)} posting(s), minutes old: [{' '.join(minutes(age) for age in ages)}]")
    print(f"      older than the {seconds / 60:.0f} minutes asked for: {len(late)}"
          + (f" (the oldest {minutes(late[-1])} min: A COPY AT LEAST {round(late[-1] * 60 - seconds / 60)} MINUTES OLD)" if late else "")
          + f"; read to its end: {'yes' if complete else 'NO'}")
    if found:
        print(f"      numbers end in: {' '.join(sorted(job_id[-5:] for job_id in found))}")
    return found if complete else None


def against(first_name: str, first, second_name: str, second) -> None:
    """Which postings two lists share, and how old the ones are that only one of them holds."""
    if first is None or second is None:
        print(f"   {first_name} against {second_name}: not compared, one of them was not read to its end")
        return
    only_first = sorted((first[j] for j in set(first) - set(second)), key=lambda age: -1 if age is None else age)
    only_second = sorted((second[j] for j in set(second) - set(first)), key=lambda age: -1 if age is None else age)
    print(f"   {first_name} against {second_name}: {len(set(first) & set(second))} in both; "
          f"only in {first_name}: {len(only_first)} (minutes old: {' '.join(minutes(a) for a in only_first) or '-'}); "
          f"only in {second_name}: {len(only_second)} (minutes old: {' '.join(minutes(a) for a in only_second) or '-'})")


def main() -> int:
    # Values that no earlier run of this measurement has asked for: they follow the clock.
    turn = int(time.time() // 60) % 400
    print(f"LinkedIn lists: at most {MAX_REQUESTS} requests, {PAUSE:g}s apart. This run's own number: {turn}.")
    term, city = FIRST
    print(f"== {term} / {city}")
    one_more = whole_list("one second more than the old question", term, city, 1801)
    unknown = whole_list("the old number, with a parameter LinkedIn does not know", term, city, 1800, f"&asked={turn}{int(time.time()) % 100000}")
    old = whole_list("the old question", term, city, 1800)
    new = whole_list("a number of seconds further off", term, city, 1800 + 61 + turn)
    site = whole_list("the old number, with LinkedIn's own extra parameters", term, city, 1800, f"&position={1 + turn}&pageNum=0")
    small = whole_list("the old number, the keyword in small letters", term.lower(), city, 1800)
    earlier = whole_list("the number the run before this one asked for, at 19:28 UTC", term, city, EARLIER_NUMBER)
    for name, found in (("one second more", one_more), ("the unknown parameter", unknown), ("the extra parameters", site),
                        ("small letters", small), ("the earlier number", earlier)):
        against(name, found, "the old question", old)
        against(name, found, "the number further off", new)
    term, city = SECOND
    print(f"== {term} / {city}")
    one_more = whole_list("one second more than the old question", term, city, 1801)
    old = whole_list("the old question", term, city, 1800)
    new = whole_list("a number of seconds further off", term, city, 1800 + 111 + turn)
    against("one second more", one_more, "the old question", old)
    against("one second more", one_more, "the number further off", new)
    against("the old question", old, "the number further off", new)
    print(f"Requests made: {made}. Refusals: {refusals}. Seconds: {time.monotonic() - began:.0f}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
