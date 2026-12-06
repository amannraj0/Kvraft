import { useState, type FormEvent } from "react";
import { api, ApiError, type Session } from "../api";

export function Login({ onSignedIn, guestAvailable }: { onSignedIn: (s: Session) => void; guestAvailable: boolean }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [showAdmin, setShowAdmin] = useState(!guestAvailable);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const s = await api.login(password);
      setPassword("");
      onSignedIn(s);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Sign-in failed");
    } finally {
      setBusy(false);
    }
  };

  const guest = async () => {
    setBusy(true);
    setError("");
    try {
      onSignedIn(await api.loginGuest());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't start a guest session");
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="login">
      <div className="login-card">
        <div className="brand">
          <img src="/favicon.svg" alt="" width={28} height={28} />
          <span>KVRaft</span>
        </div>
        {guestAvailable ? (
          <>
            <h1>A live, replicated database you can try</h1>
            <p className="muted">
              Three real servers keep your data consistent using the Raft consensus algorithm. Watch them replicate
              writes, run a load test, and cut a server off to see the cluster elect a new leader.
            </p>
            <button className="btn primary wide-btn" onClick={guest} disabled={busy}>
              {busy && !showAdmin ? "Starting…" : "Explore the live cluster"}
            </button>
            <p className="muted small fine">No sign-up. Guests can write keys that start with “guest:”; demo data resets every 30 minutes.</p>
          </>
        ) : (
          <>
            <h1>Sign in to the cluster dashboard</h1>
            <p className="muted">Watch leader elections and log replication live, and browse or edit keys.</p>
          </>
        )}
        {guestAvailable && !showAdmin && (
          <button className="btn ghost admin-toggle" onClick={() => setShowAdmin(true)}>
            Admin sign-in
          </button>
        )}
        {showAdmin && (
          <form onSubmit={submit} noValidate className={guestAvailable ? "admin-form" : ""}>
            <label htmlFor="password">Password</label>
            <input
              id="password"
              type="password"
              autoComplete="current-password"
              autoFocus={!guestAvailable}
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              aria-invalid={!!error}
              aria-describedby={error ? "login-error" : undefined}
            />
            <button className="btn primary wide-btn" type="submit" disabled={busy || !password}>
              {busy ? "Signing in…" : "Sign in"}
            </button>
          </form>
        )}
        {error && (
          <p id="login-error" className="form-error" role="alert">
            {error}
          </p>
        )}
      </div>
    </main>
  );
}
