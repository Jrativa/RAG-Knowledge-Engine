import type { ComponentProps, ReactNode } from "react";

const control =
  "rounded-md border border-zinc-300 bg-white px-3 py-1.5 text-sm shadow-sm " +
  "focus:border-zinc-500 focus:outline-none focus:ring-2 focus:ring-zinc-200";

export function Input(props: ComponentProps<"input">) {
  return <input {...props} className={`${control} ${props.className ?? ""}`} />;
}

export function Textarea(props: ComponentProps<"textarea">) {
  return <textarea {...props} className={`${control} font-mono text-xs ${props.className ?? ""}`} />;
}

export function Select(props: ComponentProps<"select">) {
  return <select {...props} className={`${control} ${props.className ?? ""}`} />;
}

export function Label({ children, className = "", ...props }: ComponentProps<"label">) {
  return (
    <label
      {...props}
      className={`flex flex-col gap-1 text-sm font-medium text-zinc-700 ${className}`}
    >
      {children}
    </label>
  );
}

const buttons = {
  primary: "bg-zinc-900 text-white hover:bg-zinc-700",
  secondary: "border border-zinc-300 bg-white text-zinc-800 hover:bg-zinc-100",
  danger: "border border-red-300 bg-white text-red-700 hover:bg-red-50",
};

export function Button({
  variant = "primary",
  ...props
}: ComponentProps<"button"> & { variant?: keyof typeof buttons }) {
  return (
    <button
      {...props}
      className={
        `rounded-md px-3 py-1.5 text-sm font-medium disabled:opacity-50 ` +
        `${buttons[variant]} ${props.className ?? ""}`
      }
    />
  );
}

export function Card({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <section className="rounded-lg border border-zinc-200 bg-white p-5 shadow-sm">
      {title ? <h2 className="mb-4 text-base font-semibold">{title}</h2> : null}
      {children}
    </section>
  );
}

export function PageHeader({
  title,
  description,
}: {
  title: string;
  description?: ReactNode;
}) {
  return (
    <header className="mb-6">
      <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
      {description ? <p className="mt-1 text-sm text-zinc-600">{description}</p> : null}
    </header>
  );
}

export function Mono({ children }: { children: ReactNode }) {
  return <code className="font-mono text-xs text-zinc-600">{children}</code>;
}

export function Badge({ children }: { children: ReactNode }) {
  return (
    <span className="rounded-full bg-zinc-100 px-2 py-0.5 text-xs font-medium text-zinc-700">
      {children}
    </span>
  );
}

export function formatDate(value: string): string {
  return new Date(value).toLocaleString("en", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "UTC",
  }) + " UTC";
}
