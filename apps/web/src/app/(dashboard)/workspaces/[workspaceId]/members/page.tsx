import type { Metadata } from "next";
import Link from "next/link";

import { ActionForm } from "@/components/action-form";
import { Badge, Card, formatDate, Input, Label, Mono, Select } from "@/components/ui";
import { api, expectOk } from "@/lib/api";
import { currentUser } from "@/lib/me";
import { cursor, MEMBER_ROLES } from "@/lib/validate";

import {
  addMember,
  changeMemberRole,
  removeMember,
  transferOwnership,
} from "../../actions";
import { workspace } from "../workspace";

export const metadata: Metadata = { title: "Members" };

function RoleOptions() {
  return MEMBER_ROLES.map((role) => (
    <option key={role} value={role}>
      {role}
    </option>
  ));
}

export default async function Members({
  params,
  searchParams,
}: {
  params: Promise<{ workspaceId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const current = await workspace((await params).workspaceId);
  const after = cursor((await searchParams).after);
  const [me, page] = await Promise.all([
    currentUser(),
    api().then(async (client) =>
      expectOk(
        await client.GET("/v1/workspaces/{workspace_id}/members", {
          params: { path: { workspace_id: current.id }, query: { limit: 100, after } },
        }),
      ),
    ),
  ]);
  const base = `/workspaces/${current.id}/members`;
  return (
    <div className="grid gap-6">
      <Card title="Members">
        <p className="mb-4 text-sm text-zinc-600">
          The server enforces every change. Owners and admins manage members; an
          admin cannot change the owner or another admin&apos;s access.
        </p>
        <table className="w-full text-left text-sm">
          <thead className="text-zinc-500">
            <tr>
              <th className="py-2 font-medium">User ID</th>
              <th className="py-2 font-medium">Role</th>
              <th className="py-2 font-medium">Since</th>
              <th className="py-2 font-medium">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-zinc-100">
            {page.items.map((member) => (
              <tr key={member.user_id} className="align-top">
                <td className="py-3">
                  <Mono>{member.user_id}</Mono>
                  {member.user_id === me.id ? <span className="ml-2"><Badge>you</Badge></span> : null}
                </td>
                <td className="py-3"><Badge>{member.role}</Badge></td>
                <td className="py-3 text-zinc-600">{formatDate(member.created_at)}</td>
                <td className="py-3">
                  {member.role === "owner" ? (
                    <span className="text-zinc-500">Transfer ownership below</span>
                  ) : (
                    <div className="flex flex-col gap-2">
                      <ActionForm action={changeMemberRole} submit="Change role" variant="secondary">
                        <input type="hidden" name="workspace_id" value={current.id} />
                        <input type="hidden" name="user_id" value={member.user_id} />
                        <Select name="role" defaultValue={member.role} aria-label="Role">
                          <RoleOptions />
                        </Select>
                      </ActionForm>
                      <ActionForm
                        action={removeMember}
                        submit={member.user_id === me.id ? "Leave" : "Remove"}
                        variant="danger"
                        confirm="Remove this member from the workspace?"
                      >
                        <input type="hidden" name="workspace_id" value={current.id} />
                        <input type="hidden" name="user_id" value={member.user_id} />
                      </ActionForm>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {after || page.next_cursor ? (
          <nav className="mt-4 flex gap-4 text-sm">
            {after ? <Link href={base} className="underline">First page</Link> : null}
            {page.next_cursor ? (
              <Link href={`${base}?after=${page.next_cursor}`} className="underline">Next page</Link>
            ) : null}
          </nav>
        ) : null}
      </Card>
      <Card title="Add a member">
        <p className="mb-3 text-sm text-zinc-600">
          Ask the person to sign in once and share the user ID shown in their header.
        </p>
        <ActionForm action={addMember} submit="Add member">
          <input type="hidden" name="workspace_id" value={current.id} />
          <Label>
            User ID
            <Input name="user_id" required className="w-80 font-mono" />
          </Label>
          <Label>
            Role
            <Select name="role" defaultValue="viewer">
              <RoleOptions />
            </Select>
          </Label>
        </ActionForm>
      </Card>
      <Card title="Transfer ownership">
        <p className="mb-3 text-sm text-zinc-600">
          Only the owner can transfer the workspace to an existing member, who
          becomes the owner. The previous owner becomes an admin.
        </p>
        <ActionForm
          action={transferOwnership}
          submit="Transfer"
          variant="danger"
          confirm="Transfer ownership of this workspace?"
        >
          <input type="hidden" name="workspace_id" value={current.id} />
          <Label>
            New owner&apos;s user ID
            <Input name="user_id" required className="w-80 font-mono" />
          </Label>
        </ActionForm>
      </Card>
    </div>
  );
}
