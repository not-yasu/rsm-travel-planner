import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Navigate, Route, Routes } from "react-router";

import { api, ApiError, unwrap } from "./api/client";
import { keys, newSession } from "./live";
import { SignIn } from "./pages/SignIn";
import { TripPage } from "./pages/TripPage";
import { Trips } from "./pages/Trips";
import { ErrorNotice, Loading } from "./ui";

export function App() {
  const queryClient = useQueryClient();
  const me = useQuery({
    queryKey: keys.me,
    queryFn: () => unwrap(api.GET("/api/me")),
    retry: false,
  });
  const signOut = useMutation({
    mutationFn: () => unwrap(api.POST("/api/auth/logout")),
    onSuccess: () => newSession(queryClient),
  });

  if (me.isPending) return <Loading what="your session" />;
  if (me.error && !(me.error instanceof ApiError && me.error.status === 401)) {
    return <ErrorNotice error={me.error} retry={() => void me.refetch()} />;
  }
  if (!me.data) return <SignIn />;

  return (
    <>
      <header className="topbar">
        <Link to="/">Travel Planner</Link>
        <span>
          {me.data.display_name} ({me.data.email}){" "}
          <button type="button" onClick={() => signOut.mutate()} disabled={signOut.isPending}>
            Sign out
          </button>
        </span>
      </header>
      <main>
        <Routes>
          <Route path="/" element={<Trips />} />
          <Route path="/trips/:tripId/*" element={<TripPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </main>
    </>
  );
}
