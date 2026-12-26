"use client";

import { useState } from "react";
import { Loader2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { exportAccount } from "@/lib/account";
import { requestErrorMessage } from "@/lib/api";

function saveFile(filename: string, json: string) {
  const url = URL.createObjectURL(new Blob([json], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  // Safari reads the address after the click, so it cannot be released right away.
  setTimeout(() => URL.revokeObjectURL(url), 40_000);
}

export function ExportData() {
  const [exporting, setExporting] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(null);

  const onExport = async () => {
    setExporting(true);
    setResult(null);
    try {
      const { filename, json } = await exportAccount();
      saveFile(filename, json);
      setResult({ ok: true, message: `Your data is ready. Look for ${filename} in your downloads.` });
    } catch (error) {
      setResult({ ok: false, message: `Your data wasn't exported. ${requestErrorMessage(error)}` });
    } finally {
      setExporting(false);
    }
  };

  return (
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div className="min-w-0 flex-1 basis-[240px]">
        <p className="text-[14px] font-medium text-[var(--fg-primary)]">Export my data</p>
        <p className="mt-0.5 text-[13px] text-[var(--fg-secondary)]">
          Download your account details, documents list, quizzes, answers and progress as one JSON file.
        </p>
        {result && (
          <p
            role={result.ok ? "status" : "alert"}
            className={`mt-2 break-words text-[14px] ${result.ok ? "text-[var(--fg-primary)]" : "text-[var(--danger)]"}`}
          >
            {result.message}
          </p>
        )}
      </div>
      <Button variant="secondary" onClick={onExport} disabled={exporting}>
        {exporting ? (
          <>
            <Loader2 className="animate-spin" />
            Exporting
          </>
        ) : (
          "Export my data"
        )}
      </Button>
    </div>
  );
}
