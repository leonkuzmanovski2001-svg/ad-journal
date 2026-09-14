import React, { useState } from "react";
import { api } from "../api.js";

export default function SignIn({ onSignedIn }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.login(password);
      onSignedIn();
    } catch (e) {
      // Whatever the server said, and nothing more. It deliberately
      // does not distinguish a wrong password from an unconfigured one.
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="signin-wrap">
      <form className="signin" onSubmit={submit}>
        <div className="logo">
          <span>A</span>D
        </div>
        <h2>Sign in</h2>
        <p>One password. There is one account.</p>
        <input
          className="inp"
          type="password"
          autoFocus
          autoComplete="current-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder="Password"
        />
        {error && <div className="err">{error}</div>}
        <button className="save" type="submit" disabled={busy || !password}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
