"use server";

import { refresh } from "next/cache";
import { redirect } from "next/navigation";

import { api, formError, type FormState } from "@/lib/api";
import { EXPERIMENT_PRESETS, parseCases } from "@/lib/evaluation";
import { guarded } from "@/lib/guarded";
import { integerField, InvalidInput, nameField, uuidField } from "@/lib/validate";

function scope(form: FormData) {
  return {
    workspace_id: uuidField(form, "workspace_id"),
    kb_id: uuidField(form, "kb_id"),
  };
}

function base(form: FormData): string {
  const { workspace_id, kb_id } = scope(form);
  return `/workspaces/${workspace_id}/knowledge-bases/${kb_id}/evaluations`;
}

function corpus(form: FormData): string[] {
  const ids = form.getAll("document_ids");
  if (ids.length < 1 || ids.length > 100) {
    throw new InvalidInput("Choose 1 to 100 ready documents");
  }
  return ids.map((_, index) => {
    const single = new FormData();
    single.set("id", String(ids[index]));
    return uuidField(single, "id");
  });
}

function cases(form: FormData) {
  const value = form.get("cases");
  if (typeof value !== "string") {
    throw new InvalidInput("Enter the cases as JSON");
  }
  return parseCases(value);
}

export async function createDataset(_state: FormState, form: FormData): Promise<FormState> {
  let target: string | undefined;
  const state = await guarded(async () => {
    const result = await (await api()).POST(
      "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/evaluation-datasets",
      {
        params: { path: scope(form) },
        body: { name: nameField(form), document_ids: corpus(form), cases: cases(form) },
      },
    );
    if (!result.data) {
      return formError(result);
    }
    target = `${base(form)}/datasets/${result.data.dataset_id}`;
    return {};
  });
  if (target) {
    redirect(target);
  }
  return state;
}

export async function publishDatasetVersion(
  _state: FormState,
  form: FormData,
): Promise<FormState> {
  let target: string | undefined;
  const state = await guarded(async () => {
    const datasetId = uuidField(form, "dataset_id");
    const result = await (await api()).POST(
      "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/evaluation-datasets/{dataset_id}/versions",
      {
        params: { path: { ...scope(form), dataset_id: datasetId } },
        body: {
          document_ids: corpus(form),
          cases: cases(form),
          expected_version: integerField(form, "expected_version", 1, 2147483647),
        },
      },
    );
    if (!result.data) {
      return formError(result);
    }
    target = `${base(form)}/datasets/${datasetId}?version=${result.data.version}`;
    return {};
  });
  if (target) {
    redirect(target);
  }
  return state;
}

export async function runEvaluation(_state: FormState, form: FormData): Promise<FormState> {
  let target: string | undefined;
  const state = await guarded(async () => {
    const chosen = form.getAll("experiments");
    const presets = EXPERIMENT_PRESETS.filter((preset) => chosen.includes(preset.key));
    if (presets.length < 1 || presets.length > 4 || presets.length !== chosen.length) {
      throw new InvalidInput("Choose 1 to 4 configurations");
    }
    const topK = integerField(form, "top_k", 1, 100);
    const result = await (await api()).POST(
      "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/evaluation-runs",
      {
        params: { path: scope(form) },
        body: {
          dataset_id: uuidField(form, "dataset_id"),
          dataset_version: integerField(form, "dataset_version", 1, 2147483647),
          configurations: presets.map(({ config }) =>
            config.kind === "long_context"
              ? config
              : { ...config, query_rewrite: "none" as const, top_k: topK },
          ),
        },
      },
    );
    if (!result.data) {
      if (result.response.status === 409) {
        return { error: "Five evaluations are already queued or running in this workspace. Wait for one to finish." };
      }
      return formError(result);
    }
    target = `${base(form)}/runs/${result.data.id}`;
    return {};
  });
  if (target) {
    refresh();
    redirect(target);
  }
  return state;
}
