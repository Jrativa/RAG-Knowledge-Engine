import { notFound } from "next/navigation";

import { api, expectOk } from "@/lib/api";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Download a stored report with the signed-in user's own access. */
export async function GET(
  _request: Request,
  { params }: { params: Promise<{ workspaceId: string; kbId: string; reportId: string }> },
) {
  const { workspaceId, kbId, reportId } = await params;
  if (![workspaceId, kbId, reportId].every((id) => UUID.test(id))) {
    notFound();
  }
  const report = await expectOk(
    await (await api()).GET(
      "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/evaluations/{report_id}/export",
      { params: { path: { workspace_id: workspaceId, kb_id: kbId, report_id: reportId } } },
    ),
  );
  return new Response(JSON.stringify(report, null, 2), {
    headers: {
      "Content-Type": "application/json",
      "Content-Disposition": `attachment; filename="evaluation-${report.id}.json"`,
      "Cache-Control": "private, no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
}
