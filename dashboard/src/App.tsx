import { useCallback, useEffect, useState } from "react";
import { api, setCsrf, type Session } from "./api";
import { Login } from "./components/Login";
import { Dashboard } from "./components/Dashboard";

export function App() {
  const [session, setSession] = useState<Session | null>(null);

  const apply = useCallback((s: Session) => {
    setCsrf(s.csrf);
    setSession(s);
  }, []);

  useEffect(() => {
    api.session().then(apply, () => apply({ authenticated: false }));
  }, [apply]);

  const signOut = useCallback(async () => {
    try {
      await api.logout();
    } finally {
      apply({ authenticated: false });
    }
  }, [apply]);

  const expired = useCallback(() => apply({ authenticated: false }), [apply]);

  if (session === null) return <div className="boot" aria-busy="true" />;
  if (!session.authenticated) return <Login onSignedIn={apply} guestAvailable={!!session.guestAvailable} />;
  return (
    <Dashboard
      session={session}
      readOnly={!!session.readOnly}
      canLoadTest={!!session.loadTest}
      onSignOut={signOut}
      onExpired={expired}
    />
  );
}
