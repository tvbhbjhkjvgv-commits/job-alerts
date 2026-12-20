# Job Alerts for multiple users

Run the new application from the repository root. The original GitHub Pages editor in `docs/` and its Actions workflows stay available during migration. Deploying the Django app requires a Python host. GitHub Pages cannot run these workers or store sessions.

## Local trial

Use Python 3.12 and Node 24. The downloadable updated ZIP includes the compiled `assets/` folder, so you can skip both npm commands if that folder is present. A fresh Git checkout needs the UI build.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-platform.txt
npm --prefix ui ci --ignore-scripts
npm --prefix ui run build
export ALERTS_DEV=1
python manage.py migrate
python manage.py demo_jobs
python manage.py runserver 127.0.0.1:8000
```

Visit [the local application](http://127.0.0.1:8000/). Choose **Create account** and use a test address. The local console prints a private verification link. Open it and choose your password. Local development uses SQLite and console mail. Keep the development server private.

For a quick match, enter 2.5 years, Python and FastAPI. Save a search for Python Developer in Hyderabad. In a second terminal with the virtual environment active and `ALERTS_DEV=1`, run `python manage.py demo_jobs` again to refresh all saved searches and reload Matches. The demo uses synthetic jobs and example.org links. The command never sends mail. Normal background delivery is off by default.

## What changed

- Session accounts replace repository tokens in the new UI. Signup and password reset both use a one-time email link. The seven-day trial starts when the user confirms their email. Each account has one verified destination, one profile, several searches and a private dashboard.
- PDF, DOCX and TXT reading stays in the browser. The existing résumé parser and job experience checks remain in use. The original inclusive upper bound accepts 2.0 years for a 0–2 role and excludes 2.5. The new application neither rounds nor overrides this decision.
- Search requests reuse the existing title, location, employment, skill and role-fit rules. Candidate-specific dictionaries stay isolated. Skill coverage is a percentage of required groups. Preferred skills and evidence strength are separate. A 2-of-2 match is 100%. Both Any and All mandatory keywords work in Python mode. The generic CLI still uses its original scoring policy.
- Each enabled employer adapter runs once per collection cycle for its distinct roles and locations. Only matching accounts get alerts. PostgreSQL stores listing IDs, changes, per-user matches, delivery items and provider events. A user receives one email item per source and native opening ID even if several searches overlap. Similar text alone never merges separate requisitions. Discovery age means elapsed time since collection.
- Alert delivery supports instant after discovery, the next local hour or 8 am daily. Quiet hours apply before dispatch. Resend batches contain at most 50 jobs for one account. The message UUID is the provider idempotency key. A signed delivery callback updates the status. A bounce or complaint suppresses future alerts. An unresolved provider response stops for review after bounded retries. Operator access uses Django staff permissions and an authenticator app.
- The legacy runner also avoids recording an unsuccessful hourly email as sent, resets custom skill definitions between profiles, and skips outbound calls and history writes for hourly previews.

## Stage on a server

1. Copy `.env.example` to `.env` on the server. Set a distinct strong database password, a random Django secret of at least 50 characters, the public HTTPS origin, the verified sender address, a Resend API key and the webhook signing secret. Keep `SEND_ENABLED=0` while testing. This disables scheduled alert mail. User-requested verification and reset messages still use the provider in production. Use a separate test account and domain for staging.
2. Run `docker compose up --build -d`. The init service applies migrations and registers the 78 adapters disabled. Check `docker compose logs init` and `docker compose ps`. The example binds the web process to localhost. Terminate HTTPS on the host using `deploy/nginx.conf.example` inside your TLS virtual host. Only trust forwarded headers from this proxy. Check `/health/`.
3. Run `docker compose exec web python manage.py createsuperuser`, then `docker compose exec web python manage.py enroll_operator USERNAME` from a private terminal. Import the setup URI into an authenticator. Use `/admin/` to review sources, accounts, trials, scans and delivery attempts.
4. Configure Resend to send signed `email.delivered`, `email.bounced`, `email.complained` and `email.failed` events to `/api/webhooks/email/`. Confirm provider acceptance, webhook receipt and unsubscribe in staging. Keep only one Beat scheduler. PostgreSQL remains the source of pending messages when Redis is restarted.
5. Enable only permitted, tested company sources in the operator area or run `docker compose exec web python manage.py setup_sources --enable okta` for a permitted pilot. Set the desired interval. The optional AI reader uses the existing provider configuration and processes job text only. No keys are needed for deterministic matching.
6. Validate account isolation, source freshness, queue age, database backups and email delivery. Switch the pilot accounts off in the old system before enabling delivery in the new one. Set `SEND_ENABLED=1` then run `docker compose up -d`. Monitor worker logs and delivery status. Never run both senders for the same person.

## Migrate privately

Preview using `python manage.py import_candidates /private/candidates` on a trusted host with the target database configured. Mount the private input directory read-only when using containers. Optionally pass `--history /private/history` with a subfolder per candidate ID containing `company_portal_state.json`, `seen_job_ids.json` and `hyderabad_alert_state.json`. Add `--apply` after reviewing the counts. Reruns skip existing accounts.

Each imported account starts inactive. The owner can use Create account with the imported address to activate it. The importer preserves the confirmed years, skills, access plan, trial end, pause state and career preferences. It skips ambiguous addresses and conflicting IDs. It does not send invitations. Previously observed records remain separate from confirmed delivery data. Historical discoveries before activation are excluded from automated mail for imported accounts. Review any legacy LinkedIn and push subscriptions separately.

To roll back, disable scheduled delivery, stop the new scheduler and workers, reconcile accepted messages, and only then resume the old sender for affected accounts. Keep an encrypted database backup and rehearse restoration before migration. Avoid placing private data, console verification links or keys in this repository.

## Validation

For a clean UI build and the full platform suite, install the Python requirements and run `bash tools/verify_platform.sh`. This runs the SQLite tests in isolation. If you set `PGHOST` to a disposable server, it repeats the tests on PostgreSQL. It does not need any production keys.

The dashboard pages through 25 distinct openings at a time. Saved, hidden and applied filters run on the server before pagination. Each scheduled digest records the listing and search revisions it used. The worker discards obsolete unsent content and can rebuild it on the next dispatch. If an earlier attempt may have reached the provider, the message goes to operator review.

```bash
export ALERTS_DEV=1
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test alerts
for test in tests/test_*.py; do python "$test" || exit 1; done
node tests/test_page.js
```

Run the same tests with `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD` and `PGDATABASE` pointing to a disposable PostgreSQL database. The test database user needs permission to create a test database. Use only synthetic data.

## Release limits

The new scheduler uses company career sources and privately imported Naukri listings. It does not run the legacy LinkedIn guest scraper or send push notifications. No paid billing or team management is included. Existing per-source pagination limits and source availability still apply. Complete Greenhouse, Lever and Ashby snapshots expire missing jobs after two days. Partial scans and other adapters need operator review. Cross-provider duplicates with different identifiers can still appear. This release has no measured production capacity. Test real feed coverage, provider credentials, backup retention, load and privacy requirements before public rollout.

## Countries and remote work

On **Searches**, choose **New search**. Pick a country and leave both location fields empty to cover the whole country. Add cities, counties, states or regions to match any of the named areas. You can add another country with different filters. **All countries** accepts any location. Choose **Remote only** and then the appropriate scope.

| Selection | Remote eligibility |
| --- | --- |
| Selected cities or countries | Match the same geographic filters as other roles |
| Anywhere in selected countries | Include remote roles within the selected countries, even outside selected cities |
| Selected countries + worldwide | Include the previous group plus explicitly global postings |
| Worldwide remote only | Require a worldwide or equivalent global location |
| Exclude remote roles | Available with Any work mode |

A named area needs evidence in the posting's location. Searches filter eligibility, they cannot determine work authorization. A location can be ambiguous or missing. A regional posting with no identifiable country is not automatically worldwide. The global application can read non-India openings from enabled Greenhouse, Lever, Ashby and SmartRecruiters boards. Other legacy collectors may remain India-only. Companies and source coverage depend on enabled feeds. SmartRecruiters reads up to 300 recent records per employer. Existing searches keep their original geography until edited with the new controls.

Directory requests go through authenticated fixed endpoints. They send a typed query, language and optional country code to the relevant provider. No candidate email, ID or résumé file is submitted to a directory. Avoid typing sensitive data. Prefer access logs that omit query strings. Check provider usage quotas for your deployment.

- [FIRST country data](https://api.first.org/data/v1/countries?limit=300) supplements the bundled public-domain IANA country table. The list has 249 country and territory codes.
- [Open-Meteo geocoding](https://open-meteo.com/en/docs/geocoding-api) uses [GeoNames](https://www.geonames.org/) data. Local city and US county fallback uses geonamescache. GeoNames data is provided under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Smaller or ambiguous places may require manual entry.
- [European Commission ESCO](https://esco.ec.europa.eu/) supplies occupation and skill suggestions alongside the local skill catalog. Type and press Enter to add your own. Company options come from enabled sources. Time zones use the browser's Intl directory.
- Employer posting age uses the dates the source provides, which may refer to an update. When a posting date limit is selected, undated jobs are excluded. Discovery age is a separate filter. The evidence selector sets the minimum number of distinct required skill groups. Rules suppress common explicit closure and fee-request wording. They cannot guarantee every posting is open or legitimate.

## Naukri imports

Save a Naukri job-alert email as an EML file, choose **Naukri** and select **Read .eml file**. Direct listing links are extracted locally. Select a link, confirm the title, employer, location, complete description and optional date, then save. For redirected or shortened links open the listing yourself and paste its final direct Naukri URL. Add one listing at a time. Tracking queries are discarded. The same job ID for the same account updates the listing. The service does not log into Naukri, scrape its pages, sync your mailbox or verify the live listing. Only the submitted fields go to the application.

Imports stay separate per account and never go to the shared AI reader. The account can hold 100 imports and remove them from the Naukri tab. Imports are eligible for 30 days from first import. They remain stored until removed or the account is deleted. In a search restricted to specific companies, select the Naukri source as well. Editing a source or deleting a listing does not recall messages already sent.

## Scaling and checks

Run migrations before starting workers. The Compose example separates scheduling, collection, matching and mail processing. Restart workers with each code update to clear local scoring caches. Keep one Beat instance. Read [the measured load test](benchmarks/Job_Alerts_Load_Test.md) before sizing a production system. Production traffic, live site quotas, queue latency and mail-provider throughput require separate tests.
