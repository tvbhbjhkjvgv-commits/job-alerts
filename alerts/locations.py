"""Location matching and authenticated, server-side suggestion requests."""

import re
import unicodedata
from pathlib import Path
from collections import defaultdict
from geonamescache import GeonamesCache
from functools import lru_cache
from hashlib import sha256
import requests
from django.core.cache import cache
from rest_framework.decorators import api_view
from rest_framework.response import Response
from job_match_runner import city_names, canonical_city

COUNTRIES = dict(
    line.split("\t")
    for line in Path(__file__)
    .with_name("countries.tab")
    .read_text(encoding="utf-8")
    .splitlines()
    if line and not line.startswith("#")
)
COUNTRIES.update(GB="United Kingdom", KR="South Korea", KP="North Korea")
ALIASES = {
    "US": ["USA", "U.S.", "United States of America"],
    "GB": [
        "UK",
        "Great Britain",
        "Britain",
        "England",
        "Scotland",
        "Wales",
        "Northern Ireland",
    ],
    "AE": ["UAE"],
    "CZ": ["Czechia"],
    "TR": ["Türkiye"],
    "NL": ["The Netherlands"],
    "VN": ["Vietnam"],
    "RU": ["Russia"],
    "TW": ["Taiwan"],
}
GLOBAL = re.compile(
    r"\b(worldwide|global(?:ly)?|anywhere in the world|work from anywhere)\b", re.I
)


def fold(text):
    return " ".join(
        "".join(
            ch
            for ch in unicodedata.normalize("NFKD", str(text).casefold())
            if not unicodedata.combining(ch)
        ).split()
    )


def mentions(text, token):
    return bool(
        token and re.search(r"(?<!\w)" + re.escape(fold(token)) + r"(?!\w)", text)
    )


_names = {
    fold(n): code
    for code, name in COUNTRIES.items()
    for n in [name, *ALIASES.get(code, [])]
}
_country_re = re.compile(
    r"(?<!\w)(?:"
    + "|".join(map(re.escape, sorted(_names, key=len, reverse=True)))
    + r")(?!\w)"
)


@lru_cache(maxsize=1)
def city_index():
    """Keep compact local names for unavailable APIs and unambiguous locations."""
    geo = GeonamesCache()
    by_name = defaultdict(set)
    by_country = defaultdict(list)
    for row in sorted(geo.get_cities().values(), key=lambda r: -r["population"]):
        name = row["name"]
        cc = row["countrycode"]
        by_name[fold(name)].add(cc)
        by_country[cc].append((fold(name), name))
    return by_name, by_country


def local_cities(q, cc):
    prefix = fold(q)
    return list(
        dict.fromkeys(
            name for key, name in city_index()[1][cc] if key.startswith(prefix)
        )
    )[:12]


@lru_cache(maxsize=8192)
def country_codes(place):
    text = fold(place)
    codes = {_names[m.group()] for m in _country_re.finditer(text)}
    # Interpret ISO codes only in an explicit country position, not in ordinary words.
    if not codes:
        m = re.search(r"(?:^|,\s*|(?i:remote)\s*[-:]\s*)([A-Z]{2})$", place.strip())
        if m and m[1] in COUNTRIES:
            city = fold(place.split(",")[0])
            locations = city_index()[0].get(city, set()) if "," in place else set()
            if "US" in locations and m[1] in GeonamesCache().get_us_states():
                codes.add("US")
            else:
                codes.add(m[1])
        if not codes:
            city = (
                re.sub(r"^(?:remote|hybrid|on-site)\s*[-:()]?\s*", "", text)
                .split(",")[0]
                .strip(" ()")
            )
            inferred = city_index()[0].get(city, set())
            if len(inferred) == 1:
                codes.update(inferred)
    return frozenset(codes)


def accepts(record, rules, mode):
    regions = rules["regions"]
    remote = mode == "Remote"
    scope = rules.get("remote_scope", "same")
    if remote and scope == "off":
        return False
    for raw in re.split(r"\s+/\s+|[;|]", record["location"]):
        codes = country_codes(raw)
        place = fold(raw)
        worldwide = bool(GLOBAL.search(raw)) and not codes
        if remote and worldwide and scope in ("worldwide", "only_global"):
            return True
        if remote and scope == "only_global":
            continue
        for region in regions:
            cc = region["country"]
            if cc == "*":
                return True
            if codes and cc not in codes:
                continue
            cities = region.get("cities", [])
            areas = region.get("areas", [])
            if remote and scope in ("country", "worldwide") and cc in codes:
                return True
            if any(mentions(place, name) for name in areas):
                return True
            if cities:
                if any(
                    mentions(place, n)
                    for city in cities
                    for n in (
                        [city, *city_names(canonical_city(city))]
                        if cc == "IN"
                        else [city]
                    )
                ):
                    return True
            elif not areas and cc in codes:
                return True
    return False


def lookup(kind, q, cc):
    if kind == "countries":
        url = "https://api.first.org/data/v1/countries"
        params = {"limit": 300}
    elif kind in ("cities", "areas"):
        url = "https://geocoding-api.open-meteo.com/v1/search"
        params = {"name": q, "countryCode": cc, "count": 15, "language": "en"}
    else:
        url = "https://ec.europa.eu/esco/api/search"
        params = {
            "text": q,
            "type": "skill" if kind == "skills" else "occupation",
            "language": "en",
            "limit": 12,
        }
    response = requests.get(url, params=params, timeout=(4, 5), allow_redirects=False)
    response.raise_for_status()
    data = response.json()
    if kind == "countries":
        if not data.get("data"):
            raise ValueError
        online = {
            code: item["country"]
            for code, item in data["data"].items()
            if code in COUNTRIES and isinstance(item.get("country"), str)
        }
        return {**COUNTRIES, **online}
    if kind == "areas":
        items = []
        for row in data.get("results", []):
            if row.get("country_code") != cc:
                continue
            if str(row.get("feature_code", "")).startswith("ADM"):
                items.append(row.get("name"))
            for key in ("admin1", "admin2", "admin3"):
                area = row.get(key)
                if area and fold(q) in fold(area):
                    items.append(area)
    elif kind == "cities":
        items = [
            v.get("name")
            for v in data.get("results", [])
            if v.get("country_code") == cc
            and str(v.get("feature_code", "")).startswith("PPL")
        ]
    else:
        items = [v.get("title") for v in data["_embedded"]["results"]]
    return list(
        dict.fromkeys(
            x.strip() for x in items if isinstance(x, str) and 0 < len(x.strip()) <= 80
        )
    )


@api_view(["GET"])
def suggestions(request, kind):
    q = request.GET.get("q", "").strip()
    cc = request.GET.get("country", "").upper()
    if kind not in ("countries", "cities", "areas", "skills", "titles") or (
        kind in ("cities", "areas") and cc not in COUNTRIES
    ):
        return Response(
            {"detail": "Choose a supported lookup and country."}, status=400
        )
    if kind != "countries" and not 2 <= len(q) <= 65:
        return Response({"items": [], "offline": False})
    if kind == "countries":
        q = cc = ""
    elif kind not in ("cities", "areas"):
        cc = ""
    key = "suggest:" + sha256(repr((kind, fold(q), cc)).encode()).hexdigest()
    saved = cache.get(key)
    if saved is not None:
        return Response(saved)
    try:
        result = {"items": lookup(kind, q, cc), "offline": False}
    except (requests.RequestException, ValueError, TypeError, AttributeError, KeyError):
        result = {"items": COUNTRIES if kind == "countries" else [], "offline": True}
    if kind == "cities":
        result["items"] = list(dict.fromkeys([*result["items"], *local_cities(q, cc)]))[
            :20
        ]
    if kind == "areas" and cc == "US":
        names = [
            row["name"]
            for row in GeonamesCache().get_us_counties()
            if fold(row["name"]).startswith(fold(q))
        ]
        result["items"] = list(dict.fromkeys(result["items"] + names))[:20]
    cache.set(key, result, 60 if result["offline"] else 86400)
    return Response(result)
