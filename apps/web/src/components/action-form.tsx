"use client";

import Link from "next/link";
import { startTransition, useActionState, useEffect, useRef, type ReactNode } from "react";

import type { FormState } from "@/lib/api";
import { Button } from "@/components/ui";
import { SecretValue } from "@/components/secret-value";

type Action = (state: FormState, form: FormData) => Promise<FormState>;

/**
 * A form bound to a Server Action that reports its outcome inline. Unlike a
 * plain form action, it keeps the user's input when the action fails and
 * resets only after a success, when the server has re-rendered the defaults.
 */
export function ActionForm({
  action,
  submit,
  pending = "Saving…",
  variant = "primary",
  confirm,
  className = "flex flex-wrap items-end gap-3",
  children,
}: {
  action: Action;
  submit: string;
  pending?: string;
  variant?: "primary" | "secondary" | "danger";
  confirm?: string;
  className?: string;
  children?: ReactNode;
}) {
  const [state, formAction, isPending] = useActionState(action, {});
  const form = useRef<HTMLFormElement>(null);
  useEffect(() => {
    if (state.ok) {
      form.current?.reset();
    }
  }, [state]);
  return (
    <form
      ref={form}
      // Without JavaScript the browser posts the action directly.
      action={formAction}
      className={className}
      onSubmit={(event) => {
        event.preventDefault();
        if (confirm && !window.confirm(confirm)) {
          return;
        }
        const data = new FormData(event.currentTarget);
        startTransition(() => formAction(data));
      }}
    >
      {children}
      <Button type="submit" variant={variant} disabled={isPending}>
        {isPending ? pending : submit}
      </Button>
      {state.error ? (
        <p role="alert" className="w-full text-sm text-red-700">
          {state.error}
        </p>
      ) : null}
      {state.ok ? (
        <p role="status" className="w-full text-sm text-emerald-700">
          {state.ok}
          {state.link ? (
            <>
              {" "}
              <Link href={state.link.href} className="underline">
                {state.link.label}
              </Link>
            </>
          ) : null}
        </p>
      ) : null}
      {state.secret ? <SecretValue value={state.secret} /> : null}
    </form>
  );
}
