"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Wordmark } from "@/components/Logo";
import { Runtime, Workers, api, request, setToken, token } from "@/lib/api";
import { usePoll } from "@/lib/hooks";

const NAV = [["/", "Overview"], ["/tasks", "Tasks"], ["/settings", "Settings"]] as const;

export default function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const router = useRouter();
  const [ready, setReady] = useState(false);
  const [menu, setMenu] = useState(false);
  const login = path === "/login";
  useEffect(() => {
    if (!login && !token()) router.replace("/login");
    else setReady(true);
  }, [login, router, path]);
  useEffect(() => setMenu(false), [path]);  // following a link closes the phone menu
  // Both need a login: on the login page a 401 would redirect to the login page, again and again.
  const { data: w, error: wErr } = usePoll(() => (login ? Promise.resolve(null) : api<Workers>("/health/workers")), login ? 0 : 10000, [login]);
  const { data: rt } = usePoll(() => (login ? Promise.resolve(null) : api<Runtime>("/settings")), 0, [login]);
  function signOut() {
    request("/auth/logout", { method: "POST" }).catch(() => {});  // server down: at least this browser forgets the token
    setToken(null);
    router.replace("/login");
  }
  if (login) return <main className="login">{children}</main>;
  if (!ready) return null;
  // The queue numbers live in Settings; the header only says whether anything can run.
  const down = !!wErr || w?.workers.length === 0;
  const health = down ? "No workers online: tasks wait in the queue" : w ? `${w.workers.length} worker${w.workers.length > 1 ? "s" : ""} online` : "Checking workers";
  return (
    <>
      <header className="top">
        <Link href="/" className="brand" aria-label="Hivemind home"><Wordmark /></Link>
        <nav id="nav" className={menu ? "open" : undefined}>
          {NAV.map(([href, label]) => {
            const on = href === "/" ? path === "/" : path.startsWith(href);
            return <Link key={href} href={href} aria-current={on ? "page" : undefined}>{label}</Link>;
          })}
        </nav>
        <Link href="/settings" className={`health${down ? " down" : w ? " up" : ""}`} title={health} aria-label={health}>
          {down && <span>Workers down</span>}
        </Link>
        <button onClick={signOut}>Sign out</button>
        <button className="menu-btn" aria-expanded={menu} aria-controls="nav" onClick={() => setMenu(!menu)}>Menu</button>
      </header>
      {rt?.agent_mode === "mock" && (
        <div className="demo" role="status">
          Demo mode (AGENT_MODE=mock): agents only write placeholder files. Set AGENT_MODE=cli and AGENT_COMMAND to run real agents.
        </div>
      )}
      <main>{children}</main>
    </>
  );
}
