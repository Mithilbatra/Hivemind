"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { LogoMark } from "@/components/Logo";
import { api, setToken } from "@/lib/api";
import { useTitle } from "@/lib/hooks";

export default function Login() {
  useTitle("Sign in");
  const router = useRouter();
  const [u, setU] = useState("admin");
  const [p, setP] = useState("");
  const [err, setErr] = useState("");
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    try {
      const r = await api<{ token: string }>("/auth/login", { method: "POST", json: { username: u, password: p } });
      setToken(r.token);
      router.replace("/");
    } catch (e) { setErr((e as Error).message); }
  }
  return (
    <form onSubmit={submit}>
      <div className="brandblock">
        <LogoMark size={56} />
        <h1>Sign in to Hivemind</h1>
      </div>
      <div className="card">
        <div className="field"><label htmlFor="username">Username</label>
          <input id="username" name="username" autoComplete="username" value={u} onChange={(e) => setU(e.target.value)} autoFocus /></div>
        <div className="field"><label htmlFor="password">Password</label>
          <input id="password" name="password" type="password" autoComplete="current-password" value={p} onChange={(e) => setP(e.target.value)} /></div>
        {err && <div className="banner bad">{err}</div>}
        <button className="primary block">Sign in</button>
      </div>
    </form>
  );
}
