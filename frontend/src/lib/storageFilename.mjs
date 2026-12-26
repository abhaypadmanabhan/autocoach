// @ts-check
// The web app no longer names stored files: the backend chooses the path. Kept because the
// backend storage3 contract test (backend/tests/test_storage_filename_contract.py) runs it.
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
