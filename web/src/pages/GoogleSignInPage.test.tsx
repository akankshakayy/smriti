import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { GoogleSignInPage } from "./GoogleSignInPage";

const completeGoogle = vi.fn();
let status = "signed_out";
vi.mock("../auth/AuthContext", () => ({
  useAuth: () => ({ state: { status }, completeGoogle }),
}));

function page() {
  return render(
    <MemoryRouter initialEntries={["/signin/google"]}>
      <Routes>
        <Route path="/signin/google" element={<GoogleSignInPage />} />
        <Route path="/" element={<p>My Smriti</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("GoogleSignInPage", () => {
  afterEach(() => {
    completeGoogle.mockReset();
    status = "signed_out";
    window.history.replaceState(null, "", "/");
  });

  it("trades the one-time code once and removes it from the address bar", async () => {
    window.history.replaceState(null, "", "/signin/google#handoff=abc123");
    completeGoogle.mockImplementation(async () => {
      status = "signed_in";
    });
    const view = page();
    await waitFor(() => expect(completeGoogle).toHaveBeenCalledWith("abc123"));
    expect(window.location.hash).toBe("");
    view.rerender(
      <MemoryRouter initialEntries={["/signin/google"]}>
        <Routes>
          <Route path="/signin/google" element={<GoogleSignInPage />} />
          <Route path="/" element={<p>My Smriti</p>} />
        </Routes>
      </MemoryRouter>,
    );
    expect(completeGoogle).toHaveBeenCalledTimes(1);
  });

  it("says so when the code is missing or used up", async () => {
    window.history.replaceState(null, "", "/signin/google#handoff=old");
    completeGoogle.mockRejectedValue(new Error("401"));
    page();
    expect(await screen.findByRole("alert")).toHaveTextContent(/expired or was already used/);
    expect(screen.getByRole("link", { name: "Back to sign in" })).toBeInTheDocument();
  });
});
