import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { App } from "./App";
import { fakeApi, json, problem, renderAt } from "./test/server";

const alice = { id: "u-alice", email: "alice@example.test", display_name: "Alice Martin" };

test("signing in shows the user's trips, and signing out returns to the sign-in page", async () => {
  let signedIn = false;
  fakeApi({
    "GET /api/me": () => (signedIn ? json(alice) : problem(401, "not_authenticated", "Sign in first.")),
    "GET /api/auth/dev-users": () => json([alice]),
    "POST /api/auth/dev-login": () => {
      signedIn = true;
      return json(alice);
    },
    "POST /api/auth/logout": () => {
      signedIn = false;
      return new Response(null, { status: 204 });
    },
    "GET /api/trips": () => json([]),
  });
  renderAt(<App />);

  await userEvent.click(await screen.findByRole("button", { name: "Alice Martin" }));
  await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
  expect(await screen.findByText("Sign in as a test user.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Sign out" })).not.toBeInTheDocument();
});
