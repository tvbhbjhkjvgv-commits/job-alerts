#!/usr/bin/env python3
"""Measure what LinkedIn's result lists look like to the fast alert: a few dozen requests, no more.

The fast alert asks each search for the postings of the last half hour and reads that short list
in full. That only works when the short list is what the script takes it for, so this reads, for
two searches, the list of the last hour, of the last half hour and of the last quarter of an hour,
and prints:

  1. how many cards a page holds, and how a list ends (is a page with fewer than ten cards the
     last one?);
  2. the age of every card, in the order LinkedIn gives them;
  3. whether the young postings of the long list are all in the short one, and how old the oldest
     card of the short list is;
  4. whether the same list, asked for again a little later, holds the same cards;
  5. whether asking for the newest first (sortBy=DD) changes which cards are returned;
  6. what the Easy Apply query returns.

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

FIRST = ("Python Developer", "Hyderabad")
SECOND = ("Software Engineer", "Bengaluru")
MAX_REQUESTS = 44
MAX_REFUSALS = 8
PAUSE = 20.0
WAIT_AFTER_REFUSAL = 45.0
MAX_PAGES = 6
PAGE_SIZE = 10

made = 0
refusals = 0
began = time.monotonic()


def page(term: str, city: str, window: str, start: int, easy: bool = False, newest: bool = True):
    """One result page: (status, [(job id, age in hours or None, label)])."""
    global made, refusals
    url = core._search_url(term, city, window, easy, start)
    if newest:
        url = url.replace("&start=", "&sortBy=DD&start=")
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
    cards = []
    items = core.BeautifulSoup(response.text, "html.parser").find_all("li") if response.text.strip() else []
    for item in items:
        parsed = core._card_record(item, 1.0, city, False, easy)
        if parsed is None:
            cards.append(("", None, "unread"))
            continue
        job_id, age, _ = parsed
        label = item.find("time")
        cards.append((job_id, age, " ".join(label.get_text().split()) if label else "no time"))
    return 200, cards


def minutes(age) -> str:
    return "?" if age is None else str(round(age * 60))


def whole_list(name: str, term: str, city: str, window: str, easy: bool = False, newest: bool = True,
               pages: int = MAX_PAGES):
    """Every page of one list. Returns {job id: age in hours}, or None when it could not be read to its end."""
    print(f"-- {name}: f_TPR={window}{', Easy Apply only' if easy else ''}{'' if newest else ', without sortBy=DD'}")
    found = {}
    start = 0
    short_page_seen = False
    complete = False
    for _ in range(pages):
        status, cards = page(term, city, window, start, easy, newest)
        ages = [age for _, age, _ in cards]
        again = sum(1 for job_id, _, _ in cards if job_id in found)
        print(f"   start={start}: HTTP {status}, {len(cards)} card(s); minutes old, in LinkedIn's order: [{' '.join(minutes(a) for a in ages)}]")
        if cards:
            print(f"      numbers end in: {' '.join(job_id[-5:] for job_id, _, _ in cards)}"
                  + (f"; {again} of them were on an earlier page" if again else ""))
            odd = sorted({label for _, age, label in cards if age is None})
            if odd:
                print(f"      labels the script could not read: {odd[:4]}")
        if status != 200:
            break
        if short_page_seen:
            print(f"      the page before held fewer than {PAGE_SIZE} cards; this one holds {len(cards)}: "
                  f"{'a short page was the last one' if not cards else 'A SHORT PAGE WAS NOT THE LAST ONE'}")
        for job_id, age, _ in cards:
            if job_id:
                found.setdefault(job_id, age)
        if not cards:
            complete = True
            break
        short_page_seen = len(cards) < PAGE_SIZE
        start += max(len(cards), PAGE_SIZE)
    known = [age for age in found.values() if age is not None]
    span = f"youngest {minutes(min(known))} min, oldest {minutes(max(known))} min" if known else "no ages"
    print(f"   => {len(found)} posting(s), {span}; read to its end: {'yes' if complete else 'NO'}")
    return found if complete else None


def compare(long_name: str, long_list, short_name: str, short_list, young_minutes: float) -> None:
    """Are the young postings of the long list all in the short one?"""
    if long_list is None or short_list is None:
        print(f"   {short_name} against {long_name}: not compared, one of them was not read to its end")
        return
    young = {job_id for job_id, age in long_list.items() if age is not None and age * 60 < young_minutes}
    missing = young - set(short_list)
    extra = set(short_list) - set(long_list)
    print(f"   {short_name} against {long_name}: of {len(young)} posting(s) under {young_minutes:g} min old in {long_name}, "
          f"{len(young) - len(missing)} are in {short_name}, {len(missing)} are MISSING"
          + (f" (minutes old: {' '.join(minutes(long_list[j]) for j in sorted(missing, key=lambda j: long_list[j]))})" if missing else ""))
    print(f"      in {short_name} but not in {long_name}: {len(extra)}"
          + (f" (minutes old: {' '.join(minutes(short_list[j]) for j in extra)})" if extra else ""))


def same(first_name: str, first, second_name: str, second) -> None:
    if first is None or second is None:
        print(f"   {first_name} against {second_name}: not compared, one of them was not read to its end")
        return
    print(f"   {first_name} against {second_name}: {len(set(first) & set(second))} posting(s) in both, "
          f"{len(set(first) - set(second))} only in {first_name}, {len(set(second) - set(first))} only in {second_name}")


def main() -> int:
    print(f"LinkedIn lists: at most {MAX_REQUESTS} requests, {PAUSE:g}s apart.")
    term, city = FIRST
    print(f"== {term} / {city}")
    hour = whole_list("the hour", term, city, "r3600")
    half = whole_list("the half hour", term, city, "r1800")
    quarter = whole_list("the quarter", term, city, "r900")
    half_again = whole_list("the half hour again", term, city, "r1800")
    half_plain = whole_list("the half hour, LinkedIn's own order", term, city, "r1800", newest=False)
    whole_list("the half hour, Easy Apply", term, city, "r1800", easy=True, pages=2)
    compare("the hour", hour, "the half hour", half, 20)
    compare("the hour", hour, "the half hour", half, 28)
    compare("the half hour", half, "the quarter", quarter, 10)
    same("the half hour", half, "the half hour again", half_again)
    same("the half hour", half, "LinkedIn's own order", half_plain)

    term, city = SECOND
    print(f"== {term} / {city}")
    hour = whole_list("the hour", term, city, "r3600")
    half = whole_list("the half hour", term, city, "r1800")
    quarter = whole_list("the quarter", term, city, "r900")
    compare("the hour", hour, "the half hour", half, 20)
    compare("the hour", hour, "the half hour", half, 28)
    compare("the half hour", half, "the quarter", quarter, 10)
    print(f"Requests made: {made}. Refusals: {refusals}. Seconds: {time.monotonic() - began:.0f}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
