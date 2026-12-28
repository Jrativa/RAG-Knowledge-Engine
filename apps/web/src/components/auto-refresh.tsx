"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

/** Re-render the page periodically while work is pending and the tab is visible. */
export function AutoRefresh({ active, seconds = 3 }: { active: boolean; seconds?: number }) {
  const router = useRouter();
  useEffect(() => {
    if (!active) {
      return;
    }
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        router.refresh();
      }
    }, seconds * 1000);
    return () => window.clearInterval(timer);
  }, [active, seconds, router]);
  return null;
}
