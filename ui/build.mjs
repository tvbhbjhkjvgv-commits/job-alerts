import { build } from "esbuild";
import { copyFile, mkdir } from "node:fs/promises";
await mkdir("../assets", { recursive: true });
await build({
  entryPoints: { app: "src/app.jsx" },
  bundle: true,
  splitting: true,
  format: "esm",
  outdir: "../assets",
  minify: true,
  define: { "process.env.NODE_ENV": '"production"' },
  target: "es2022",
});
await copyFile(
  "node_modules/pdfjs-dist/build/pdf.worker.min.mjs",
  "../assets/pdf.worker.mjs",
);
