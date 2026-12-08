// @ts-check
// Shared with the backend storage3 contract test. iOS uses the same literal vectors.
/** @param {string} filename @returns {string} */
export function storageFilename(filename) {
  const dot = filename.lastIndexOf(".");
  const extension = filename.slice(dot);
  if (!/^\.(pdf|pptx)$/i.test(extension)) {
    throw new Error("Invalid file type. Only .pdf, .pptx files are allowed.");
  }
  const stem = filename.slice(0, dot).normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^A-Za-z0-9!.*'() &$=@;:+,-]+/g, "-")
    .replace(/^[. -]+|[. -]+$/g, "");
  return `${stem || "document"}${extension}`;
}
