import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, unwrap } from "../api/client";
import { keys } from "../live";
import { ErrorNotice, Loading } from "../ui";

/** Development sign-in as one of the seeded test users (ADR-0016, Q-016). */
export function SignIn() {
  const queryClient = useQueryClient();
  const users = useQuery({
    queryKey: ["dev-users"],
    queryFn: () => unwrap(api.GET("/api/auth/dev-users")),
  });
  const signIn = useMutation({
    mutationFn: (email: string) => unwrap(api.POST("/api/auth/dev-login", { body: { email } })),
    onSuccess: (user) => {
      queryClient.clear();
      queryClient.setQueryData(keys.me, user);
    },
  });

  return (
    <main className="narrow">
      <h1>Travel Planner</h1>
      <p>Sign in as a test user.</p>
      {users.isPending ? <Loading what="test users" /> : null}
      {users.error ? <ErrorNotice error={users.error} retry={() => void users.refetch()} /> : null}
      {signIn.error ? <ErrorNotice error={signIn.error} /> : null}
      <ul className="plain">
        {users.data?.map((user) => (
          <li key={user.id}>
            <button
              type="button"
              disabled={signIn.isPending}
              onClick={() => signIn.mutate(user.email)}
            >
              {user.display_name}
            </button>{" "}
            <small>{user.email}</small>
          </li>
        ))}
      </ul>
    </main>
  );
}
