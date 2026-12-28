import type { FormState } from "@/lib/api";
import { InvalidInput } from "@/lib/validate";

/** Run a Server Action body and report invalid input next to the form. */
export async function guarded(body: () => Promise<FormState>): Promise<FormState> {
  try {
    return await body();
  } catch (error) {
    if (error instanceof InvalidInput) {
      return { error: error.message };
    }
    throw error;
  }
}
