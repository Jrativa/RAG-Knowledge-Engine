"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

/** A tab link, marked current when the path is the tab or, unless exact, below it. */
export function NavLink({
  href,
  exact = false,
  children,
}: {
  href: string;
  exact?: boolean;
  children: ReactNode;
}) {
  const path = usePathname();
  const current = exact ? path === href : path === href || path.startsWith(`${href}/`);
  return (
    <Link
      href={href}
      aria-current={current ? "page" : undefined}
      className={
        "-mb-px border-b-2 pb-2 " +
        (current ? "border-zinc-900 font-medium" : "border-transparent hover:border-zinc-400")
      }
    >
      {children}
    </Link>
  );
}
