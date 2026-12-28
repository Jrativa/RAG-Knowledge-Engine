"use server";

import { refresh } from "next/cache";
import { redirect } from "next/navigation";

import { api, formError, type FormState } from "@/lib/api";
import { guarded } from "@/lib/guarded";
import {
  choiceField,
  descriptionField,
  integerField,
  nameField,
  SERVICE_ACCOUNT_STATUSES,
  scopesField,
  uuidField,
} from "@/lib/validate";

function account(form: FormData) {
  return {
    workspace_id: uuidField(form, "workspace_id"),
    service_account_id: uuidField(form, "service_account_id"),
  };
}

export async function createServiceAccount(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  let created: string | undefined;
  const workspaceId = uuidField(form, "workspace_id");
  const state = await guarded(async () => {
    const result = await (await api()).POST("/v1/workspaces/{workspace_id}/service-accounts", {
      params: { path: { workspace_id: workspaceId } },
      body: {
        name: nameField(form),
        description: descriptionField(form),
        allowed_scopes: scopesField(form, "allowed_scopes"),
      },
    });
    if (!result.data) {
      return formError(result);
    }
    created = result.data.id;
    return {};
  });
  if (created) {
    redirect(`/workspaces/${workspaceId}/service-accounts/${created}`);
  }
  return state;
}

export async function updateServiceAccount(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).PATCH(
      "/v1/workspaces/{workspace_id}/service-accounts/{service_account_id}",
      {
        params: { path: account(form) },
        body: {
          name: nameField(form),
          description: descriptionField(form),
          status: choiceField(form, "status", SERVICE_ACCOUNT_STATUSES),
          allowed_scopes: scopesField(form, "allowed_scopes"),
        },
      },
    );
    if (!result.data) {
      return formError(result);
    }
    refresh();
    return { ok: "Service account saved." };
  });
}

export async function issueKey(_state: FormState, form: FormData): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).POST(
      "/v1/workspaces/{workspace_id}/service-accounts/{service_account_id}/api-keys",
      {
        params: { path: account(form) },
        body: {
          scopes: scopesField(form, "scopes", 1),
          expires_in_days: integerField(form, "expires_in_days", 1, 90),
        },
      },
    );
    if (!result.data) {
      if (result.response.status === 409) {
        return { error: "Reactivate the account before issuing keys." };
      }
      return formError(result);
    }
    refresh();
    // The bearer value is returned once, to this response only. Never log it.
    return { ok: "Key issued.", secret: result.data.api_key };
  });
}

export async function revokeKey(_state: FormState, form: FormData): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).DELETE(
      "/v1/workspaces/{workspace_id}/service-accounts/{service_account_id}/api-keys/{key_id}",
      { params: { path: { ...account(form), key_id: uuidField(form, "key_id") } } },
    );
    if (!result.response.ok) {
      return formError(result);
    }
    refresh();
    return { ok: "Key revoked." };
  });
}
