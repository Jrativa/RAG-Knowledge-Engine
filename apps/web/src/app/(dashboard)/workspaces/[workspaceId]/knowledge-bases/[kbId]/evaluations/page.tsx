import type { Metadata } from "next";
import Link from "next/link";

import { ActionForm } from "@/components/action-form";
import { Card, formatDate, Input, Label } from "@/components/ui";
import { exampleCases } from "@/lib/evaluation";

import { createDataset } from "../../evaluation-actions";
import { knowledgeBase } from "../knowledge-base";
import { CorpusFields } from "./corpus-fields";
import { datasets, readyDocuments, reports } from "./data";

export const metadata: Metadata = { title: "Evaluations" };

export default async function Evaluations({
  params,
}: {
  params: Promise<{ workspaceId: string; kbId: string }>;
}) {
  const { workspaceId, kbId } = await params;
  const kb = await knowledgeBase(workspaceId, kbId);
  const path = { workspace_id: kb.workspace_id, kb_id: kb.id };
  const [sets, runs, documents] = await Promise.all([
    datasets(path),
    reports(path),
    readyDocuments(path),
  ]);
  const names = new Map(sets.map((set) => [set.id, set.name]));
  const base = `/workspaces/${kb.workspace_id}/knowledge-bases/${kb.id}/evaluations`;
  return (
    <div className="grid gap-6">
      <Card title="Datasets">
        {sets.length === 0 ? (
          <p className="text-sm text-zinc-600">No evaluation datasets yet.</p>
        ) : (
          <ul className="divide-y divide-zinc-100">
            {sets.map((set) => (
              <li key={set.id} className="flex items-center justify-between py-2 text-sm">
                <Link href={`${base}/datasets/${set.id}?version=${set.latest_version}`} className="font-medium hover:underline">
                  {set.name}
                </Link>
                <span className="text-zinc-500">version {set.latest_version}</span>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card title="Reports">
        {runs.length === 0 ? (
          <p className="text-sm text-zinc-600">No evaluations have run yet.</p>
        ) : (
          <ul className="divide-y divide-zinc-100">
            {[...runs].sort((a, b) => b.created_at.localeCompare(a.created_at)).map((run) => (
              <li key={run.id} className="flex items-center justify-between py-2 text-sm">
                <Link href={`${base}/reports/${run.id}`} className="font-medium hover:underline">
                  {names.get(run.dataset_id) ?? "Dataset"} v{run.dataset_version}
                </Link>
                <span className="text-zinc-500">{formatDate(run.created_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card title="Create a dataset">
        <ActionForm action={createDataset} submit="Create dataset" pending="Creating…" className="grid gap-4">
          <input type="hidden" name="workspace_id" value={kb.workspace_id} />
          <input type="hidden" name="kb_id" value={kb.id} />
          <Label>
            Name
            <Input name="name" required maxLength={120} />
          </Label>
          <CorpusFields
            documents={documents}
            checked={documents.map((doc) => doc.id)}
            cases={exampleCases(documents[0]?.id)}
          />
        </ActionForm>
      </Card>
    </div>
  );
}
