"use server";

import { refresh } from "next/cache";
import { redirect } from "next/navigation";

import { api, formError, type FormState } from "@/lib/api";
import { guarded } from "@/lib/guarded";
import {
  memberRoleField,
  nameField,
  uuidField,
  workspaceTypeField,
} from "@/lib/validate";

export async function createWorkspace(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  let created: string | undefined;
  const state = await guarded(async () => {
    const result = await (await api()).POST("/v1/workspaces", {
      body: { name: nameField(form), type: workspaceTypeField(form) },
    });
    if (!result.data) {
      return formError(result);
    }
    created = result.data.id;
    return {};
  });
  if (created) {
    redirect(`/workspaces/${created}`);
  }
  return state;
}

export async function renameWorkspace(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).PATCH("/v1/workspaces/{workspace_id}", {
      params: { path: { workspace_id: uuidField(form, "workspace_id") } },
      body: { name: nameField(form) },
    });
    if (!result.data) {
      return formError(result);
    }
    refresh();
    return { ok: "Workspace renamed." };
  });
}

export async function addMember(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).POST(
      "/v1/workspaces/{workspace_id}/members",
      {
        params: { path: { workspace_id: uuidField(form, "workspace_id") } },
        body: { user_id: uuidField(form, "user_id"), role: memberRoleField(form) },
      },
    );
    if (!result.data) {
      return formError(result);
    }
    refresh();
    return { ok: "Member added." };
  });
}

export async function changeMemberRole(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).PATCH(
      "/v1/workspaces/{workspace_id}/members/{user_id}",
      {
        params: {
          path: {
            workspace_id: uuidField(form, "workspace_id"),
            user_id: uuidField(form, "user_id"),
          },
        },
        body: { role: memberRoleField(form) },
      },
    );
    if (!result.data) {
      return formError(result);
    }
    refresh();
    return { ok: "Role updated." };
  });
}

export async function removeMember(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).DELETE(
      "/v1/workspaces/{workspace_id}/members/{user_id}",
      {
        params: {
          path: {
            workspace_id: uuidField(form, "workspace_id"),
            user_id: uuidField(form, "user_id"),
          },
        },
      },
    );
    if (!result.response.ok) {
      return formError(result);
    }
    refresh();
    return { ok: "Member removed." };
  });
}

export async function transferOwnership(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).POST(
      "/v1/workspaces/{workspace_id}/transfer-ownership",
      {
        params: { path: { workspace_id: uuidField(form, "workspace_id") } },
        body: { user_id: uuidField(form, "user_id") },
      },
    );
    if (!result.response.ok) {
      return formError(result);
    }
    refresh();
    return { ok: "Ownership transferred." };
  });
}
