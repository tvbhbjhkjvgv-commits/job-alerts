import json
import re
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, Client, override_settings
from django.utils import timezone
import job_match_runner as original
from company_portals import _record
from .models import Profile, Search, Feed, Alert, Job, Match, Message
from .collection import synchronize
from .matching import refresh_search, context
from .delivery import bundle, deliver


def post(
    title="Python Developer",
    body="2+ years of experience. Required skills: Python and FastAPI.",
    location="Hyderabad, India",
    num=1,
):
    return _record(
        "okta",
        "Example",
        num,
        title,
        location,
        f"https://example.org/jobs/{num}",
        description=body,
        employment="Full-time",
    )


@override_settings(DEBUG=True, SEND_ENABLED=True)
class PlatformTests(TestCase):
    def setUp(self):
        cache.clear()
        self.f = Feed.objects.create(key="okta", name="Example", enabled=True)
        self.a = User.objects.create_user("a@example.org", email="a@example.org")
        self.b = User.objects.create_user("b@example.org", email="b@example.org")
        for user in [self.a, self.b]:
            Profile.objects.create(
                user=user,
                verified=True,
                experience_years=2.5,
                skills=["python", "fastapi"],
            )
        self.rules = {
            "roles": ["Python Developer"],
            "cities": ["Hyderabad"],
            "min_match": 70,
            "python_rules": True,
        }
        self.s = Search.objects.create(
            user=self.a, name="First", frequency="instant", rules=self.rules
        )
        self.client.force_login(self.a)

    def run_feed(self, *items):
        return synchronize(self.f.pk, lambda key: (items, False))

    def match(self):
        self.run_feed(post())
        return refresh_search(self.s.pk)

    def test_legacy_boundaries(self):
        for years in (0, 1.5, 2, 2.5, 3, 4, 5, 8):
            self.a.profile.experience_years = years
            engine = context(self.a.profile, self.rules)
            for requirement in ("0-2", "1-4", "2+", "2–5", "3+", "4-6", "up to 2"):
                text = f"{requirement} years of experience in Python"
                self.assertEqual(
                    original.experience_is_eligible(post(body=text), years),
                    engine.experience_is_eligible(post(body=text), years),
                )
            self.assertEqual(
                engine.experience_is_eligible(
                    post(body="0-2 years of experience in Python"), years
                ),
                years <= 2,
            )

    def test_isolated_vocabulary_and_environment(self):
        import os

        before = os.getenv("JOB_ALERT_TO")
        e1 = context(self.a.profile, self.rules)
        self.b.profile.skills = ["python", "temporal"]
        e2 = context(self.b.profile, self.rules)
        self.assertNotIn("temporal", e1.SKILL_PATTERNS)
        self.assertIn("temporal", e2.SKILL_PATTERNS)
        self.assertEqual(before, os.getenv("JOB_ALERT_TO"))

    def test_coverage_and_mandatory(self):
        self.assertEqual(self.match(), 1)
        self.assertEqual(Match.objects.get().score, 100)
        self.s.rules.update(must_have=["langgraph"])
        self.s.revision += 1
        self.s.save()
        self.assertEqual(refresh_search(self.s.pk), 0)
        self.assertFalse(bundle(self.a.pk))

    def test_partial_does_not_close(self):
        self.match()
        self.assertIn("Error", self.run_feed())
        self.assertTrue(Job.objects.get().active)
        self.assertEqual(self.run_feed(post(num=2), post(num=1)), "OK")
        self.assertEqual(Job.objects.count(), 2)

    def test_identity_enforcement(self):
        self.match()
        pk = Job.objects.get().pk
        self.client.force_login(self.b)
        self.assertEqual(self.client.get("/api/matches/").json(), [])
        self.assertEqual(
            self.client.put(
                f"/api/jobs/{pk}/", {"state": "saved"}, content_type="application/json"
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete(f"/api/searches/{self.s.pk}/").status_code, 404
        )
        self.assertTrue(Search.objects.filter(pk=self.s.pk).exists())
        self.assertNotContains(self.client.get("/api/me/export/"), self.a.email)

    def test_update_city(self):
        self.run_feed(post(location="Chennai, India"))
        self.assertEqual(refresh_search(self.s.pk), 0)
        payload = {
            "rules": {**self.rules, "cities": ["Chennai"]},
            "name": "New",
            "frequency": "hourly",
        }
        r = self.client.put(
            f"/api/searches/{self.s.pk}/", payload, content_type="application/json"
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(refresh_search(self.s.pk), 1)

    def test_duplicate_query_and_retry(self):
        self.match()
        s2 = Search.objects.create(user=self.a, name="Other", rules=self.rules)
        refresh_search(s2.pk)
        self.assertEqual(Alert.objects.count(), 1)
        pk = bundle(self.a.pk)
        self.assertIsNotNone(pk)
        with patch(
            "alerts.delivery.transport",
            side_effect=[("retry", None), ("accepted", "id")],
        ) as t:
            self.assertEqual(deliver(pk), "retry")
            self.assertIsNone(deliver(pk))
            Message.objects.filter(pk=pk).update(
                retry_at=timezone.now() - timedelta(seconds=1)
            )
            self.assertEqual(deliver(pk), "accepted")
            self.assertIsNone(deliver(pk))
            self.assertEqual(t.call_count, 2)
            self.assertEqual(t.call_args_list[0].args, t.call_args_list[1].args)
        self.assertIsNone(bundle(self.a.pk))

    def test_pause_before_send(self):
        self.match()
        pk = bundle(self.a.pk)
        Profile.objects.filter(user=self.a).update(enabled=False)
        with patch("alerts.delivery.transport") as t:
            deliver(pk)
            t.assert_not_called()

    def test_csrf_and_verification(self):
        client = Client(enforce_csrf_checks=True)
        client.get("/")
        path = "/api/auth/register/"
        data = {"email": "new@example.org"}
        self.assertEqual(
            client.post(path, data, content_type="application/json").status_code, 403
        )
        headers = {
            "content_type": "application/json",
            "HTTP_X_CSRFTOKEN": client.cookies["csrftoken"].value,
        }
        r = client.post(path, data, **headers)
        self.assertEqual(r.status_code, 200, r.content)
        token = re.search("#confirm=([^\\s]+)", mail.outbox[-1].body)[1]
        self.assertFalse(User.objects.get(username=data["email"]).is_active)
        r = client.post(
            "/api/auth/confirm/",
            dict(password="Demo-profile-9081!", code=token),
            **headers,
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(client.get("/api/session/").json()["email"], data["email"])
        self.assertEqual(
            client.post(
                "/api/auth/confirm/",
                dict(password="Demo-profile-9081!", code=token),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value,
            ).status_code,
            400,
        )

    def test_legacy_import(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "example1.json"
            data = json.loads(Path("candidates.example/example1.json").read_text())
            path.write_text(json.dumps(data))
            call_command("import_candidates", directory)
            self.assertEqual(Profile.objects.count(), 2)
            for _ in range(2):
                call_command("import_candidates", directory, "--apply")
            p = Profile.objects.get(legacy_id="example1")
            self.assertFalse(p.verified)
            self.assertEqual(p.experience_years, 2)
            self.assertEqual(p.user.searches.count(), 1)

    def test_webhook_unauthorized(self):
        with self.settings(WEBHOOK_SECRET="whsec_dGVzdA=="):
            self.assertEqual(
                self.client.post(
                    "/api/webhooks/email/", {}, content_type="application/json"
                ).status_code,
                400,
            )

    def test_only_selected_titles_in_python_mode(self):
        self.run_feed(post(title="AI Engineer"))
        self.assertEqual(refresh_search(self.s.pk), 0)

    def test_callbacks_are_signed_and_idempotent(self):
        from standardwebhooks.webhooks import Webhook
        from .models import Event

        self.match()
        pk = bundle(self.a.pk)
        Message.objects.filter(pk=pk).update(
            provider_id="provider-test", state="accepted"
        )
        secret = "whsec_dGVzdA=="
        payload = json.dumps(
            {"type": "email.bounced", "data": {"email_id": "provider-test"}}
        )
        now = timezone.now()
        headers = {
            "HTTP_SVIX_ID": "event1",
            "HTTP_SVIX_TIMESTAMP": str(int(now.timestamp())),
            "HTTP_SVIX_SIGNATURE": Webhook(secret).sign("event1", now, payload),
        }
        with self.settings(WEBHOOK_SECRET=secret):
            for _ in range(2):
                response = self.client.post(
                    "/api/webhooks/email/",
                    payload,
                    content_type="application/json",
                    **headers,
                )
                self.assertEqual(response.status_code, 204)
        self.assertEqual(Event.objects.count(), 1)
        self.assertTrue(Profile.objects.get(user=self.a).suppressed)
        self.assertFalse(Profile.objects.get(user=self.b).suppressed)

    def test_expired_trial_cannot_send(self):
        self.match()
        pk = bundle(self.a.pk)
        Profile.objects.filter(user=self.a).update(
            trial_until=timezone.now() - timedelta(days=1)
        )
        with patch("alerts.delivery.transport") as t:
            deliver(pk)
            t.assert_not_called()

    def test_same_feed_serves_two_accounts(self):
        second = Search.objects.create(
            user=self.b, name="B", rules={**self.rules, "must_have": ["langgraph"]}
        )
        self.match()
        refresh_search(second.pk)
        self.assertEqual(Job.objects.count(), 1)
        self.assertEqual(Match.objects.count(), 1)
        self.assertEqual(Alert.objects.get().user, self.a)

    def test_repeated_processing_and_alternatives(self):
        self.run_feed(
            post(
                body="2+ years of experience. Required skills: Python and FastAPI. Any one of AWS/Azure/GCP."
            )
        )
        self.s.rules["min_match"] = 60
        self.s.save()
        refresh_search(self.s.pk)
        refresh_search(self.s.pk)
        self.assertEqual(Match.objects.get().score, 67)
        self.assertEqual(Alert.objects.count(), 1)

    def test_original_dry_run_never_dispatches(self):
        with (
            patch("sys.argv", ["jobs", "--dry-run"]),
            patch.object(original, "collect_jobs", return_value=[]),
            patch.object(original, "send_gmail") as send,
            patch.object(original, "save_seen_ids") as save,
        ):
            self.assertEqual(original.main(), 0)
            send.assert_not_called()
            save.assert_not_called()

    def test_pagination_and_saved_jobs_are_private_across_searches(self):
        from .models import JobState

        self.run_feed(*(post(num=n) for n in range(1, 5)))
        second = Search.objects.create(user=self.a, name="Second", rules=self.rules)
        refresh_search(self.s.pk)
        refresh_search(second.pk)
        ids = list(Job.objects.order_by("-pk").values_list("pk", flat=True))
        JobState.objects.create(user=self.a, job_id=ids[0], state="hidden")
        JobState.objects.create(user=self.a, job_id=ids[-1], state="saved")
        JobState.objects.create(user=self.b, job_id=ids[1], state="saved")
        url = "/api/matches/"
        first = self.client.get(url, {"limit": 2, "state": "latest"}).json()
        self.assertEqual([j["id"] for j in first["results"]], ids[1:3])
        self.assertEqual(first["results"][0]["state"], "")
        self.assertEqual(first["before"], ids[2])
        last = self.client.get(
            url, {"limit": 2, "state": "latest", "before": first["before"]}
        ).json()
        self.assertEqual([j["id"] for j in last["results"]], ids[3:])
        self.assertIsNone(last["before"])
        saved = self.client.get(url, {"limit": 1, "state": "saved"}).json()
        self.assertEqual([j["id"] for j in saved["results"]], ids[3:])
        self.assertIsNone(saved["before"])
        for query in (
            {"limit": 0},
            {"limit": 201},
            {"before": "-1"},
            {"state": "other"},
        ):
            self.assertEqual(self.client.get(url, query).status_code, 400)

    def test_sensitive_pages_are_uncacheable_and_logout_revokes_session(self):
        for path in ["/", "/api/session/", "/api/me/export/", "/api/matches/"]:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertIn("private", response["Cache-Control"])
        self.client.post("/api/auth/logout/", {}, content_type="application/json")
        self.assertIsNone(self.client.get("/api/session/").json()["email"])
        self.assertEqual(self.client.get("/api/me/export/").status_code, 403)

    def test_reset_link_cannot_reactivate_disabled_verified_account(self):
        from django.contrib.auth.tokens import default_token_generator

        token = default_token_generator.make_token(self.a)
        User.objects.filter(pk=self.a.pk).update(is_active=False)
        response = Client().post(
            "/api/auth/confirm/",
            {"code": f"{self.a.pk}.{token}", "password": "Test-only-Demo-0421!"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.a.refresh_from_db()
        self.assertFalse(self.a.is_active)

    def test_stale_email_rebuilt_when_an_opening_changes(self):
        self.match()
        first = bundle(self.a.pk)
        self.run_feed(post(body="2+ years of experience. Required skills: Python."))
        self.assertEqual(refresh_search(self.s.pk), 1)
        with patch(
            "alerts.delivery.transport", return_value=("accepted", "fresh")
        ) as send:
            deliver(first)
            send.assert_not_called()
            self.assertEqual(Message.objects.get(pk=first).state, "cancelled")
            second = bundle(self.a.pk)
            self.assertIsNotNone(second)
            self.assertEqual(deliver(second), "accepted")
            send.assert_called_once()

    def test_unknown_delivery_does_not_requeue_after_unsubscribe(self):
        self.match()
        pk = bundle(self.a.pk)
        with patch("alerts.delivery.transport", return_value=("unknown", None)) as send:
            self.assertEqual(deliver(pk), "unknown")
            Profile.objects.filter(user=self.a).update(enabled=False)
            Message.objects.filter(pk=pk).update(retry_at=timezone.now())
            deliver(pk)
            self.assertEqual(Message.objects.get(pk=pk).state, "review")
            Profile.objects.filter(user=self.a).update(enabled=True)
            self.assertIsNone(bundle(self.a.pk))
            send.assert_called_once()

    def test_quiet_hours_hold_queued_messages_until_allowed(self):
        self.match()
        pk = bundle(self.a.pk)
        Profile.objects.filter(user=self.a).update(
            zone="UTC", quiet_start=22, quiet_end=7
        )
        midnight = (timezone.now() + timedelta(days=1)).replace(hour=0, minute=0)
        with patch(
            "alerts.delivery.transport", return_value=("accepted", "later")
        ) as send:
            with patch("alerts.delivery.timezone.now", return_value=midnight):
                deliver(pk)
                send.assert_not_called()
            with patch(
                "alerts.delivery.timezone.now",
                return_value=midnight + timedelta(hours=7),
            ):
                self.assertEqual(deliver(pk), "accepted")
                send.assert_called_once()

    def test_international_country_city_and_modes(self):
        from .matching import refresh_many

        self.s.rules.update(
            regions=[
                {"country": "GB", "cities": ["London"]},
                {"country": "CA", "cities": []},
            ],
            remote_scope="country",
        )
        self.s.save()
        self.run_feed(
            *(
                post(location=place, num=n)
                for n, place in enumerate(
                    [
                        "London, United Kingdom",
                        "Manchester, United Kingdom",
                        "Remote, United Kingdom",
                        "Remote, United States",
                        "Remote worldwide",
                        "Toronto, Canada",
                        "Sydney, Australia",
                        "London, Ontario, Canada",
                    ]
                )
            )
        )
        self.assertEqual(refresh_many([self.s.pk]), 4)
        self.assertEqual(
            set(Match.objects.values_list("job__native_id", flat=True)),
            {"okta:0", "okta:2", "okta:5", "okta:7"},
        )
        self.s.rules.update(
            regions=[{"country": "GB", "cities": ["London"]}],
            remote_scope="same",
            mode="remote",
        )
        self.s.revision += 1
        self.s.checked = None
        self.s.save()
        self.assertEqual(refresh_search(self.s.pk), 0)
        self.s.rules["remote_scope"] = "only_global"
        self.s.revision += 1
        self.s.checked = None
        self.s.save()
        self.assertEqual(refresh_search(self.s.pk), 1)
        self.assertEqual(Match.objects.get().job.native_id, "okta:4")

    def test_register_worldwide_search_without_city(self):
        payload = {
            "name": "Global",
            "rules": {"roles": ["Python Developer"], "regions": [{"country": "*"}]},
        }
        r = self.client.post("/api/searches/", payload, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.run_feed(post(location="Tokyo, Japan"))
        self.assertEqual(refresh_search(r.json()["id"]), 1)
        payload["rules"]["regions"] = [{"country": "ZZ"}]
        self.assertEqual(
            self.client.post(
                "/api/searches/", payload, content_type="application/json"
            ).status_code,
            400,
        )

    def test_naukri_private_data_and_owner_deletion(self):
        from .matching import refresh_many

        other = Search.objects.create(user=self.b, name="same", rules=self.rules)
        path = "/api/naukri/"
        data = {
            "url": "https://www.naukri.com/job-listings-python-developer-181226019834?tracking=abc",
            "title": "Python Developer",
            "company": "Example",
            "location": "Hyderabad, India",
            "description": "2+ years of experience. Required skills: Python and FastAPI.",
        }
        result = self.client.post(path, data, content_type="application/json")
        self.assertEqual(result.status_code, 201, result.content)
        self.assertFalse(
            self.client.post(path, data, content_type="application/json").json()[
                "changed"
            ]
        )
        self.assertNotIn("tracking", Job.objects.get().url)
        self.assertEqual(refresh_many([self.s.pk, other.pk]), 1)
        self.assertEqual(Alert.objects.get().user_id, self.a.pk)
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(path).json(), [])
        self.assertEqual(self.client.get("/api/matches/").json(), [])
        self.assertEqual(
            self.client.delete(
                path, {"id": result.json()["id"]}, content_type="application/json"
            ).status_code,
            404,
        )
        self.client.force_login(self.a)
        self.assertEqual(
            self.client.delete(
                path, {"id": result.json()["id"]}, content_type="application/json"
            ).status_code,
            200,
        )
        self.assertFalse(Job.objects.exists())

    def test_import_rejects_non_naukri_destinations_and_fees(self):
        row = dict(
            title="Python Developer",
            company="Example",
            location="London",
            description="Required skills: Python and FastAPI. Pay a registration fee.",
        )
        for url in [
            "https://example.com/job-listings-python-1234567890",
            "https://www.naukri.com/login",
            "https://www.naukri.com/job-listings-python-1234567890",
        ]:
            self.assertEqual(
                self.client.post(
                    "/api/naukri/", dict(row, url=url), content_type="application/json"
                ).status_code,
                400,
            )
        self.assertFalse(Job.objects.exists())

    def test_quality_and_posted_age(self):
        self.s.rules.update(min_evidence=2, max_posted_days=7)
        self.s.save()
        now = timezone.now().date()
        rows = []
        for i, body in enumerate(
            [
                "This job is now closed.",
                "Pay a registration fee.",
                "We never ask you to pay a registration fee.",
                "Valid job.",
                "Valid role.",
                "",
                "Good role.",
            ]
        ):
            item = post(
                num=i,
                body="2+ years of experience. Required skills: Python"
                + (" and FastAPI" if i != 6 else "")
                + ". "
                + body,
            )
            item["posted_time"] = (
                "" if i == 4 else str(now - timedelta(days=20 if i == 3 else 1))
            )
            rows.append(item)
        self.run_feed(*rows)
        self.assertEqual(refresh_search(self.s.pk), 2)
        self.assertEqual(
            set(Match.objects.values_list("job__native_id", flat=True)),
            {"okta:2", "okta:5"},
        )

    def test_scheduler_lease_and_recovery(self):
        from .tasks import schedule_matches, refresh_batch

        with patch.object(refresh_batch, "delay") as queue:
            schedule_matches()
            schedule_matches()
            queue.assert_called_once_with([self.s.pk])
            Search.objects.filter(pk=self.s.pk).update(
                leased_until=timezone.now() - timedelta(seconds=1)
            )
            schedule_matches()
            self.assertEqual(queue.call_count, 2)

    def test_public_suggestions_require_session_filter_country_and_cache(self):
        from .locations import COUNTRIES

        url = "/api/suggestions/cities/?q=London&country=GB"
        self.assertEqual(Client().get(url).status_code, 403)
        with patch("alerts.locations.requests.get") as remote:
            remote.return_value.json.return_value = {
                "results": [
                    {"country_code": cc, "name": "London", "feature_code": "PPL"}
                    for cc in ["GB", "CA"]
                ]
            }
            for _ in range(2):
                self.assertEqual(self.client.get(url).json()["items"][0], "London")
            self.assertEqual(remote.call_count, 1)
            self.assertNotIn(self.a.email, str(remote.call_args))
        self.assertEqual(len(COUNTRIES), 249)

    def test_global_reader_opt_in_preserves_default(self):
        from company_portals import _read_greenhouse
        from .collection import board_place
        from types import SimpleNamespace

        reader = SimpleNamespace(
            json=lambda *a: {
                "jobs": [
                    {
                        "title": "Python Developer",
                        "location": {"name": "Toronto, Canada"},
                        "absolute_url": "https://example.org/jobs/42",
                        "id": "42",
                        "content": "Python",
                    }
                ]
            }
        )
        self.assertEqual(_read_greenhouse(reader, "company", "Example", "board"), [])
        reader.board_place = board_place
        self.assertEqual(
            _read_greenhouse(reader, "company", "Example", "board")[0]["location"],
            "Toronto, Canada",
        )

    def test_private_import_and_new_regions_preserve_yoe(self):
        self.s.rules.update(regions=[{"country": "GB", "cities": []}])
        self.s.save()
        self.run_feed(
            post(
                location="London, UK",
                body="0-2 years of experience. Required skills: Python and FastAPI.",
            )
        )
        self.assertEqual(refresh_search(self.s.pk), 0)
        Profile.objects.filter(user=self.a).update(experience_years=2)
        Search.objects.filter(pk=self.s.pk).update(checked=None)
        self.assertEqual(refresh_search(self.s.pk), 1)

    def test_queued_mail_batches_are_deduplicated(self):
        from .tasks import dispatch, prepare_mail, send

        self.match()
        with patch.object(prepare_mail, "delay") as queue:
            dispatch()
            dispatch()
            queue.assert_called_once()
            ids, key = queue.call_args.args
        self.assertEqual(ids, [self.a.pk])
        with patch.object(send, "delay") as relay:
            prepare_mail(ids, key)
            prepare_mail(ids, key)
            relay.assert_called_once()
            self.assertEqual(Message.objects.count(), 1)

    def test_city_directory_offline_and_location_collisions(self):
        from .locations import country_codes
        import requests

        with patch("alerts.locations.requests.get", side_effect=requests.Timeout):
            self.assertEqual(
                len(self.client.get("/api/suggestions/countries/").json()["items"]), 249
            )
            data = self.client.get(
                "/api/suggestions/cities/?q=London&country=GB"
            ).json()
            self.assertTrue(data["offline"])
            self.assertIn("London", data["items"])
        self.assertIn("US", country_codes("San Francisco, CA"))
        self.assertNotIn("CA", country_codes("San Francisco, CA"))

    def test_account_throttle_still_applies_in_normal_settings(self):
        caller = Client()
        with self.settings(DEBUG=True):
            for i in range(15):
                self.assertEqual(
                    caller.post(
                        "/api/auth/reset/",
                        {"email": f"no{i}@example.org"},
                        content_type="application/json",
                    ).status_code,
                    200,
                )
            self.assertEqual(
                caller.post(
                    "/api/auth/reset/",
                    {"email": "no@example.org"},
                    content_type="application/json",
                ).status_code,
                429,
            )

    def test_region_uses_explicit_area_and_country(self):
        self.s.rules.update(
            regions=[{"country": "US", "cities": [], "areas": ["King County"]}]
        )
        self.s.save()
        self.run_feed(
            post(location="Seattle, King County, United States"),
            post(location="Austin, Texas, USA", num=2),
            post(location="King County, Canada", num=3),
        )
        self.assertEqual(refresh_search(self.s.pk), 1)
        self.assertIn("Seattle", Match.objects.get().job.location)

    def test_suggestions_do_not_mix_different_countries(self):
        with patch("alerts.locations.requests.get") as remote:
            remote.return_value.json.return_value = {
                "results": [
                    {
                        "name": "London",
                        "country_code": "GB",
                        "feature_code": "PPL",
                        "admin2": "Greater London",
                    },
                    {
                        "name": "London",
                        "country_code": "CA",
                        "feature_code": "PPL",
                        "admin2": "London Canada",
                    },
                ]
            }
            self.assertEqual(
                self.client.get("/api/suggestions/areas/?q=London&country=GB").json()[
                    "items"
                ],
                ["Greater London"],
            )
            self.assertEqual(remote.call_args.kwargs["params"]["countryCode"], "GB")
