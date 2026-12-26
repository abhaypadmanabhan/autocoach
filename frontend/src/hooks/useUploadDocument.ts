"use client";

import { useState, useCallback } from "react";
import { useSWRConfig } from "swr";
import { requestErrorMessage } from "@/lib/api";
import { analytics } from "@/lib/analytics";
import { fileProblem, uploadFile } from "@/lib/upload";
import type { Document } from "@/lib/types";

type UploadStage = "idle" | "uploading" | "registering" | "complete" | "error";

export function useUploadDocument() {
  const { mutate } = useSWRConfig();
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [progress, setProgress] = useState(0);
  const [stage, setStage] = useState<UploadStage>("idle");

  const uploadDocument = useCallback(
    async (file: File, consent: true): Promise<Document> => {
      setUploading(true);
      setError(null);
      setProgress(0);
      setStage("idle");

      try {
        const problem = fileProblem(file);
        if (problem) throw new Error(problem);

        setStage("uploading");
        setProgress(10);
        const document = await uploadFile(file, consent, () => {
          setProgress(60);
          setStage("registering");
        });

        setProgress(100);
        setStage("complete");

        // Invalidate documents list cache
        await mutate("/documents/");

        analytics.capture("document_uploaded", {
          document_id: document.id,
          file_type: document.file_type,
          file_size: document.file_size,
        });

        return document;
      } catch (err) {
        setStage("error");
        setError(requestErrorMessage(err));
        throw err;
      } finally {
        setUploading(false);
      }
    },
    [mutate]
  );

  return {
    uploadDocument,
    upload: uploadDocument, // backward compat
    uploading,
    error,
    progress,
    stage,
  };
}
