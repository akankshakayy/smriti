import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { pageTitle } from "../lib/title";
import { onToast, toastError } from "../lib/toast";
import { AppFooter } from "./AppFooter";
import { EmailLink, PhoneLink } from "./ContactLink";
import { CrashBoundary } from "./CrashPage";

describe("quality checklist (14.18)", () => {
  it("names each page in the tab: page · item – Smriti", () => {
    expect(pageTitle("Meeting", "Weekly ops sync")).toBe("Meeting · Weekly ops sync – Smriti");
    expect(pageTitle("Meeting", undefined)).toBe("Meeting – Smriti");
    expect(pageTitle()).toBe("Smriti");
  });

  it("shows the version, the computed year and a support link", () => {
    render(<AppFooter version="0.1.0" release="r0041" supportEmail="help@example.com" year={2031} />);
    expect(screen.getByText("Smriti 0.1.0 · release r0041")).toBeInTheDocument();
    expect(screen.getByText("© 2031 Eko")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /help@example.com/ })).toHaveAttribute("href", "mailto:help@example.com");
  });

  it("uses this year when none is given, and points to the admin without a support address", () => {
    render(<AppFooter />);
    expect(screen.getByText(`© ${new Date().getFullYear()} Eko`)).toBeInTheDocument();
    expect(screen.getByText("For help, ask your Smriti admin.")).toBeInTheDocument();
  });

  it("makes e-mail addresses and phone numbers links", () => {
    render(<><EmailLink email="a@example.com" /><PhoneLink phone="+91 98765 43210" /></>);
    expect(screen.getByRole("link", { name: "a@example.com" })).toHaveAttribute("href", "mailto:a@example.com");
    expect(screen.getByRole("link", { name: "+91 98765 43210" })).toHaveAttribute("href", "tel:+919876543210");
  });

  it("says a failure with its reason", () => {
    const seen: string[] = [];
    const off = onToast((t) => seen.push(`${t.tone}:${t.text}`));
    toastError(new Error("Not allowed"), "Couldn't save");
    toastError(undefined);
    off();
    expect(seen).toEqual(["error:Couldn't save: Not allowed", "error:That didn't work."]);
  });

  it("shows a crash page with a way home instead of a blank screen", () => {
    const quiet = vi.spyOn(console, "error").mockImplementation(() => undefined);
    function Boom(): never {
      throw new Error("boom");
    }
    render(<CrashBoundary><Boom /></CrashBoundary>);
    expect(screen.getByRole("heading", { name: "Something went wrong" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Go to My Smriti/ })).toHaveAttribute("href", "/");
    expect(screen.getByRole("button", { name: /Try again/ })).toBeInTheDocument();
    expect(document.title).toBe("Something went wrong – Smriti");
    quiet.mockRestore();
  });
});
