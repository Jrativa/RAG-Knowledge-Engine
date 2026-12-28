"use client";

import { useActionState, useState } from "react";

import { Button, Input, Label, Select } from "@/components/ui";

import { compareRetrieval, type SearchRun } from "../../search-actions";

type Defaults = { top_k: number; strategy: string; ranking_mode: string; query_rewrite: string };

function SettingsFields({ prefix, defaults }: { prefix: string; defaults: Defaults }) {
  return (
    <div className="grid gap-3 sm:grid-cols-4">
      <Label>
        Strategy
        <Select name={`${prefix}strategy`} defaultValue={defaults.strategy}>
          <option value="dense">Dense</option>
          <option value="lexical">Lexical</option>
          <option value="hybrid">Hybrid</option>
        </Select>
      </Label>
      <Label>
        Ranking
        <Select name={`${prefix}ranking_mode`} defaultValue={defaults.ranking_mode}>
          <option value="dense">Strategy order</option>
          <option value="reranked">Rerank</option>
        </Select>
      </Label>
      <Label>
        Rewrite
        <Select name={`${prefix}query_rewrite`} defaultValue={defaults.query_rewrite}>
          <option value="none">None</option>
          <option value="ollama">Configured rewriter</option>
        </Select>
      </Label>
      <Label>
        Top k
        <Input name={`${prefix}top_k`} type="number" min={1} max={100} required defaultValue={defaults.top_k} />
      </Label>
    </div>
  );
}

function Results({ run }: { run: SearchRun }) {
  return (
    <section aria-label={`Results ${run.label}`} className="min-w-0 rounded-lg border border-zinc-200 bg-white p-4">
      <h3 className="font-semibold">
        {run.label}: <span className="font-normal text-zinc-600">{run.settings}</span>
      </h3>
      {run.error ? (
        <p role="alert" className="mt-2 text-sm text-red-700">
          {run.error}
        </p>
      ) : (
        <>
          <p className="mt-1 text-xs text-zinc-500">
            {run.hits.length} results from {run.candidates} candidates
          </p>
          {run.hits.length === 0 ? (
            <p className="mt-3 text-sm text-zinc-600">No matching chunks.</p>
          ) : (
            <ol className="mt-3 grid gap-3">
              {run.hits.map((hit, index) => (
                <li key={hit.citation} className="rounded border border-zinc-100 p-3 text-sm">
                  <p className="font-medium">
                    {index + 1}. {hit.filename}{" "}
                    <span className="font-normal text-zinc-500">chunk {hit.ordinal}</span>
                  </p>
                  <p className="mt-1 text-xs text-zinc-500">
                    {hit.scores.map((score) => `${score.label} ${score.value.toFixed(3)}`).join(" · ")}
                  </p>
                  {/* Retrieved text is untrusted data: rendered as plain text only. */}
                  <p className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words text-zinc-800">
                    {hit.content}
                  </p>
                </li>
              ))}
            </ol>
          )}
        </>
      )}
    </section>
  );
}

/** Run one query with one or two retrieval settings and show the results side by side. */
export function SearchComparison({
  workspaceId,
  kbId,
  defaults,
}: {
  workspaceId: string;
  kbId: string;
  defaults: Defaults;
}) {
  const [state, action, pending] = useActionState(compareRetrieval, {});
  const [compare, setCompare] = useState(true);
  const alternative: Defaults = {
    ...defaults,
    strategy: defaults.strategy === "hybrid" ? "dense" : "hybrid",
  };
  return (
    <div className="grid gap-6">
      <form action={action} className="grid gap-4 rounded-lg border border-zinc-200 bg-white p-5 shadow-sm">
        <input type="hidden" name="workspace_id" value={workspaceId} />
        <input type="hidden" name="kb_id" value={kbId} />
        <Label>
          Query
          <Input name="query" required maxLength={1000} />
        </Label>
        <fieldset className="grid gap-2">
          <legend className="text-sm font-medium">Settings A (defaults from the knowledge base)</legend>
          <SettingsFields prefix="a_" defaults={defaults} />
        </fieldset>
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            name="compare"
            checked={compare}
            onChange={(event) => setCompare(event.target.checked)}
          />
          Compare with settings B
        </label>
        {compare ? (
          <fieldset className="grid gap-2">
            <legend className="text-sm font-medium">Settings B</legend>
            <SettingsFields prefix="b_" defaults={alternative} />
          </fieldset>
        ) : null}
        <div>
          <Button type="submit" disabled={pending}>
            {pending ? "Searching…" : "Search"}
          </Button>
        </div>
        {state.error ? (
          <p role="alert" className="text-sm text-red-700">
            {state.error}
          </p>
        ) : null}
      </form>
      {state.runs ? (
        <div className={`grid gap-4 ${state.runs.length > 1 ? "lg:grid-cols-2" : ""}`}>
          {state.runs.map((run) => (
            <Results key={run.label} run={run} />
          ))}
        </div>
      ) : null}
    </div>
  );
}
