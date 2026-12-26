import { apiFetch, ApiError } from "@/lib/api";
import { MAX_FILE_MB } from "@/lib/freePlan";
import type { Document } from "@/lib/types";

export interface UploadGrant {
  upload_id: string;
  bucket: string;
  file_path: string;
  signed_url: string;
  token: string;
  method: "PUT";
  headers: Record<string, string>;
  expires_in: number;
}

/** Why this file cannot be uploaded, or null when it can. */
export function fileProblem(file: Pick<File, "name" | "size">): string | null {
  if (!/\.(pdf|pptx)$/i.test(file.name)) return "Only PDF and PowerPoint (.pptx) files work here.";
  if (file.size === 0) return "This file is empty.";
  if (file.size > MAX_FILE_MB * 1024 * 1024) return `This file is over the ${MAX_FILE_MB} MB limit.`;
  return null;
}

/** The server has no record of this user agreeing to the consent screen. */
export function isConsentRequired(error: unknown): error is ApiError {
  return error instanceof ApiError && error.code === "consent_required";
}

/** Waits before the second and third try of a register that answered "try again". */
// A busy server answers each try after up to five seconds; this outlasts about a minute of it.
const REGISTER_RETRY_WAITS_MS = [1000, 2000, 4000, 8000, 8000];

/** A 503 from register means the stored file could not be checked yet; the upload is still usable. */
function canRegisterAgain(error: unknown): boolean {
  const body = error instanceof ApiError ? (error.details as { error?: unknown } | undefined) : undefined;
  return error instanceof ApiError && error.status === 503 && body?.error !== "spend_cap_reached";
}

/**
 * Ask the backend for a one-time upload link, send the file to it, then register the document.
 * `consent` can only be true: call this after the student has agreed on the consent screen.
 * `wait` is replaced in tests.
 */
export async function uploadFile(
  file: File,
  consent: true,
  onStored: () => void,
  wait: (ms: number) => Promise<void> = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
): Promise<Document> {
  const details = {
    filename: file.name,
    file_type: file.name.toLowerCase().endsWith(".pdf") ? "pdf" : "pptx",
    file_size: file.size,
  };
  const grant = await apiFetch<UploadGrant>("/documents/upload-url", {
    method: "POST",
    body: { ...details, consent },
  });

  const stored = await fetch(grant.signed_url, { method: grant.method, headers: grant.headers, body: file });
  if (!stored.ok) throw new Error("The file didn't upload. Please try again.");
  onStored();

  // The same upload id every time: the backend accepts each id once, so a retry cannot make a second document.
  for (let attempt = 0; ; attempt++) {
    try {
      return await apiFetch<Document>("/documents/register", {
        method: "POST",
        body: { upload_id: grant.upload_id, file_path: grant.file_path, ...details },
      });
    } catch (error) {
      if (attempt >= REGISTER_RETRY_WAITS_MS.length || !canRegisterAgain(error)) throw error;
      await wait(REGISTER_RETRY_WAITS_MS[attempt]);
    }
  }
}
