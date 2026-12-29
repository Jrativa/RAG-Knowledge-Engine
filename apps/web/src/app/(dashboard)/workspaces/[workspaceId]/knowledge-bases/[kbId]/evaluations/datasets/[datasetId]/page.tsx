import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { ActionForm } from "@/components/action-form";
import { Card, formatDate, Input, Label, Mono } from "@/components/ui";
import { api, expectOk } from "@/lib/api";
import { EXPERIMENT_PRESETS } from "@/lib/evaluation";
import { versionCursor } from "@/lib/validate";

import { publishDatasetVersion, runEvaluation } from "../../../../evaluation-actions";
import { knowledgeBase } from "../../../knowledge-base";
import { CorpusFields } from "../../corpus-fields";
import { datasets, readyDocuments, reports } from "../../data";

export const metadata: Metadata = { title: "Evaluation dataset" };

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default async function Dataset({
  params,
  searchParams,
}: {
  params: Promise<{ workspaceId: string; kbId: string; datasetId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { workspaceId, kbId, datasetId } = await params;
  if (!UUID.test(datasetId)) notFound();
  const kb = await knowledgeBase(workspaceId, kbId);
  const path = { workspace_id: kb.workspace_id, kb_id: kb.id };
  const [sets, runs, documents] = await Promise.all([datasets(path), reports(path), readyDocuments(path)]);
  const dataset = sets.find((set) => set.id === datasetId.toLowerCase());
  if (!dataset) notFound();
  const requested = versionCursor((await searchParams).version);
  const version = requested && requested <= dataset.latest_version ? requested : dataset.latest_version;
  const current = await expectOk(
    await (await api()).GET(
      "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/evaluation-datasets/{dataset_id}/versions/{version}",
      { params: { path: { ...path, dataset_id: dataset.id, version } } },
    ),
  );
  const filenames = new Map(documents.map((doc) => [doc.id, doc.filename]));
  const base = `/workspaces/${kb.workspace_id}/knowledge-bases/${kb.id}/evaluations`;
  const scope = (
    <>
      <input type="hidden" name="workspace_id" value={kb.workspace_id} />
      <input type="hidden" name="kb_id" value={kb.id} />
      <input type="hidden" name="dataset_id" value={dataset.id} />
    </>
  );
  return (
    <div className="grid gap-6">
      <nav className="text-sm text-zinc-600">
        <Link href={base} className="hover:underline">Evaluations</Link> /{" "}
        <span className="font-medium text-zinc-900">{dataset.name}</span>
      </nav>

      <Card title={`Version ${current.version}`}>
        <nav aria-label="Versions" className="mb-4 flex flex-wrap gap-2 text-sm">
          {Array.from({ length: dataset.latest_version }, (_, index) => index + 1).map((number) => (
            <Link
              key={number}
              href={`${base}/datasets/${dataset.id}?version=${number}`}
              aria-current={number === current.version ? "page" : undefined}
              className={number === current.version ? "font-semibold underline" : "hover:underline"}
            >
              v{number}
            </Link>
          ))}
        </nav>
        <p className="text-xs text-zinc-500">
          Published {formatDate(current.created_at)}. Digest <Mono>{current.digest.slice(0, 16)}</Mono>
        </p>
        <h3 className="mt-4 text-sm font-semibold">Corpus</h3>
        <ul className="mt-1 text-sm">
          {current.corpus.map((doc) => (
            <li key={doc.document_id}>
              {filenames.get(doc.document_id) ?? <Mono>{doc.document_id}</Mono>}{" "}
              <span className="text-xs text-zinc-500">indexing v{doc.indexing_version}</span>
            </li>
          ))}
        </ul>
        <h3 className="mt-4 text-sm font-semibold">Cases</h3>
        <ul className="mt-1 grid gap-2 text-sm">
          {current.cases.map((item) => (
            <li key={item.id}>
              <span className="font-medium">{item.id}</span>: {item.query}
              <span className="block text-xs text-zinc-500">
                {Object.keys(item.relevance ?? {}).length} graded documents
                {item.reference_answer ? " · reference answer" : ""}
                {item.expected_abstention ? " · expects abstention" : ""}
              </span>
            </li>
          ))}
        </ul>
      </Card>

      <Card title={`Run an evaluation on version ${current.version}`}>
        <ActionForm action={runEvaluation} submit="Run evaluation" pending="Queuing…" className="grid gap-4">
          {scope}
          <input type="hidden" name="dataset_version" value={current.version} />
          <fieldset>
            <legend className="mb-2 text-sm font-medium text-zinc-700">Configurations (1 to 4)</legend>
            <div className="grid gap-1 sm:grid-cols-2">
              {EXPERIMENT_PRESETS.map((preset) => (
                <label key={preset.key} className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    name="experiments"
                    value={preset.key}
                    defaultChecked={preset.key === "dense" || preset.key === "hybrid"}
                  />
                  {preset.label}
                </label>
              ))}
            </div>
          </fieldset>
          <Label className="w-32">
            Top k
            <Input name="top_k" type="number" required min={1} max={100} defaultValue={5} />
          </Label>
          <p className="text-xs text-zinc-500">
            Queues the run for the evaluation worker, which saves a report. A run allows up to 200
            case executions and 10 minutes.
          </p>
        </ActionForm>
      </Card>

      <Card title="Reports for this dataset">
        {runs.filter((run) => run.dataset_id === dataset.id).length === 0 ? (
          <p className="text-sm text-zinc-600">No reports yet.</p>
        ) : (
          <ul className="divide-y divide-zinc-100 text-sm">
            {runs
              .filter((run) => run.dataset_id === dataset.id)
              .sort((a, b) => b.created_at.localeCompare(a.created_at))
              .map((run) => (
                <li key={run.id} className="flex justify-between py-2">
                  <Link href={`${base}/reports/${run.id}`} className="hover:underline">
                    Version {run.dataset_version} report
                  </Link>
                  <span className="text-zinc-500">{formatDate(run.created_at)}</span>
                </li>
              ))}
          </ul>
        )}
      </Card>

      <Card title={`Publish version ${dataset.latest_version + 1}`}>
        <ActionForm
          action={publishDatasetVersion}
          submit="Publish version"
          pending="Publishing…"
          className="grid gap-4"
        >
          {scope}
          <input type="hidden" name="expected_version" value={dataset.latest_version} />
          <CorpusFields
            documents={documents}
            checked={current.corpus.map((doc) => doc.document_id)}
            cases={JSON.stringify(current.cases, null, 2)}
          />
        </ActionForm>
      </Card>
    </div>
  );
}
