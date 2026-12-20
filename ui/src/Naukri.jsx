import React, { useEffect, useState } from "react";
import { Alert, Button, TextField } from "@mui/material";

const blank = {
  url: "",
  title: "",
  company: "",
  location: "",
  posted: "",
  description: "",
};

// A detached template never renders the untrusted email, its scripts, or remote images.
function links(html, text) {
  const found = new Map();
  const add = (raw, title) => {
    try {
      const u = new URL(raw);
      if (
        u.protocol !== "https:" ||
        !["www.naukri.com", "naukri.com"].includes(u.host) ||
        u.username ||
        u.password
      )
        return;
      const id = u.pathname.match(
        /^\/job-listings-[\w.+%-]+-(\d{8,18})\/?$/,
      )?.[1];
      if (!id || found.has(id) || found.size >= 40) return;
      found.set(id, {
        ...blank,
        title: (title || "").trim().slice(0, 300),
        url: "https://www.naukri.com" + u.pathname,
      });
    } catch {}
  };
  if (html) {
    const template = document.createElement("template");
    template.innerHTML = html;
    for (const a of template.content.querySelectorAll("a[href]"))
      add(a.getAttribute("href"), a.textContent);
  }
  for (const hit of (text || "").matchAll(
    /https:\/\/(?:www\.)?naukri\.com\/job-listings-[\w.+%-]+-\d{8,18}/gi,
  ))
    add(hit[0], "");
  return [...found.values()];
}

export function Naukri({ api, user, go }) {
  const [form, set] = useState(blank),
    [jobs, update] = useState([]),
    [choices, options] = useState([]),
    [msg, notice] = useState(null),
    [busy, wait] = useState(false);
  async function refresh() {
    update(await api("naukri"));
  }
  useEffect(() => {
    refresh().catch((e) => notice({ bad: true, text: e.message }));
  }, []);
  async function read(file) {
    if (!file) return;
    try {
      if (file.size > 3 * 1024 * 1024)
        throw Error("Choose a job-alert email smaller than 3 MB.");
      const { default: PostalMime } = await import("postal-mime");
      const email = await PostalMime.parse(await file.arrayBuffer());
      const rows = links(email.html, email.text);
      options(rows);
      if (!rows.length)
        throw Error(
          "No direct job links found. Open the listing and paste its direct URL below.",
        );
      set(rows[0]);
      notice(null);
    } catch (e) {
      notice({ bad: true, text: e.message });
    }
  }
  async function submit(e) {
    e.preventDefault();
    wait(true);
    try {
      const res = await api("naukri", { ...form, posted: form.posted || null });
      notice({
        text: res.changed
          ? "Listing saved. Active searches will check it on the next matching run."
          : "This listing was already saved.",
      });
      set(blank);
      await refresh();
    } catch (e) {
      notice({ bad: true, text: e.message });
    } finally {
      wait(false);
    }
  }
  const field = (k, label, props = {}) => (
    <TextField
      label={label}
      value={form[k]}
      required
      onChange={(e) => set({ ...form, [k]: e.target.value })}
      {...props}
    />
  );
  return (
    <>
      <form className="panel stack" onSubmit={submit}>
        <h2>Import from Naukri</h2>
        <p>
          Upload a job-alert email to extract direct links, or enter one job
          manually. Review the job details before saving. Only your account can
          match these listings.
        </p>
        <div className="row">
          <Button component="label" variant="outlined">
            Read .eml file
            <input
              hidden
              type="file"
              accept=".eml,message/rfc822"
              onChange={(e) => read(e.target.files[0])}
            />
          </Button>
          <Button
            href="https://www.naukri.com/"
            target="_blank"
            rel="noreferrer"
          >
            Open Naukri ↗
          </Button>
        </div>
        <small>
          The email stays in your browser. Only the fields below are saved.
          Paste the job description without personal contact details. Imports
          are eligible for 30 days.
        </small>
        {!!choices.length && (
          <TextField
            label="Links from your email"
            select
            SelectProps={{ native: true }}
            value={form.url}
            onChange={(e) =>
              set(choices.find((j) => j.url === e.target.value) || blank)
            }
          >
            <option value="">Select a listing</option>
            {choices.map((row, i) => (
              <option key={row.url} value={row.url}>
                {i + 1}. {row.title || row.url.split("-").pop()}
              </option>
            ))}
          </TextField>
        )}
        {field("url", "Naukri job URL", {
          type: "url",
          placeholder: "https://www.naukri.com/job-listings-…",
        })}
        <div className="grid">
          {field("title", "Job title")}
          {field("company", "Company")}
          {field("location", "City and country or remote location")}
          {field("posted", "Posted on (optional)", {
            type: "date",
            required: false,
            InputLabelProps: { shrink: true },
          })}
        </div>
        {field("description", "Job description and experience requirements", {
          multiline: true,
          minRows: 4,
          inputProps: { minLength: 30, maxLength: 25000 },
        })}
        {msg && (
          <Alert severity={msg.bad ? "error" : "success"}>{msg.text}</Alert>
        )}
        <div className="row">
          <Button type="submit" variant="contained" disabled={busy}>
            Save private listing
          </Button>
          <Button onClick={() => go("Searches")}>Manage searches</Button>
        </div>
        <small>
          If you restrict companies, include Naukri in the source list. Existing
          matching criteria still apply.
        </small>
      </form>
      {jobs.map((j) => (
        <article key={j.id} className="panel row">
          <div>
            <small>
              {j.company} · {j.location}
            </small>
            <h3>{j.title}</h3>
          </div>
          <Button href={j.url} target="_blank" rel="noreferrer">
            View ↗
          </Button>
          <Button
            color="error"
            onClick={async () => {
              if (!confirm("Delete this private listing?")) return;
              try {
                await api("naukri", { id: j.id }, "DELETE");
                await refresh();
              } catch (e) {
                notice({ bad: true, text: e.message });
              }
            }}
          >
            Remove
          </Button>
        </article>
      ))}
    </>
  );
}
