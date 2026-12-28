import { Label, Textarea } from "@/components/ui";

/** Document checkboxes and the cases editor shared by create and publish. */
export function CorpusFields({
  documents,
  checked,
  cases,
}: {
  documents: { id: string; filename: string }[];
  checked: readonly string[];
  cases: string;
}) {
  return (
    <>
      <fieldset className="w-full">
        <legend className="mb-2 text-sm font-medium text-zinc-700">
          Corpus: ready documents to evaluate against (1 to 100)
        </legend>
        {documents.length === 0 ? (
          <p className="text-sm text-zinc-600">Upload documents and wait until they are ready.</p>
        ) : (
          <div className="grid gap-1 sm:grid-cols-2">
            {documents.map((doc) => (
              <label key={doc.id} className="flex items-center gap-2 text-sm">
                <input type="checkbox" name="document_ids" value={doc.id} defaultChecked={checked.includes(doc.id)} />
                <span>
                  {doc.filename} <code className="font-mono text-xs text-zinc-500">{doc.id}</code>
                </span>
              </label>
            ))}
          </div>
        )}
      </fieldset>
      <Label className="w-full">
        Cases (JSON, 1 to 12)
        <Textarea name="cases" required rows={14} spellCheck={false} defaultValue={cases} />
      </Label>
      <p className="text-xs text-zinc-500">
        Each case has a unique <code>id</code> and a <code>query</code>. <code>relevance</code> maps
        corpus document IDs to grades 0 to 3. <code>reference_answer</code> and{" "}
        <code>expected_abstention</code> are optional and score generation.
      </p>
    </>
  );
}
