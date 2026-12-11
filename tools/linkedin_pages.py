#!/usr/bin/env python3
"""Measure what LinkedIn's result pages look like to the fast alert: a dozen requests, no more.

The fast alert reads the newest page of a search and stops there when nothing on it is new. That
only works when the pages are what the script takes them for, so this prints, for two searches:

  1. how many cards a page holds, and how the list ends (a short page? an empty one?);
  2. the age of every card in the order LinkedIn gives them - is "newest first" really kept?
  3. whether the same page, asked for again a little later, shows the same cards;
  4. what the Easy Apply query returns.

It reads no candidate, sends nothing, and prints no title or company: only counts, ages in minutes
and the last four digits of posting numbers. It stops at the second refusal.

    python tools/linkedin_pages.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import job_match_runner as core  # noqa: E402

SEARCHES = [("Python Developer", "Hyderabad"), ("Software Engineer", "Bengaluru")]
MAX_REQUESTS = 14
PAUSE = 7.0
WAIT_AFTER_REFUSAL = 50.0

made = 0
refusals = 0


def page(term: str, city: str, start: int, easy: bool = False):
    """One result page as the fast alert asks for it: (status, [(job id, age in hours or None, label)])."""
    global made, refusals
    if made >= MAX_REQUESTS or refusals > 1:
        return 0, []
    url = core._search_url(term, city, "r3600", easy, start, True)
    for _ in range(2):
        made += 1
        try:
            response = core.requests.get(url, headers=core._get_browser_headers(), timeout=25)
        except core.requests.RequestException as exc:
            print(f"      request failed: {type(exc).__name__}")
            return -1, []
        time.sleep(PAUSE)
        if response.status_code not in (429, 999, 403):
            break
        refusals += 1
        print(f"      refused (HTTP {response.status_code}) at request {made}; Retry-After: {response.headers.get('Retry-After', 'not given')}")
        if refusals > 1 or made >= MAX_REQUESTS:
            return response.status_code, []
        time.sleep(WAIT_AFTER_REFUSAL)
    if response.status_code != 200:
        return response.status_code, []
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


def show(name: str, status: int, cards, before=None) -> None:
    ages = [age for _, age, _ in cards]
    known = [age for age in ages if age is not None]
    steps_back = [round((earlier - later) * 60) for earlier, later in zip(known, known[1:]) if later < earlier]
    print(f"   {name}: HTTP {status}, {len(cards)} card(s); ages in minutes, in LinkedIn's order: [{' '.join(minutes(a) for a in ages)}]")
    if cards:
        print(f"      taken as newest-first by the script: {'yes' if core._newest_first(ages) else 'NO'}; "
              f"cards standing above an older one by more than a minute: {sum(1 for s in steps_back if s > 1)} "
              f"(largest step back: {max(steps_back, default=0)} min); age not read: {len(ages) - len(known)}")
        odd = sorted({label for _, age, label in cards if age is None})
        if odd:
            print(f"      labels the script could not read: {odd[:4]}")
        print(f"      numbers end in: {' '.join(job_id[-4:] for job_id, _, _ in cards)}")
    if before is not None:
        now_ids, then_ids = [c[0] for c in cards], [c[0] for c in before]
        print(f"      against the same page asked earlier: {len(set(now_ids) & set(then_ids))} of {len(then_ids)} cards are there again, "
              f"{len(set(now_ids) - set(then_ids))} new, same order of the shared ones: "
              f"{'yes' if [i for i in now_ids if i in then_ids] == [i for i in then_ids if i in now_ids] else 'NO'}")


def main() -> int:
    print(f"LinkedIn pages: at most {MAX_REQUESTS} requests, {PAUSE:g}s apart, last hour, newest first (sortBy=DD).")
    first_pages = {}
    for term, city in SEARCHES:
        print(f"== {term} / {city}")
        seen = set()
        start = 0
        for number in range(4):
            status, cards = page(term, city, start)
            if number == 0:
                first_pages[(term, city)] = cards
            repeats = sum(1 for job_id, _, _ in cards if job_id in seen)
            show(f"page at start={start}", status, cards)
            if repeats:
                print(f"      {repeats} of these cards were on an earlier page")
            seen.update(job_id for job_id, _, _ in cards)
            if status != 200 or not cards:
                break
            start += max(len(cards), 10)
    for term, city in SEARCHES:
        print(f"== again, a little later: {term} / {city}")
        status, cards = page(term, city, 0)
        show("page at start=0", status, cards, first_pages.get((term, city)))
    term, city = SEARCHES[0]
    print(f"== Easy Apply only: {term} / {city}")
    status, cards = page(term, city, 0, easy=True)
    show("page at start=0", status, cards)
    print(f"Requests made: {made}. Refusals: {refusals}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
