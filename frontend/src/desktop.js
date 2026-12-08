/* The desktop window's bridge, when there is one.
 *
 * In the desktop app (`python -m ad_journal.desktop`) the window is a
 * pywebview window, which puts the launcher's Python methods on
 * `window.pywebview.api` and fires `pywebviewready` once they are
 * there. In a browser there is no such object and this returns null, so
 * the Sync button simply is not drawn: the sync needs SYNC_SECRET, and
 * a browser page has no business holding it.
 */

import { useEffect, useState } from "react";

const bridge = () =>
  typeof window !== "undefined" && window.pywebview && window.pywebview.api
    ? window.pywebview.api
    : null;

export function useDesktop() {
  const [api, setApi] = useState(bridge);
  useEffect(() => {
    if (api) return undefined;
    const ready = () => setApi(bridge());
    window.addEventListener("pywebviewready", ready);
    return () => window.removeEventListener("pywebviewready", ready);
  }, [api]);
  return api;
}
