import { Naukri } from "./Naukri";
import React, { useState as state, useEffect } from "react";
import { createRoot } from "react-dom/client";
import {
  Alert,
  Button,
  Checkbox,
  FormControlLabel,
  TextField,
  ThemeProvider,
  createTheme,
  Chip,
  Autocomplete,
  CircularProgress,
} from "@mui/material";
import catalog from "../../docs/data.js";
import { extract } from "./resume";
import "./app.css";
import { Regions, Tokens, Sources, regionName } from "./Discovery";
const theme = createTheme({
  palette: { primary: { main: "#126259" }, error: { main: "#a83930" } },
  typography: {
    fontFamily: "Inter, system-ui, sans-serif",
    button: { textTransform: "none", fontWeight: 650 },
  },
  shape: { borderRadius: 11 },
  components: {
    MuiButton: { defaultProps: { disableElevation: true } },
    MuiTextField: { defaultProps: { size: "small", fullWidth: true } },
  },
});
const list = (s) =>
  s
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean);
const stamp = (x) =>
  x
    ? new Date(x).toLocaleString(undefined, {
        dateStyle: "medium",
        timeStyle: "short",
      })
    : "Waiting for first scan";
const flatten = (o) =>
  typeof o === "string" ? o : Object.values(o).map(flatten).join(" ");
async function api(path, data, method = data ? "POST" : "GET", query = "") {
  const csrftoken = document.cookie
    .split("; ")
    .find((v) => v.startsWith("csrftoken="))
    ?.split("=")[1];
  const r = await fetch("/api/" + path + "/" + query, {
    method,
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": csrftoken || "",
    },
    body: data ? JSON.stringify(data) : undefined,
  });
  const result = await r
    .json()
    .catch(() => ({ detail: "Request failed. Refresh and try again." }));
  if (!r.ok) throw Error(flatten(result));
  return result;
}
function Brand() {
  return (
    <strong className="brand">
      <span className="logo">
        <svg
          width="25"
          height="25"
          viewBox="0 0 24 24"
          fill="none"
          stroke="white"
          strokeWidth="1.8"
        >
          <path d="M5 15v-5a7 7 0 0114 0v5l2 3H3l2-3M10 21h4" />
        </svg>
      </span>
      Job Alerts
    </strong>
  );
}
const [link, code] = location.hash.slice(1).split("=");
if (code) history.replaceState(null, "", location.pathname);
window.addEventListener("hashchange", () => {
  if (location.hash) location.reload();
});
function Account({ notify, reload, unsubscribe, finish }) {
  const [action, set] = state(
    unsubscribe
      ? "unsubscribe"
      : code && link === "confirm"
        ? "confirm"
        : "login",
  );
  const [loading, wait] = state(false);
  const title = {
    login: "Welcome back",
    register: "Create your account",
    reset: "Reset your password",
    confirm: "Choose a password",
    unsubscribe: "Pause all emails",
  }[action];
  async function submit(e) {
    e.preventDefault();
    wait(true);
    try {
      const d = Object.fromEntries(new FormData(e.target));
      const result = await api("auth/" + action, { ...d, code });
      if (action === "unsubscribe") {
        finish();
        notify("All alerts paused.");
        await reload();
      } else if (result.detail) {
        notify(result.detail);
        set("login");
      } else {
        notify("");
        await reload();
      }
    } catch (err) {
      notify(err.message, true);
    } finally {
      wait(false);
    }
  }
  return (
    <main className="access">
      <div className="intro">
        <Brand />
        <h1>Find a role that fits your next move.</h1>
        <p>
          Save your searches, compare required skills and receive openings on
          your schedule.
        </p>
      </div>
      <form onSubmit={submit} className="panel stack">
        <h2>{title}</h2>
        {action === "unsubscribe" ? (
          <p>You can resume alerts from your profile at any time.</p>
        ) : (
          <>
            {action !== "confirm" && (
              <TextField
                label="Email address"
                type="email"
                name="email"
                required
                autoComplete="email"
              />
            )}
            {["login", "confirm"].includes(action) && (
              <TextField
                type="password"
                label="Password"
                name="password"
                autoComplete={
                  action === "login" ? "current-password" : "new-password"
                }
                required
              />
            )}
            {action === "register" && (
              <p>
                We’ll email a verification link. Choose a password to begin your
                seven-day trial.
              </p>
            )}
          </>
        )}
        <Button
          variant="contained"
          size="large"
          type="submit"
          disabled={loading}
        >
          {
            {
              login: "Sign in",
              register: "Send verification link",
              reset: "Send reset link",
              confirm: "Continue",
              unsubscribe: "Pause alerts",
            }[action]
          }
        </Button>
        {action === "login" ? (
          <div className="row">
            <Button onClick={() => set("register")}>Create account</Button>
            <Button onClick={() => set("reset")}>Forgot password?</Button>
          </div>
        ) : (
          <Button
            onClick={() => {
              set("login");
              finish();
            }}
          >
            Back to sign in
          </Button>
        )}
      </form>
    </main>
  );
}
const Check = ({ label, checked, change }) => (
  <FormControlLabel
    control={
      <Checkbox
        checked={!!checked}
        onChange={(e) => change(e.target.checked)}
      />
    }
    label={label}
  />
);
function Choices({ label, options, value, change }) {
  return (
    <Autocomplete
      multiple
      size="small"
      options={Object.keys(options)}
      value={value || []}
      onChange={(_, v) => change(v)}
      getOptionLabel={(v) => options[v] || v}
      renderInput={(params) => <TextField {...params} label={label} />}
    />
  );
}
function Profile({ user, run, go, setDraft }) {
  const p = user.profile;
  const [v, set] = state({ ...p, skills: p.skills.join(", ") });
  const [hints, hint] = state(null);
  const [busy, wait] = state(false);
  const [fileError, problem] = state("");
  const field = (k, label, props = {}) => (
    <TextField
      label={label}
      value={v[k] ?? ""}
      onChange={(e) => set({ ...v, [k]: e.target.value })}
      {...props}
    />
  );
  async function read(file) {
    if (!file) return;
    wait(true);
    problem("");
    try {
      const f = await extract(file);
      set({
        ...v,
        name: f.name || v.name,
        experience_years: f.years ?? v.experience_years,
        skills: f.skills.join(", ") || v.skills,
      });
      hint(f);
    } catch (e) {
      problem(e.message);
    } finally {
      wait(false);
    }
  }
  function save(e) {
    e.preventDefault();
    run(async () => {
      await api("me", { ...v, skills: list(v.skills) }, "PATCH");
      if (!user.searches.length) {
        setDraft(hints);
        go("Searches");
      }
    }, "Profile saved. Your searches will be refreshed.");
  }
  return (
    <form onSubmit={save} className="panel stack">
      <div className="row">
        <div>
          <h2>Your profile</h2>
          <p>{user.email}</p>
        </div>
        <Button component="label" variant="outlined">
          {busy ? "Reading…" : "Import résumé"}
          <input
            type="file"
            hidden
            accept=".pdf,.docx,.txt"
            onChange={(e) => read(e.target.files[0])}
          />
        </Button>
      </div>
      <p>
        PDF, DOCX or TXT · Read locally in this browser. Confirm your experience
        and skills before saving.
      </p>
      {fileError && <Alert severity="warning">{fileError}</Alert>}
      {hints && (
        <Alert severity="info">
          Review the suggested values below. Saving updates your profile for
          every search.
        </Alert>
      )}
      <div className="grid">
        {field("name", "Name")}
        {field("experience_years", "Years of experience", {
          type: "number",
          required: true,
          inputProps: { step: "any", min: 0, max: 50 },
        })}
      </div>
      <Tokens
        label="Skills"
        kind="skills"
        value={list(v.skills)}
        change={(items) => set({ ...v, skills: items.join(", ") })}
      />
      <Sources />
      <h3>Email preferences</h3>
      <Check
        label="Enable alerts"
        checked={v.enabled}
        change={(enabled) => set({ ...v, enabled })}
      />
      <Autocomplete
        size="small"
        disableClearable
        options={
          Intl.supportedValuesOf?.("timeZone")
            ?.concat(["UTC", "Asia/Kolkata"])
            .filter((x, i, a) => a.indexOf(x) === i) || ["UTC", "Asia/Kolkata"]
        }
        value={v.zone}
        onChange={(_, zone) => set({ ...v, zone })}
        renderInput={(p) => <TextField {...p} label="Time zone" />}
      />
      <div className="grid">
        {["quiet_start", "quiet_end"].map((k, i) => (
          <React.Fragment key={k}>
            {field(k, i ? "Resume at hour" : "Pause at hour", {
              type: "number",
              inputProps: { min: 0, max: 23 },
              required: true,
            })}
          </React.Fragment>
        ))}
      </div>
      <p>
        Use local hours from 0 to 23. Set both hours equal to turn off quiet
        hours.
      </p>
      <div className="row">
        <Button variant="contained" type="submit" disabled={busy}>
          Save profile
        </Button>
        <Button href="/api/me/export/">Export my data</Button>
        <Button
          color="error"
          onClick={() => {
            const password = prompt(
              "Permanently delete your account and data? Enter your password to confirm.",
            );
            if (password)
              run(() => api("me", { password }, "DELETE"), "Account deleted.");
          }}
        >
          Delete account
        </Button>
      </div>
    </form>
  );
}
function Editor({ item, draft, run, close, feeds }) {
  const [form, set] = state(
    item || { name: "My search", frequency: "hourly", enabled: true },
  );
  const r = item?.rules || {};
  const [rules, edit] = state({
    regions: r.regions || [
      { country: "IN", cities: r.cities || draft?.cities || [] },
    ],
    remote_scope: r.remote_india === false ? "same" : "country",
    max_posted_days: 0,
    min_evidence: 1,
    min_match: 60,
    age_hours: 0,
    mode: "",
    must_mode: "any",
    python_rules: draft?.pythonRules || false,
    ...r,
    roles: (r.roles || draft?.roles || []).join(", "),

    must_have: (r.must_have || []).join(", "),
    exclude_title_words: (r.exclude_title_words || []).join(", "),
  });
  const update = (k) => (v) => edit({ ...rules, [k]: v });
  const field = (k, label, props = {}) => (
    <TextField
      label={label}
      value={rules[k]}
      onChange={(e) => update(k)(e.target.value)}
      {...props}
    />
  );
  const select = (k, label, pairs) =>
    field(k, label, {
      select: true,
      SelectProps: { native: true },
      InputLabelProps: { shrink: true },
      children: Object.entries(pairs).map(([v, t]) => (
        <option value={v} key={v}>
          {t}
        </option>
      )),
    });
  function save(e) {
    e.preventDefault();
    run(async () => {
      const vals = { ...rules };
      if (vals.mode === "remote" && vals.remote_scope === "off")
        vals.remote_scope = "same";
      vals.cities = vals.regions.flatMap((r) => r.cities);
      delete vals.remote_india;
      for (const k of ["roles", "must_have", "exclude_title_words"])
        vals[k] = list(vals[k]);
      await api(
        item ? "searches/" + item.id : "searches",
        { ...form, rules: vals },
        item ? "PUT" : "POST",
      );
      close();
    }, "Search saved. Matches will appear after the next scan.");
  }
  const companies = Object.fromEntries(feeds.map((f) => [f.key, f.name]));
  return (
    <form onSubmit={save} className="panel stack">
      <div className="row">
        <h2>{item ? "Edit search" : "New search"}</h2>
        <Button onClick={close}>Cancel</Button>
      </div>
      <TextField
        required
        label="Search name"
        value={form.name}
        onChange={(e) => set({ ...form, name: e.target.value })}
      />
      <Tokens
        label="Job titles"
        kind="titles"
        value={list(rules.roles)}
        change={(items) => update("roles")(items.join(", "))}
        placeholder="Python Developer, AI Engineer"
      />
      <Regions value={rules.regions} change={update("regions")} />
      <div className="grid">
        {select("mode", "Work mode", {
          "": "Any",
          remote: "Remote only",
          hybrid: "Hybrid only",
          "on-site": "On-site only",
        })}
        {(!rules.mode || rules.mode === "remote") &&
          select("remote_scope", "Remote eligibility", {
            same: "Selected cities or countries",
            country: "Anywhere in selected countries",
            worldwide: "Selected countries + worldwide",
            only_global: "Worldwide remote only",
            ...(!rules.mode ? { off: "Exclude remote roles" } : {}),
          })}
      </div>
      <small>
        Worldwide remote requires an explicit global location. A country-only
        posting must match a selected country. Availability varies by employer.
      </small>
      <div className="grid">
        <Tokens
          label="Required skills"
          kind="skills"
          value={list(rules.must_have)}
          change={(items) => update("must_have")(items.join(", "))}
        />
        {select("must_mode", "Require", {
          any: "Any keyword",
          all: "All keywords",
        })}
        <Tokens
          label="Exclude title words"
          kind="titles"
          value={list(rules.exclude_title_words)}
          change={(items) => update("exclude_title_words")(items.join(", "))}
        />
        {field("min_match", "Minimum coverage (%)", {
          type: "number",
          required: true,
          inputProps: { min: 0, max: 100 },
        })}
      </div>
      <Check
        label="Use Python developer rules"
        checked={rules.python_rules}
        change={update("python_rules")}
      />
      {!rules.python_rules && (
        <Choices
          label="Exclude job families"
          options={Object.fromEntries(catalog.stacks.map((k) => [k, k]))}
          value={rules.avoid_stacks}
          change={update("avoid_stacks")}
        />
      )}
      <Choices
        label="Company or source (all by default)"
        options={companies}
        value={rules.companies}
        change={update("companies")}
      />
      <div className="grid">
        {select("max_posted_days", "Employer posting date", {
          0: "Any date",
          1: "Past day",
          3: "Past 3 days",
          7: "Past 7 days",
          14: "Past 14 days",
          30: "Past 30 days",
        })}
        {select("min_evidence", "Minimum required skill groups", {
          1: "1 or more",
          2: "2 or more",
          3: "3 or more",
          5: "5 or more",
        })}
      </div>
      <small>
        A posting date filter excludes undated jobs. The discovery filter uses
        the first time we saw the job.
      </small>
      <Sources />
      <div className="grid">
        {field("age_hours", "Hours since discovery (0 for all)", {
          type: "number",
          inputProps: { min: 0, max: 8760 },
        })}
        <TextField
          label="Delivery"
          select
          SelectProps={{ native: true }}
          value={form.frequency}
          onChange={(e) => set({ ...form, frequency: e.target.value })}
        >
          <option value="instant">After each scan</option>
          <option value="hourly">Hourly</option>
          <option value="daily">Daily at 8 am</option>
        </TextField>
      </div>
      <div className="row">
        <Check
          label="Active"
          checked={form.enabled}
          change={(enabled) => set({ ...form, enabled })}
        />
        <Button type="submit" variant="contained">
          Save search
        </Button>
      </div>
    </form>
  );
}
function Searches({ user, draft, run, go }) {
  const [edit, set] = state(user.searches.length ? null : {});
  if (!user.profile.skills.length)
    return (
      <Button onClick={() => go("Profile")}>Complete your profile first</Button>
    );
  if (edit)
    return (
      <Editor
        item={edit.id ? edit : null}
        feeds={user.feeds}
        draft={draft}
        run={run}
        close={() => set(null)}
      />
    );
  return (
    <>
      <Button variant="contained" onClick={() => set({})}>
        + New search
      </Button>
      {user.searches.map((s) => (
        <article key={s.id} className="panel">
          <div className="row">
            <h2>{s.name}</h2>
            <Chip label={s.enabled ? s.frequency : "Paused"} />
          </div>
          <p>
            {s.rules.roles.join(", ")} ·{" "}
            {s.rules.regions
              ?.map(
                (r) =>
                  regionName(r.country) +
                  (r.cities?.length || r.areas?.length
                    ? " (" +
                      [...(r.cities || []), ...(r.areas || [])].join(", ") +
                      ")"
                    : ""),
              )
              .join(" · ") ||
              s.rules.cities.join(", ") ||
              "Remote India"}{" "}
            · {s.rules.min_match}% minimum
          </p>
          <p>{stamp(s.checked)}</p>
          <Button onClick={() => set(s)}>Edit</Button>
          <Button
            onClick={() =>
              run(
                () =>
                  api("searches/" + s.id, { ...s, enabled: !s.enabled }, "PUT"),
                "Search updated.",
              )
            }
          >
            {s.enabled ? "Pause" : "Resume"}
          </Button>
          <Button
            color="error"
            onClick={() =>
              confirm("Delete this search?") &&
              run(
                () => api("searches/" + s.id, {}, "DELETE"),
                "Search removed.",
              )
            }
          >
            Delete
          </Button>
        </article>
      ))}
    </>
  );
}
function Listings({ user, run, go }) {
  const [filter, set] = state("");
  const [cursors, move] = state([]);
  const [page, load] = state(null);
  const before = cursors.at(-1);
  useEffect(() => {
    let current = true;
    const query = new URLSearchParams({
      state: filter || "latest",
      limit: "25",
    });
    if (before) query.set("before", before);
    api("matches", null, "GET", "?" + query)
      .then((rows) => {
        if (current) load(rows);
      })
      .catch(() => {
        if (current) load(false);
      });
    return () => {
      current = false;
    };
  }, [user, filter, before]);
  if (page === null) return <CircularProgress />;
  if (!page)
    return (
      <Alert severity="error">Unable to load matches. Please refresh.</Alert>
    );
  function navigate(next) {
    move(next);
    load(null);
    window.scrollTo(0, 0);
  }
  const jobs = page.results;
  return (
    <>
      <div className="row">
        <div>
          {["", "saved", "applied", "hidden"].map((k) => (
            <Button
              key={k}
              onClick={() => {
                if (k !== filter) {
                  set(k);
                  navigate([]);
                }
              }}
              variant={k === filter ? "contained" : "text"}
            >
              {k ? k[0].toUpperCase() + k.slice(1) : "Latest"}
            </Button>
          ))}
        </div>
        <Button onClick={() => go("Searches")}>Manage searches →</Button>
      </div>
      {jobs.map((j) => (
        <article className="panel" key={j.id}>
          <div className="row">
            <div>
              <small>
                {j.company} · {j.location} · {j.source}
              </small>
              <h2>{j.title}</h2>
            </div>
            <b className="score">{j.score}% coverage</b>
          </div>
          <p>
            {j.search} · Experience {j.experience} ·{" "}
            {j.posted ? "Listed " + j.posted : "Found " + stamp(j.found)}
          </p>
          <p>
            Matched {j.matched_skills.join(", ") || "none"}{" "}
            {j.required_groups < 3 ? "· Limited evidence" : ""}
          </p>
          {j.optional_skills?.length > 0 && (
            <p>Preferred {j.optional_skills.join(", ")}</p>
          )}
          {j.missing_skills.length > 0 && (
            <p>Missing {j.missing_skills.join(", ")}</p>
          )}
          <div className="row">
            <Button
              variant="contained"
              href={j.url}
              target="_blank"
              rel="noreferrer"
            >
              View opening ↗
            </Button>
            <div>
              {Object.entries({
                saved: "Save",
                applied: "Applied",
                hidden: "Hide",
              }).map(([s, t]) => (
                <Button
                  key={s}
                  onClick={() =>
                    run(
                      () =>
                        api(
                          "jobs/" + j.id,
                          { state: j.state === s ? "" : s },
                          "PUT",
                        ),
                      "Status updated.",
                    )
                  }
                >
                  {j.state === s ? "Undo " + t.toLowerCase() : t}
                </Button>
              ))}
            </div>
          </div>
        </article>
      ))}
      {(cursors.length > 0 || page.before) && (
        <div className="row">
          <Button
            disabled={!cursors.length}
            onClick={() => navigate(cursors.slice(0, -1))}
          >
            Previous
          </Button>
          <span>Page {cursors.length + 1}</span>
          <Button
            disabled={!page.before}
            onClick={() => navigate([...cursors, page.before])}
          >
            Next
          </Button>
        </div>
      )}
      {!jobs.length && (
        <div className="panel">
          <h2>{filter ? "Nothing here yet" : "Waiting for matches"}</h2>
          <p>
            {filter
              ? "Use the controls on an opening to organize your list."
              : "Check your saved searches and source status. New matches appear after collection."}
          </p>
        </div>
      )}
    </>
  );
}
function History({ user }) {
  const [rows, load] = state([]);
  useEffect(() => {
    api("alerts")
      .then(load)
      .catch(() => load(null));
  }, [user]);
  return (
    <>
      <div className="panel">
        <h2>Email history</h2>
        {!rows?.length && (
          <p>{rows ? "No messages yet." : "History is unavailable."}</p>
        )}
        {rows?.map((m, i) => (
          <div className="line" key={i}>
            <span>{stamp(m.created)}</span>
            <span>{m.attempts} attempts</span>
            <Chip label={m.state} />
          </div>
        ))}
      </div>
      <div className="panel">
        <h2>Source health</h2>
        {user.feeds.map((f) => (
          <div className="line" key={f.key}>
            <strong>{f.name}</strong>
            <span>{stamp(f.last_ok)}</span>
            <Chip label={f.status} />
          </div>
        ))}
      </div>
    </>
  );
}
function App() {
  const [user, save] = state(null),
    [page, go] = state("Matches"),
    [note, set] = state(null),
    [draft, setDraft] = state(null);
  const [unsub, finish] = state(link === "unsubscribe" && !!code);
  const notify = (msg, bad = false) => set(msg ? { msg, bad } : null);
  async function reload() {
    const u = await api("session");
    save(u);
    if (!u.email) {
      setDraft(null);
      go("Matches");
    } else if (!u.profile.skills.length) go("Profile");
    else if (!u.searches.length && page === "Matches") go("Searches");
  }
  useEffect(() => {
    reload().catch((e) => notify(e.message, true));
  }, []);
  useEffect(() => {
    if (!user?.email || !["Matches", "Alerts"].includes(page)) return;
    const timer = setInterval(() => {
      if (!document.hidden)
        reload().catch(() => notify("Refresh failed. Please try again.", true));
    }, 30000);
    return () => clearInterval(timer);
  }, [page, user?.email]);
  const run = async (fn, msg) => {
    try {
      await fn();
      await reload();
      notify(msg);
    } catch (e) {
      notify(e.message, true);
    }
  };
  const props = { user, run, go, draft, setDraft };
  return (
    <>
      {note && (
        <Alert
          className="notice"
          severity={note.bad ? "error" : "success"}
          onClose={() => set(null)}
        >
          {note.msg}
        </Alert>
      )}
      {!user ? (
        <main>
          <CircularProgress />
        </main>
      ) : !user.email || unsub ? (
        <Account
          {...{ notify, reload }}
          unsubscribe={unsub}
          finish={() => finish(false)}
        />
      ) : (
        <>
          <header>
            <div className="row shell">
              <Brand />
              <Button
                onClick={() => run(() => api("auth/logout", {}), "Signed out.")}
              >
                Sign out
              </Button>
            </div>
          </header>
          <main className="shell stack">
            <div className="row">
              <div>
                <small>{user.profile.name || user.email}</small>
                <h1>{page}</h1>
              </div>
              <Chip
                label={
                  user.profile.trial_until
                    ? "Trial ends " +
                      new Date(user.profile.trial_until).toLocaleDateString()
                    : "Full access"
                }
              />
            </div>
            <nav>
              {["Matches", "Searches", "Naukri", "Alerts", "Profile"].map(
                (k) => (
                  <button
                    className={page === k ? "active" : ""}
                    key={k}
                    onClick={() => {
                      go(k);
                      set(null);
                    }}
                  >
                    {k}
                  </button>
                ),
              )}
            </nav>
            {!user.active && (
              <Alert severity="warning">
                Email alerts are paused. Check your preferences, delivery status
                or plan.
              </Alert>
            )}
            {!user.feeds.length && (
              <Alert severity="info">
                No sources are enabled yet. You can still set up your searches.
              </Alert>
            )}
            {page === "Naukri" ? (
              <Naukri key={user.email} api={api} user={user} go={go} />
            ) : page === "Profile" ? (
              <Profile {...props} />
            ) : page === "Searches" ? (
              <Searches {...props} />
            ) : page === "Alerts" ? (
              <History key={user.email} user={user} />
            ) : (
              <Listings key={user.email} {...props} />
            )}
          </main>
        </>
      )}
    </>
  );
}
createRoot(document.getElementById("app")).render(
  <ThemeProvider theme={theme}>
    <App />
  </ThemeProvider>,
);
