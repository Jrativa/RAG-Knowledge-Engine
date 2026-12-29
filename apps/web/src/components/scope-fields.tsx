import { SERVICE_SCOPES, type ServiceScope } from "@/lib/validate";

const DESCRIPTIONS: Record<ServiceScope, string> = {
  "workspace:read": "Read the workspace",
  "members:read": "Read the member roster",
  "knowledge_bases:read": "Read knowledge bases and their settings",
  "knowledge_bases:write": "Create knowledge bases and change their settings",
  "retrieval:query": "Retrieve and generate answers",
  "documents:read": "Read documents and ingestion jobs",
  "documents:write": "Upload, reindex, and delete documents",
  "evaluations:read": "Read evaluation datasets and reports",
  "evaluations:write": "Create datasets and run evaluations",
};

/** Scope checkboxes, optionally limited to the scopes a ceiling allows. */
export function ScopeFields({
  name,
  legend,
  checked,
  allowed = SERVICE_SCOPES,
}: {
  name: string;
  legend: string;
  checked: readonly ServiceScope[];
  allowed?: readonly ServiceScope[];
}) {
  const shown = SERVICE_SCOPES.filter((scope) => allowed.includes(scope));
  return (
    <fieldset className="w-full">
      <legend className="mb-2 text-sm font-medium text-zinc-700">{legend}</legend>
      {shown.length === 0 ? (
        <p className="text-sm text-zinc-600">The account allows no scopes yet.</p>
      ) : (
        <div className="grid gap-2 sm:grid-cols-2">
          {shown.map((scope) => (
            <label key={scope} className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                name={name}
                value={scope}
                defaultChecked={checked.includes(scope)}
                className="mt-1"
              />
              <span>
                <code className="font-mono text-xs">{scope}</code>
                <span className="block text-zinc-600">{DESCRIPTIONS[scope]}</span>
              </span>
            </label>
          ))}
        </div>
      )}
    </fieldset>
  );
}
