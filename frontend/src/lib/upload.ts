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

/**
 * Ask the backend for a one-time upload link, send the file to it, then register the document.
 * `consent` can only be true: call this after the student has agreed on the consent screen.
 */
export async function uploadFile(file: File, consent: true, onStored: () => void): Promise<Document> {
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

  return apiFetch<Document>("/documents/register", {
    method: "POST",
    body: { upload_id: grant.upload_id, file_path: grant.file_path, ...details },
  });
}
