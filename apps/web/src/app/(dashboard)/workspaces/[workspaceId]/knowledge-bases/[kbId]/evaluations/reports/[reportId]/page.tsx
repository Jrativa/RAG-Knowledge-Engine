import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { Card, formatDate } from "@/components/ui";
import { api, expectOk } from "@/lib/api";
import { formatScore, metricNames, summarizeReport } from "@/lib/evaluation";

import { knowledgeBase } from "../../../knowledge-base";

export const metadata: Metadata = { title: "Evaluation report" };

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default async function Report({
  params,
}: {
  params: Promise<{ workspaceId: string; kbId: string; reportId: string }>;
}) {
  const { workspaceId, kbId, reportId } = await params;
  if (!UUID.test(reportId)) notFound();
  const kb = await knowledgeBase(workspaceId, kbId);
  const report = await expectOk(
    await (await api()).GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/evaluations/{report_id}", {
      params: { path: { workspace_id: kb.workspace_id, kb_id: kb.id, report_id: reportId } },
    }),
  );
  const experiments = summarizeReport(report.report);
  const names = metricNames(experiments);
  const base = `/workspaces/${kb.workspace_id}/knowledge-bases/${kb.id}/evaluations`;
  return (
    <div className="grid gap-6">
      <nav className="text-sm text-zinc-600">
        <Link href={base} className="hover:underline">Evaluations</Link> /{" "}
        <Link href={`${base}/datasets/${report.dataset_id}?version=${report.dataset_version}`} className="hover:underline">
          Dataset version {report.dataset_version}
        </Link>{" "}
        / <span className="font-medium text-zinc-900">Report</span>
      </nav>
      <Card title="Comparison">
        <p className="mb-4 text-xs text-zinc-500">
          Ran {formatDate(report.created_at)}. Means over successful cases; a dash means the
          metric did not apply or every case failed.{" "}
          <a href={`${base}/reports/${report.id}/export`} className="underline" download>
            Export JSON
          </a>
        </p>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="text-zinc-500">
              <tr>
                <th className="py-2 pr-4 font-medium">Configuration</th>
                {names.map((name) => (
                  <th key={name} className="py-2 pr-4 font-medium">{name}</th>
                ))}
                <th className="py-2 pr-4 font-medium">Failed</th>
                <th className="py-2 font-medium">Time</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100">
              {experiments.map((experiment) => (
                <tr key={experiment.name}>
                  <th scope="row" className="py-2 pr-4 font-medium">
                    {experiment.name}
                    <span className="block text-xs font-normal text-zinc-500">
                      {[experiment.kind, experiment.strategy, experiment.rankingMode, experiment.topK ? `top ${experiment.topK}` : null]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  </th>
                  {names.map((name) => (
                    <td key={name} className="py-2 pr-4 tabular-nums">{formatScore(experiment.metrics[name]?.mean)}</td>
                  ))}
                  <td className="py-2 pr-4">{experiment.failed}</td>
                  <td className="py-2 tabular-nums">
                    {experiment.elapsedMs === null ? "—" : `${Math.round(experiment.elapsedMs)} ms`}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
      {experiments.map((experiment) => (
        <Card key={experiment.name} title={`Cases: ${experiment.name}`}>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-zinc-500">
                <tr>
                  <th className="py-2 pr-4 font-medium">Case</th>
                  {names.map((name) => (
                    <th key={name} className="py-2 pr-4 font-medium">{name}</th>
                  ))}
                  <th className="py-2 font-medium">Error</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100">
                {experiment.cases.map((row) => (
                  <tr key={row.id}>
                    <td className="py-2 pr-4">{row.id}</td>
                    {names.map((name) => (
                      <td key={name} className="py-2 pr-4 tabular-nums">{formatScore(row.metrics[name])}</td>
                    ))}
                    <td className="py-2 text-red-700">{row.error ?? ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      ))}
    </div>
  );
}
