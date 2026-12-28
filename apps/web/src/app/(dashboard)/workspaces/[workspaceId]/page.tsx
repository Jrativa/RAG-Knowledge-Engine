import { ActionForm } from "@/components/action-form";
import { Card, formatDate, Input, Label, Mono } from "@/components/ui";

import { renameWorkspace } from "../actions";
import { workspace } from "./workspace";

export default async function WorkspaceOverview({
  params,
}: {
  params: Promise<{ workspaceId: string }>;
}) {
  const current = await workspace((await params).workspaceId);
  const rows: [string, React.ReactNode][] = [
    ["ID", <Mono key="id">{current.id}</Mono>],
    ["Type", current.type],
    ["Status", current.status],
    ["Owner", current.owner_user_id ? <Mono key="owner">{current.owner_user_id}</Mono> : "Integration"],
    ["Created", formatDate(current.created_at)],
    ["Updated", formatDate(current.updated_at)],
  ];
  return (
    <div className="grid gap-6">
      <Card title="Details">
        <dl className="grid grid-cols-[8rem_1fr] gap-y-2 text-sm">
          {rows.map(([label, value]) => (
            <div key={label} className="contents">
              <dt className="text-zinc-500">{label}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      </Card>
      <Card title="Rename">
        <ActionForm action={renameWorkspace} submit="Rename">
          <input type="hidden" name="workspace_id" value={current.id} />
          <Label>
            Name
            <Input name="name" required maxLength={120} defaultValue={current.name} />
          </Label>
        </ActionForm>
      </Card>
    </div>
  );
}
