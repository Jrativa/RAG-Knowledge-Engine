import { Input, Label, Select } from "@/components/ui";
import type { IndexingInput } from "@/lib/validate";

/** Inputs for an indexing profile, prefilled with an existing or preset profile. */
export function IndexingFields({ initial }: { initial: IndexingInput }) {
  return (
    <fieldset className="grid w-full gap-3 sm:grid-cols-2">
      <legend className="mb-2 text-sm text-zinc-600">
        The worker accepts only profiles it can run exactly. The defaults use the
        pinned local model. A remote model needs character chunks no larger than
        its token window.
      </legend>
      <Label>
        Embedding model ID
        <Input name="embedding_model_id" required maxLength={255} defaultValue={initial.embedding_model_id} />
      </Label>
      <Label>
        Model revision
        <Input name="embedding_model_revision" required maxLength={255} defaultValue={initial.embedding_model_revision} />
      </Label>
      <Label>
        Dimensions
        <Input name="embedding_dimensions" type="number" required min={1} max={65536} defaultValue={initial.embedding_dimensions} />
      </Label>
      <Label>
        Chunk unit
        <Select name="chunk_unit" defaultValue={initial.chunk_unit}>
          <option value="tokens">Tokens (local model only)</option>
          <option value="characters">Characters (any model)</option>
        </Select>
      </Label>
      <Label>
        Chunk size
        <Input name="chunk_size" type="number" required min={1} max={8192} defaultValue={initial.chunk_size} />
      </Label>
      <Label>
        Chunk overlap
        <Input name="chunk_overlap" type="number" required min={0} max={8191} defaultValue={initial.chunk_overlap} />
      </Label>
    </fieldset>
  );
}
