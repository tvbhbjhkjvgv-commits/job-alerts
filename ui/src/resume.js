import parser from "../../docs/parse.js";
import catalog from "../../docs/data.js";
export async function extract(file) {
  if (!file || file.size > 8 * 1024 * 1024)
    throw Error("Select a PDF, DOCX or TXT up to 8 MB.");
  let text = "";
  if (/\.pdf$/i.test(file.name)) {
    const pdf = await import("pdfjs-dist/build/pdf.mjs");
    pdf.GlobalWorkerOptions.workerSrc = "/static/pdf.worker.mjs";
    const document = await pdf.getDocument({
      data: await file.arrayBuffer(),
      isEvalSupported: false,
    }).promise;
    try {
      if (document.numPages > 30)
        throw Error("Use a résumé of up to 30 pages.");
      for (let i = 1; i <= document.numPages; i++) {
        const page = await document.getPage(i);
        text +=
          (await page.getTextContent()).items
            .map((x) => (x.str || "") + (x.hasEOL ? "\n" : " "))
            .join("") + "\n";
      }
    } finally {
      await document.destroy();
    }
  } else if (/\.docx$/i.test(file.name)) {
    const mammoth = await import("mammoth/mammoth.browser.js");
    text = (
      await mammoth.default.extractRawText({
        arrayBuffer: await file.arrayBuffer(),
      })
    ).value;
  } else if (/\.txt$/i.test(file.name)) text = await file.text();
  else throw Error("Choose a PDF, DOCX or TXT file.");
  if (text.trim().length < 40)
    throw Error("No readable text. Enter your details manually.");
  return parser.extract(text, catalog, file.name, new Date());
}
