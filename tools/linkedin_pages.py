#!/usr/bin/env python3
"""Measure whether the hourly report's search is answered from a copy LinkedIn has kept.

What two earlier runs of this measurement showed, on 11 December 2026: LinkedIn keeps the list it
computed for a question and hands the same list out again when the same question comes back, to
anybody and for a long time. Asked for "the last 1800 seconds", which the fast-alert watchers had
been asking for an hour, a search returned cards 41 to 60 minutes old and nothing newer; asked at
the same moment for 2116 seconds, or for 1801, it returned the current list. The parameters
LinkedIn's own pages send along (position, pageNum) made no difference. The fast alert therefore
asks with a number of seconds that follows the clock.

The hourly report asks the same question every hour too: "the last 3600 seconds", Easy Apply
first, in LinkedIn's own order. This run reads the first page of that question and of the same
search with a number of seconds nobody has asked for, a few seconds apart, and prints how old the
cards are. A card older than the hour asked for can only come from a copy.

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
# What an answer says about where it came from. Names only that carry no secret.
HEADERS_SHOWN = ("age", "cache-control", "expires", "x-cache", "via", "x-li-pop", "x-li-fabric", "x-li-proto")

made = 0
refusals = 0
began = time.monotonic()
headers_printed = 0


def page(term: str, city: str, window: str, start: int, easy: bool = False, newest: bool = True):
    """One result page, asked as the fast alert asks: (status, [(job id, age in hours or None)])."""
    global made, refusals, headers_printed
    url = core._search_url(term, city, window, easy, start, newest)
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
        parsed = core._card_record(item, 1.0, city, False, easy)
        if parsed is not None:
            cards.append((parsed[0], parsed[1]))
    return 200, cards


def minutes(age) -> str:
    return "?" if age is None else str(round(age * 60))


def whole_list(name: str, term: str, city: str, seconds: int, easy: bool = False, newest: bool = True, pages: int = 4):
    """Every page of one list. Returns {job id: age in hours}, or None when it could not be read to its end."""
    asked_at = time.monotonic() - began
    print(f"-- {name}: f_TPR=r{seconds}{', Easy Apply only' if easy else ''}{', newest first' if newest else ''}, asked {asked_at:.0f}s in")
    found = {}
    start = 0
    complete = False
    for _ in range(pages):
        status, cards = page(term, city, f"r{seconds}", start, easy, newest)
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
    return found if complete or pages == 1 else None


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
    # Numbers of seconds that no earlier run of this measurement has asked for: they follow the clock.
    turn = int(time.time() // 60) % 400
    print(f"LinkedIn lists: at most {MAX_REQUESTS} requests, {PAUSE:g}s apart. This run's own number: {turn}.")
    for number, (term, city) in enumerate((FIRST, SECOND)):
        print(f"== {term} / {city}: the first page of each list")
        new = 3600 + 61 + turn + 50 * number
        hour = whole_list("the hourly report's own question", term, city, 3600, newest=False, pages=1)
        fresh = whole_list("a number of seconds not asked for before", term, city, new, newest=False, pages=1)
        hour_easy = whole_list("the hourly report's own question", term, city, 3600, easy=True, newest=False, pages=1)
        fresh_easy = whole_list("a number of seconds not asked for before", term, city, new, easy=True, newest=False, pages=1)
        hour_again = whole_list("the hourly report's own question again", term, city, 3600, newest=False, pages=1)
        hour_third = whole_list("... and once more", term, city, 3600, newest=False, pages=1)
        against("the hourly question", hour, "the new number", fresh)
        against("the hourly question, Easy Apply", hour_easy, "the new number, Easy Apply", fresh_easy)
        against("the hourly question again", hour_again, "the new number", fresh)
        against("the hourly question a third time", hour_third, "the new number", fresh)
    print(f"Requests made: {made}. Refusals: {refusals}. Seconds: {time.monotonic() - began:.0f}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
