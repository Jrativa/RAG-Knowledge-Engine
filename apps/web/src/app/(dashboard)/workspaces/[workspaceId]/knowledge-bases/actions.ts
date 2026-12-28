"use server";

import { refresh } from "next/cache";
import { redirect } from "next/navigation";

import { api, formError, type FormState } from "@/lib/api";
import { guarded } from "@/lib/guarded";
import {
  descriptionField,
  idempotencyKey,
  indexingFields,
  integerField,
  nameField,
  retrievalFields,
  sourceFile,
  uuidField,
} from "@/lib/validate";

function scope(form: FormData) {
  return {
    workspace_id: uuidField(form, "workspace_id"),
    kb_id: uuidField(form, "kb_id"),
  };
}

function jobHref(form: FormData, jobId: string): string {
  const { workspace_id, kb_id } = scope(form);
  return `/workspaces/${workspace_id}/knowledge-bases/${kb_id}/jobs/${jobId}`;
}

export async function createKnowledgeBase(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  let created: string | undefined;
  const workspaceId = uuidField(form, "workspace_id");
  const state = await guarded(async () => {
    const result = await (await api()).POST(
      "/v1/workspaces/{workspace_id}/knowledge-bases",
      {
        params: { path: { workspace_id: workspaceId } },
        body: {
          name: nameField(form),
          description: descriptionField(form),
          indexing_config: indexingFields(form),
          retrieval_config: { top_k: integerField(form, "top_k", 1, 100) },
        },
      },
    );
    if (!result.data) {
      return formError(result);
    }
    created = result.data.id;
    return {};
  });
  if (created) {
    redirect(`/workspaces/${workspaceId}/knowledge-bases/${created}`);
  }
  return state;
}

export async function updateKnowledgeBase(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).PATCH(
      "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}",
      {
        params: { path: scope(form) },
        body: { name: nameField(form), description: descriptionField(form) },
      },
    );
    if (!result.data) {
      return formError(result);
    }
    refresh();
    return { ok: "Knowledge base updated." };
  });
}

export async function replaceRetrievalConfig(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).PUT(
      "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/retrieval-config",
      { params: { path: scope(form) }, body: retrievalFields(form) },
    );
    if (!result.data) {
      return formError(result);
    }
    refresh();
    return { ok: "Retrieval settings saved." };
  });
}

export async function publishIndexingProfile(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).PUT(
      "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/indexing-config",
      {
        params: { path: scope(form) },
        body: {
          ...indexingFields(form),
          expected_version: integerField(form, "expected_version", 1, 2147483647),
        },
      },
    );
    if (!result.data) {
      return formError(result);
    }
    refresh();
    return {
      ok: `Published version ${result.data.version}. Reindex documents to apply it.`,
    };
  });
}

export async function deleteKnowledgeBase(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  let deleted = false;
  const path = scope(form);
  const state = await guarded(async () => {
    const result = await (await api()).DELETE(
      "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}",
      { params: { path } },
    );
    if (!result.response.ok) {
      if (result.response.status === 409) {
        return { error: "Delete its documents first, then wait for cleanup to finish." };
      }
      return formError(result);
    }
    deleted = true;
    return {};
  });
  if (deleted) {
    redirect(`/workspaces/${path.workspace_id}/knowledge-bases`);
  }
  return state;
}

export async function uploadDocument(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  return guarded(async () => {
    const file = sourceFile(form);
    const result = await (await api()).POST(
      "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/documents",
      {
        params: {
          path: scope(form),
          header: { "Idempotency-Key": idempotencyKey(form) },
        },
        // The generated type names the part only; send the real file.
        body: { file: file.name },
        bodySerializer: () => {
          const body = new FormData();
          body.append("file", file, file.name);
          return body;
        },
      },
    );
    if (!result.data) {
      return formError(result);
    }
    refresh();
    return {
      ok: `Queued ${file.name} for indexing.`,
      link: { href: jobHref(form, result.data.job_id), label: "View job" },
    };
  });
}

export async function reindexDocument(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).POST(
      "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/documents/{document_id}/reindex",
      {
        params: {
          path: { ...scope(form), document_id: uuidField(form, "document_id") },
          header: { "Idempotency-Key": idempotencyKey(form) },
        },
      },
    );
    if (!result.data) {
      return formError(result);
    }
    refresh();
    return {
      ok: "Reindex queued.",
      link: { href: jobHref(form, result.data.job_id), label: "View job" },
    };
  });
}

export async function deleteDocument(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  return guarded(async () => {
    const result = await (await api()).DELETE(
      "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/documents/{document_id}",
      {
        params: {
          path: { ...scope(form), document_id: uuidField(form, "document_id") },
        },
      },
    );
    if (!result.response.ok) {
      return formError(result);
    }
    refresh();
    return { ok: "Document deleted." };
  });
}
