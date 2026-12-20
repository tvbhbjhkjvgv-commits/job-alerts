import React, { useEffect, useState } from "react";
import { Autocomplete, Button, TextField, Alert } from "@mui/material";
import catalog from "../../docs/data.js";

const local = {
  skills: Object.keys(catalog.skills),
  titles: [
    "AI Engineer",
    "Machine Learning Engineer",
    "Python Developer",
    "Backend Engineer",
    "Software Engineer",
    "Full Stack Developer",
    "Data Engineer",
    "Data Scientist",
    "Frontend Developer",
    "SRE",
    "DevOps Engineer",
    "Product Manager",
    "Business Analyst",
  ],
  cities: [],
};
const unique = (values) => [
  ...new Set(values.map((s) => s.trim()).filter(Boolean)),
];
function useOptions(kind, term, country = "") {
  const [data, setData] = useState({ items: kind === "countries" ? {} : [] });
  useEffect(() => {
    const controller = new AbortController();
    if (kind !== "countries" && term.trim().length < 2) {
      setData({ items: [] });
      return;
    }
    const timeout = setTimeout(
      async () => {
        const params = new URLSearchParams({ q: term.trim(), country });
        try {
          const res = await fetch("/api/suggestions/" + kind + "/?" + params, {
            signal: controller.signal,
          });
          if (!res.ok) throw Error();
          const d = await res.json();
          if (!controller.signal.aborted) setData(d);
        } catch {
          if (!controller.signal.aborted)
            setData({ items: kind === "countries" ? {} : [], offline: true });
        }
      },
      kind === "countries" ? 0 : 350,
    );
    return () => {
      clearTimeout(timeout);
      controller.abort();
    };
  }, [kind, term, country]);
  return data;
}
export function Tokens({ kind, label, value, change, country, placeholder }) {
  const [input, write] = useState("");
  const { items, offline } = useOptions(kind, input, country);
  const options = unique([...(local[kind] || []), ...items]);
  const commit = (next) => change(unique(next.flatMap((v) => v.split(","))));
  return (
    <Autocomplete
      multiple
      freeSolo
      autoSelect
      filterSelectedOptions
      size="small"
      options={options}
      value={value}
      onChange={(_, next) => commit(next)}
      inputValue={input}
      onInputChange={(_, text, reason) => {
        if (reason === "input" && text.includes(",")) {
          commit([...value, text]);
          write("");
        } else write(text);
      }}
      renderInput={(params) => (
        <TextField
          {...params}
          label={label}
          placeholder={
            value.length ? "" : placeholder || "Type and press Enter"
          }
          helperText={
            offline
              ? "Suggestions unavailable. Type a value and press Enter."
              : undefined
          }
        />
      )}
    />
  );
}

const display = new Intl.DisplayNames(["en"], { type: "region" });
export function regionName(code) {
  return code === "*" ? "All countries" : display.of(code) || code;
}
export function Regions({ value, change }) {
  const { items, offline } = useOptions("countries", "");
  const codes = Object.keys(items).sort((a, b) =>
    regionName(a).localeCompare(regionName(b)),
  );
  const patch = (idx, entry) =>
    change(value.map((v, i) => (i === idx ? entry : v)));
  return (
    <section className="stack areas">
      <div>
        <h3>Where do you want to work?</h3>
        <p>
          Leave cities and areas empty for a whole country. Choose All countries
          for a global search.
        </p>
      </div>
      {value.map(({ country, cities, areas }, i) => (
        <div className="region" key={i}>
          <div className="grid">
            <Autocomplete
              size="small"
              disableClearable
              value={country}
              options={unique([
                ...(value.length === 1 ? ["*"] : []),
                country,
                ...codes.filter(
                  (code) => !value.some((v) => v.country === code),
                ),
              ])}
              getOptionLabel={regionName}
              filterOptions={(opts, st) =>
                opts.filter((c) =>
                  (
                    regionName(c) +
                    " " +
                    c +
                    " " +
                    (items[c] || "") +
                    " " +
                    ({ US: "USA", GB: "UK Britain", AE: "UAE" }[c] || "")
                  )
                    .toLowerCase()
                    .includes(st.inputValue.trim().toLowerCase()),
                )
              }
              onChange={(_, next) => {
                if (next !== country) patch(i, { country: next, cities: [] });
              }}
              renderInput={(params) => (
                <TextField {...params} label="Country or territory" />
              )}
            />
            {country !== "*" && (
              <Tokens
                key={country}
                kind="cities"
                label={"Cities in " + regionName(country)}
                country={country}
                value={cities || []}
                placeholder="Whole country"
                change={(next) => patch(i, { country, cities: next, areas })}
              />
            )}
          </div>
          {country !== "*" && (
            <div style={{ marginTop: 14 }}>
              <Tokens
                key={"areas-" + country}
                kind="areas"
                label="County, state or region (optional)"
                placeholder="Also include a named area"
                country={country}
                value={areas || []}
                change={(next) => patch(i, { country, cities, areas: next })}
              />
            </div>
          )}
          {value.length > 1 && (
            <Button
              color="inherit"
              onClick={() => change(value.filter((_, n) => n !== i))}
            >
              Remove {regionName(country)}
            </Button>
          )}
        </div>
      ))}
      {value.length < 25 && value[0].country !== "*" && (
        <Button
          disabled={!codes.length}
          onClick={() =>
            change([
              ...value,
              {
                country: codes.find(
                  (code) => !value.some((v) => v.country === code),
                ),
                cities: [],
              },
            ])
          }
        >
          + Add another country
        </Button>
      )}
      {offline && (
        <Alert severity="info">Using the built-in country list.</Alert>
      )}
    </section>
  );
}

export function Sources() {
  return (
    <small>
      Search suggestions use{" "}
      <a
        href="https://www.first.org/resources/countries/"
        target="_blank"
        rel="noreferrer"
      >
        FIRST
      </a>
      ,{" "}
      <a
        href="https://open-meteo.com/en/docs/geocoding-api"
        target="_blank"
        rel="noreferrer"
      >
        Open-Meteo / GeoNames
      </a>{" "}
      and{" "}
      <a href="https://esco.ec.europa.eu/" target="_blank" rel="noreferrer">
        European Commission ESCO
      </a>
      . Typed search terms are sent to the relevant directory. Résumé files stay
      on your device.
    </small>
  );
}
