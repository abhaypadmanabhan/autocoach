"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import {
  CheckCircle2,
  CloudUpload,
  FileText,
  Loader2,
  AlertTriangle,
} from "lucide-react";

import { useUploadDocument } from "@/hooks/useUploadDocument";
import { usePollDocumentStatus } from "@/hooks/useDocuments";
import { createBrowserClient } from "@/lib/supabase/client";
import { analytics } from "@/lib/analytics";
import { MAX_FILE_MB } from "@/lib/freePlan";
import { fileProblem, isConsentRequired } from "@/lib/upload";
import { hasUploadConsent, setUploadConsent } from "@/lib/uploadConsent";
import { cn } from "@/lib/utils";

import { AppShell, PageContainer, Section } from "@/components/layout/AppShell";
import { ConsentScreen } from "@/components/upload/ConsentScreen";
import { Button } from "@/components/ui/button";
import { CornerCrosshair } from "@/components/primitives-acx/CornerCrosshair";

export default function UploadPage() {
  const router = useRouter();
  const [isDragging, setIsDragging] = useState(false);
  const [pickedFile, setPickedFile] = useState<File | null>(null);
  const [documentId, setDocumentId] = useState<string | null>(null);
  const [userId, setUserId] = useState<string | null>(null);
  // The file waiting for an answer on the consent screen, and why the server asked again.
  const [consentFor, setConsentFor] = useState<{ file: File; reason: string | null } | null>(null);
  const { upload, uploading, progress, stage, error: uploadError } = useUploadDocument();
  const { document } = usePollDocumentStatus(documentId);
  const conceptsTrackedRef = useRef(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const zoneRef = useRef<HTMLDivElement>(null);
  const browseRef = useRef<HTMLButtonElement>(null);
  const restoreFocusRef = useRef(false);

  // Auth guard
  useEffect(() => {
    const supabase = createBrowserClient();
    supabase.auth.getSession().then(({ data: { session } }) => {
      if (!session) router.replace("/login");
      else setUserId(session.user.id);
    });
  }, [router]);

  // The control that had focus is gone after the consent screen or a reset: move on to the upload control.
  useEffect(() => {
    if (consentFor || !restoreFocusRef.current) return;
    restoreFocusRef.current = false;
    (browseRef.current ?? zoneRef.current)?.focus();
  }, [consentFor, pickedFile]);

  // Track concepts extracted + redirect on ready
  useEffect(() => {
    if (
      document?.status === "ready" &&
      documentId &&
      document.concept_count != null &&
      !conceptsTrackedRef.current
    ) {
      conceptsTrackedRef.current = true;
      analytics.capture("concepts_extracted", {
        document_id: documentId,
        concept_count: document.concept_count,
      });
      const t = setTimeout(() => router.push(`/dashboard/${documentId}`), 1200);
      return () => clearTimeout(t);
    }
  }, [document?.status, document?.concept_count, documentId, router]);

  const startUpload = useCallback(
    async (file: File) => {
      setPickedFile(file);
      try {
        const result = await upload(file, true);
        setDocumentId(result.id);
      } catch (err) {
        // Everything else is surfaced via uploadError state.
        if (isConsentRequired(err)) {
          setUploadConsent(userId, false);
          setPickedFile(null);
          setConsentFor({ file, reason: err.message });
        }
      }
    },
    [upload, userId],
  );

  const handleUpload = useCallback(
    async (file: File) => {
      if (fileProblem(file) === null && !hasUploadConsent(userId)) {
        setConsentFor({ file, reason: null });
        return;
      }
      await startUpload(file);
    },
    [startUpload, userId],
  );

  const onAgree = () => {
    if (!consentFor) return;
    setUploadConsent(userId, true);
    restoreFocusRef.current = true;
    setConsentFor(null);
    void startUpload(consentFor.file);
  };
  const onDecline = () => {
    restoreFocusRef.current = true;
    setConsentFor(null);
  };

  const handleReset = useCallback(() => {
    restoreFocusRef.current = true;
    setPickedFile(null);
    setDocumentId(null);
    conceptsTrackedRef.current = false;
  }, []);

  const onDragOver = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(true);
  }, []);
  const onDragLeave = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
  }, []);
  const onDrop = useCallback(
    async (e: React.DragEvent) => {
      e.preventDefault();
      setIsDragging(false);
      const files = e.dataTransfer.files;
      if (files.length > 0) await handleUpload(files[0]);
    },
    [handleUpload],
  );

  const onPick = useCallback(
    async (e: React.ChangeEvent<HTMLInputElement>) => {
      const f = e.target.files?.[0];
      e.target.value = ""; // Picking the same file again must count as a new choice.
      if (f) await handleUpload(f);
    },
    [handleUpload],
  );

  const docStatus = document?.status;
  const isProcessing = uploading || (pickedFile && !docStatus) || docStatus === "pending" || docStatus === "processing";
  const isReady = docStatus === "ready";
  const isFailed = docStatus === "failed" || Boolean(uploadError);
  const canRetry = Boolean(uploadError) && pickedFile !== null && fileProblem(pickedFile) === null;

  if (consentFor) {
    return (
      <AppShell title="Upload" eyebrow="Workspace" showBack backHref="/dashboard">
        <PageContainer size="md">
          <ConsentScreen
            file={consentFor.file}
            reason={consentFor.reason}
            onAgree={onAgree}
            onBack={onDecline}
          />
        </PageContainer>
      </AppShell>
    );
  }

  return (
    <AppShell title="Upload" eyebrow="Workspace" showBack backHref="/dashboard">
      <PageContainer size="md">
        <Section className="mt-2">
          <h1 className="font-display uppercase text-[36px] font-medium tracking-[-0.02em] text-[var(--fg-primary)]">
            What do you want to study?
          </h1>
          <p className="mt-2 text-[15px] text-[var(--fg-secondary)]">
            Drop a PDF or PowerPoint and we&apos;ll extract concepts and generate adaptive quizzes.
          </p>
        </Section>

        <Section>
          <div
            ref={zoneRef}
            role="group"
            aria-label="Upload a document"
            tabIndex={-1}
            onDragOver={onDragOver}
            onDragLeave={onDragLeave}
            onDrop={onDrop}
            onClick={() => !pickedFile && inputRef.current?.click()}
            className={cn(
              "relative isolate min-h-[420px] p-8",
              "border bg-[var(--bg-base)]",
              "transition-[border-color,background-color] duration-[240ms]",
              "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ink)]",
              !pickedFile && "cursor-pointer",
              isDragging
                ? "border-[var(--accent)] bg-[var(--accent-fade)]"
                : "border-dashed border-[var(--ink)]",
            )}
          >
            <CornerCrosshair corner="tl" />
            <CornerCrosshair corner="tr" />
            <CornerCrosshair corner="bl" />
            <CornerCrosshair corner="br" />

            <input
              ref={inputRef}
              type="file"
              accept=".pdf,.pptx"
              className="hidden"
              onChange={onPick}
            />

            <div className="flex flex-col items-center justify-center text-center min-h-[360px]">
              {!pickedFile && (
                <>
                  <div
                    className={cn(
                      "grid place-items-center h-16 w-16 mb-5",
                      "border bg-[var(--bg-elev)]",
                      isDragging
                        ? "border-[var(--accent)] text-[var(--accent)]"
                        : "border-[var(--line-default)] text-[var(--fg-secondary)]",
                    )}
                  >
                    <CloudUpload className="h-7 w-7" />
                  </div>
                  <h3 className="text-[18px] font-medium text-[var(--fg-primary)] mb-1.5">
                    {isDragging ? "Drop file to upload" : "Drag & drop your file"}
                  </h3>
                  <p className="text-[13px] text-[var(--fg-tertiary)]">
                    or{" "}
                    {/* The click bubbles to the drop zone, which opens the picker once. */}
                    <button
                      ref={browseRef}
                      type="button"
                      aria-label="Click to browse for a PDF or PowerPoint file"
                      className="text-[var(--accent-text)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ink)]"
                    >
                      click to browse
                    </button>
                  </p>
                  <p className="mt-6 inline-flex items-center gap-1.5 text-[14px] text-[var(--fg-secondary)]">
                    <FileText className="h-3.5 w-3.5" />
                    PDF or PPTX, up to {MAX_FILE_MB} MB
                  </p>
                </>
              )}

              {pickedFile && isProcessing && !isReady && !isFailed && (
                <ProcessingOrb
                  filename={pickedFile.name}
                  bytes={pickedFile.size}
                  progress={progress}
                  stage={stage}
                  status={docStatus}
                />
              )}

              {pickedFile && isReady && (
                <>
                  <div className="grid place-items-center h-16 w-16 mb-5 border border-[var(--ink)] bg-[var(--bg-elev)]">
                    <CheckCircle2 className="h-7 w-7 text-[var(--accent-text)]" />
                  </div>
                  <h3 className="text-[18px] font-medium text-[var(--fg-primary)] mb-1.5">
                    {pickedFile.name}
                  </h3>
                  <p className="inline-flex items-center gap-1.5 font-mono text-[11px] uppercase tracking-[0.06em] text-[var(--accent-text)]">
                    <span className="h-1.5 w-1.5 rounded-full bg-[var(--accent)]" aria-hidden />
                    Ready
                  </p>
                  <p className="mt-2 text-[12px] text-[var(--fg-tertiary)]">
                    Redirecting to your document…
                  </p>
                </>
              )}

              {pickedFile && isFailed && (
                <>
                  <div className="grid place-items-center h-16 w-16 mb-5 border border-[var(--danger)] bg-[var(--bg-elev)]">
                    <AlertTriangle className="h-7 w-7 text-[var(--danger)]" />
                  </div>
                  <h3 className="text-[18px] font-medium text-[var(--fg-primary)] mb-1.5">
                    {pickedFile.name}
                  </h3>
                  <p role="alert" className="max-w-[44ch] text-[15px] text-[var(--danger)]">
                    {uploadError ?? document?.error_message ?? "Processing failed"}
                  </p>
                  <div className="mt-5 flex flex-wrap justify-center gap-3">
                    {canRetry && (
                      <Button
                        onClick={() => {
                          zoneRef.current?.focus();
                          void handleUpload(pickedFile);
                        }}
                      >
                        Try again
                      </Button>
                    )}
                    <Button variant="secondary" onClick={handleReset}>
                      Try another file
                    </Button>
                  </div>
                </>
              )}
            </div>
          </div>
        </Section>

        <Section>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-6">
            {[
              { label: "Clear text", desc: "Selectable PDFs work best" },
              { label: "Slides supported", desc: "PowerPoint .pptx files" },
              { label: "Fast extraction", desc: "Concepts ready in seconds" },
            ].map((tip) => (
              <div key={tip.label} className="space-y-1">
                <p className="font-mono text-[10.5px] uppercase tracking-[0.1em] text-[var(--fg-tertiary)]">
                  {tip.label}
                </p>
                <p className="text-[13px] text-[var(--fg-secondary)]">{tip.desc}</p>
              </div>
            ))}
          </div>
        </Section>
      </PageContainer>
    </AppShell>
  );
}

function ProcessingOrb({
  filename,
  bytes,
  progress,
  stage,
  status,
}: {
  filename: string;
  bytes: number;
  progress: number;
  stage?: string;
  status?: string;
}) {
  const message =
    status === "processing"
      ? "Analyzing your document"
      : status === "pending"
        ? "Queued for processing"
        : stage === "uploading"
          ? "Uploading to storage"
          : stage === "registering"
            ? "Registering document"
            : "Preparing";

  const pct = status === "processing" ? Math.max(60, progress) : progress;

  return (
    <>
      <div className="relative grid place-items-center h-24 w-24 mb-6">
        <span className="absolute inset-0 rounded-full border border-[var(--line-default)] ring-spin" />
        <span
          className="absolute inset-2 rounded-full border border-[var(--line-default)] ring-spin"
          style={{ animationDuration: "10s", animationDirection: "reverse" }}
        />
        <span
          className="absolute inset-4 rounded-full border border-[var(--accent-line)] ring-spin"
          style={{ animationDuration: "16s" }}
        />
        <Loader2 className="h-5 w-5 text-[var(--fg-secondary)] animate-spin" />
      </div>
      <h3 className="text-[16px] font-medium text-[var(--fg-primary)] mb-1.5 max-w-[440px] truncate">
        {filename}
      </h3>
      <p className="font-mono text-[11px] tabular-nums text-[var(--fg-tertiary)] mb-4">
        {(bytes / 1024 / 1024).toFixed(2)} MB
      </p>
      <p className="font-mono text-[11px] uppercase tracking-[0.06em] text-[var(--fg-secondary)] mb-3">{message}…</p>
      <div className="w-60 h-[8px] border border-[var(--ink)] bg-transparent overflow-hidden">
        <div
          className="h-full bg-[var(--accent)] transition-[width] duration-[240ms]"
          style={{ width: `${Math.min(100, pct)}%` }}
        />
      </div>
      <p className="mt-1.5 font-mono text-[11px] tabular-nums text-[var(--fg-tertiary)]">
        {Math.round(pct)}%
      </p>
    </>
  );
}
