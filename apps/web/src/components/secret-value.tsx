"use client";

import { useState } from "react";

import { Button } from "@/components/ui";

/** Show a one-time secret with a copy button and a warning that it will not reappear. */
export function SecretValue({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="w-full rounded-md border border-amber-300 bg-amber-50 p-3 text-sm">
      <p className="font-medium text-amber-900">
        Copy this API key now. It is shown only once and cannot be retrieved later.
      </p>
      <div className="mt-2 flex items-center gap-2">
        <input
          readOnly
          aria-label="New API key"
          value={value}
          autoComplete="off"
          spellCheck={false}
          className="w-full rounded border border-amber-300 bg-white px-2 py-1 font-mono text-xs"
          onFocus={(event) => event.currentTarget.select()}
        />
        <Button
          type="button"
          variant="secondary"
          onClick={() => {
            void navigator.clipboard.writeText(value).then(() => setCopied(true));
          }}
        >
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
    </div>
  );
}
