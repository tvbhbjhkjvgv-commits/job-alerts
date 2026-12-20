"""Reproducible synthetic load against an EMPTY disposable loopback PostgreSQL DB.
Run python -m tools.load_platform from the repo root. No external feeds or mail.
"""

import argparse
import json
import math
import os
import secrets
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import patch

import requests


def report(**data):
    print(json.dumps(data), flush=True)


def local_settings():
    if os.getenv("PGHOST") != "127.0.0.1" or os.getenv("PGDATABASE") != "alerts_bench":
        raise SystemExit("Requires an empty local alerts_bench DB at 127.0.0.1.")
    os.environ.update(
        ALERTS_DEV="1",
        DJANGO_SETTINGS_MODULE="alerts.settings",
        REDIS_URL="",
        SEND_ENABLED="0",
        TRUST_PROXY="0",
        BASE_URL="http://127.0.0.1",
    )
    from django.conf import settings

    # Isolated loopback benchmark only. All clients share a single IP.
    settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"].update(
        anon="100000/min", user="100000/min"
    )
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"


if __name__ == "tools.load_platform" and os.getenv("ALERTS_BENCH_CHILD") == "yes":
    local_settings()
    from alerts.wsgi import application  # noqa: F401


@contextmanager
def server():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        addr = "127.0.0.1:%s" % s.getsockname()[1]
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "gunicorn",
            "--no-control-socket",
            "tools.load_platform:application",
            "-b",
            addr,
            "-w",
            "2",
            "--threads",
            "4",
            "--timeout",
            "90",
        ],
        env={**os.environ, "ALERTS_BENCH_CHILD": "yes"},
    )
    url = "http://" + addr
    try:
        for _ in range(100):
            try:
                if client().get(url + "/health/", timeout=2).ok:
                    break
            except requests.RequestException:
                pass
            if proc.poll() is not None:
                raise RuntimeError("Local web process stopped")
            time.sleep(0.1)
        else:
            raise RuntimeError("Server did not start")
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=30)


def client():
    session = requests.Session()
    session.trust_env = False
    session.headers["Connection"] = "close"
    return session


def measure(label, count, concurrency, fn):
    def sample(i):
        start = time.perf_counter()
        try:
            fn(i)
        except Exception as exc:
            return type(exc).__name__
        return (time.perf_counter() - start) * 1000

    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        data = list(pool.map(sample, range(count)))
    elapsed = time.perf_counter() - start
    times = sorted(x for x in data if isinstance(x, float))
    errors = [x for x in data if isinstance(x, str)]

    def pct(p):
        return round(times[math.ceil(p * len(times)) - 1], 1) if times else None

    report(
        stage=label,
        requests=count,
        concurrency=concurrency,
        errors=len(errors),
        rps=round(len(times) / elapsed, 1),
        p50_ms=pct(0.5),
        p95_ms=pct(0.95),
        seconds=round(elapsed, 3),
    )
    if errors:
        raise RuntimeError("Failed load samples: " + str(errors[:5]))


def registration(url, n):
    from django.contrib.auth.models import User
    from django.contrib.auth.tokens import default_token_generator
    from alerts.models import Profile

    sessions = [client() for _ in range(n)]

    def signup(i):
        s = sessions[i]
        s.get(url + "/", timeout=30).raise_for_status()
        s.headers.update({"X-CSRFToken": s.cookies["csrftoken"]})
        s.post(
            url + "/api/auth/register/",
            json={"email": f"u{i}@example.invalid"},
            timeout=45,
        ).raise_for_status()

    measure("signup_with_csrf", n, 10, signup)
    users = list(User.objects.all())
    assert len(users) == n and not any(u.is_active for u in users)
    tokens = {u.email: f"{u.pk}.{default_token_generator.make_token(u)}" for u in users}

    def confirm(i):
        s = sessions[i]
        s.post(
            url + "/api/auth/confirm/",
            json={
                "code": tokens[f"u{i}@example.invalid"],
                "password": secrets.token_urlsafe(22),
            },
            timeout=75,
        ).raise_for_status()
        assert s.cookies.get("sessionid")

    measure("confirm", n, 10, confirm)
    assert Profile.objects.filter(verified=True).count() == n
    for s in sessions:
        s.close()


def seed(n, distinct, international):
    from django.contrib.auth.models import User
    from alerts.models import Profile, Search, Feed
    from company_portals import _record
    from alerts.collection import synchronize
    from django.contrib.sessions.backends.db import SessionStore
    from django.contrib.sessions.models import Session
    from django.utils import timezone
    from datetime import timedelta

    existing = User.objects.count()
    User.objects.bulk_create(
        [
            User(
                username=f"u{i}@example.invalid",
                email=f"u{i}@example.invalid",
                is_active=True,
                password="!",
            )
            for i in range(existing, n)
        ],
        batch_size=500,
    )
    users = list(User.objects.order_by("pk"))
    Profile.objects.bulk_create(
        [Profile(user=u, verified=True) for u in users[existing:]], batch_size=500
    )
    profiles = list(Profile.objects.select_related("user").order_by("pk"))
    titles = ["Python Developer", "Backend Engineer", "Software Engineer"]
    places = ["Hyderabad", "Chennai", "Pune", "Mumbai"]
    if international:
        places = ["Hyderabad", "London", "Toronto", "Seattle"]
    codes = ["IN", "GB", "CA", "US"]
    countries = ["India", "United Kingdom", "Canada", "United States"]
    searches = []
    sessions = []
    store = SessionStore()
    for i, p in enumerate(profiles):
        p.experience_years = (2.0, 2.5)[(i // 12) % 2]
        p.skills = ["python", "fastapi", "rest api"] + (
            [f"custom{i}"] if distinct else []
        )
        searches.append(
            Search(
                user=p.user,
                name=f"search-{i}",
                frequency="instant",
                rules={
                    "roles": [titles[i % 3]],
                    "cities": [places[(i // 3) % 4]],
                    **(
                        {
                            "regions": [
                                {
                                    "country": codes[(i // 3) % 4],
                                    "cities": [places[(i // 3) % 4]],
                                }
                            ],
                            "remote_scope": "country",
                        }
                        if international
                        else {}
                    ),
                    "min_match": 75,
                },
            )
        )
        data = {
            "_auth_user_id": str(p.user_id),
            "_auth_user_backend": "django.contrib.auth.backends.ModelBackend",
            "_auth_user_hash": p.user.get_session_auth_hash(),
        }
        sessions.append(
            Session(
                session_key=secrets.token_hex(16),
                session_data=store.encode(data),
                expire_date=timezone.now() + timedelta(hours=3),
            )
        )
    Profile.objects.bulk_update(
        profiles, ["experience_years", "skills"], batch_size=300
    )
    Search.objects.bulk_create(searches, batch_size=500)
    Session.objects.bulk_create(sessions, batch_size=500)
    Feed.objects.create(key="okta", name="Synthetic", enabled=True)
    fixtures = [
        _record(
            "okta",
            "Fixture",
            i,
            titles[i % 3],
            places[(i // 3) % 4]
            + ", "
            + (countries[(i // 3) % 4] if international else "India"),
            f"https://example.invalid/jobs/{i}",
            description="2+ years of experience. Required skills: Python and FastAPI. Build REST APIs and test services.",
            employment="Full-time",
        )
        for i in range(60)
    ]
    with patch("company_portals.core.brain.available", return_value=False):
        assert synchronize("okta", lambda key: (fixtures, False)) == "OK"
    return searches, sessions


def bench(args):
    import django

    local_settings()
    django.setup()
    from django.core.management import call_command
    from django.db import connection
    from django.conf import settings
    from alerts.models import Match, Alert, Message, Job, Attempt
    from alerts import matching, delivery

    if connection.introspection.table_names():
        raise SystemExit("Use a fresh empty alerts_bench database.")
    call_command("migrate", interactive=False, verbosity=0)
    assert settings.DEBUG
    with server() as url:
        if args.signup:
            registration(url, args.signup)
        report(
            stage="database",
            version=connection.pg_version,
            distinct=args.distinct,
            international=args.international,
            candidates=args.candidates,
            jobs=60,
        )
        searches, sessions = seed(args.candidates, args.distinct, args.international)
        started = time.perf_counter()
        ids = [s.pk for s in searches]
        for i in range(0, len(ids), 100):
            batch = ids[i : i + 100]
            if hasattr(matching, "refresh_many"):
                matching.refresh_many(batch)
            else:
                for ident in batch:
                    matching.refresh_search(ident)
        elapsed = time.perf_counter() - started
        count = Match.objects.count()
        report(
            stage="match",
            seconds=round(elapsed, 3),
            matches=count,
            alerts=Alert.objects.count(),
            candidates_per_s=round(len(ids) / elapsed, 1),
        )
        assert count == 5 * len(ids) == Alert.objects.count()

        def read(i):
            idx = (i * 7919) % len(sessions)
            with client() as s:
                s.cookies.set("sessionid", sessions[idx].session_key)
                r = s.get(url + "/api/matches/?state=latest&limit=25", timeout=30)
                r.raise_for_status()
                rows = r.json()["results"]
                assert len(rows) == 5 and all(
                    j["search"] == f"search-{idx}" and j["score"] == 100 for j in rows
                )

        for concurrency in args.concurrency:
            measure("dashboard", args.reads, concurrency, read)
        if args.outbox:
            size = min(args.outbox, len(ids))
            start = time.perf_counter()
            with (
                patch.object(settings, "SEND_ENABLED", True),
                patch.object(delivery, "transport", return_value=None) as relay,
            ):
                relay.side_effect = lambda dest, sub, body, key: ("accepted", str(key))
                for s in searches[:size]:
                    pk = delivery.bundle(s.user_id)
                    assert pk and delivery.deliver(pk) == "accepted"
                    assert not delivery.deliver(pk)
                assert relay.call_count == size
            assert (
                Attempt.objects.count() == size
                and Message.objects.filter(state="accepted").count() == size
            )
            report(
                stage="simulated_delivery",
                messages=size,
                seconds=round(time.perf_counter() - start, 3),
                duplicate_attempts=0,
            )
        assert Job.objects.count() == 60


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidates", type=int, default=100)
    parser.add_argument("--signup", type=int, default=0)
    parser.add_argument("--outbox", type=int, default=100)
    parser.add_argument("--reads", type=int, default=200)
    parser.add_argument("--concurrency", type=int, nargs="+", default=[10, 50])
    parser.add_argument("--international", action="store_true")
    parser.add_argument("--distinct", action="store_true")
    options = parser.parse_args()
    if (
        not 0 <= options.signup <= options.candidates
        or not 1 <= options.candidates <= 50000
        or not __debug__
    ):
        parser.error(
            "Use Python without -O and 1 to 50000 candidates, signup <= candidates."
        )
    bench(options)
