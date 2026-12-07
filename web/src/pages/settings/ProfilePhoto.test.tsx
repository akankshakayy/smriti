import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { tokens } from "../../api/client";
import { App } from "../../App";
import { PhotoError } from "../../lib/photo";

// Profile photo (14.16): pick -> crop -> PUT /me/photo; errors shown; the new photo
// shows at once in the header, the sidebar and Settings; Remove photo works.
// The browser's image decoding is replaced here (jsdom has no canvas); the real
// decoding of every file type is checked by qa/photo_check.py in a real browser.

const photoLib = vi.hoisted(() => ({ read: vi.fn(), export: vi.fn() }));
vi.mock("../../lib/photo", async (original) => ({
  ...(await original<typeof import("../../lib/photo")>()),
  readPhoto: photoLib.read,
  exportPhoto: photoLib.export,
  drawCrop: () => undefined,
}));

const PREFS = {
  summary_language: null, notification_channel: "in_app", digest_time: null, home_page: "my_smriti",
  action_board_view: "mine", delivery_available: ["in_app"], digest_available: false, default_summary_language: "English",
  time_zone: null, default_time_zone: "Asia/Kolkata", muted_notifications: [], notification_kinds: [],
};  // prettier-ignore

function json(body: unknown, code = 200): Response {
  return new Response(JSON.stringify(body), { status: code, headers: { "Content-Type": "application/json" } });
}

type Sent = { method: string; url: string; size: number };

/** fetch for everything else; XMLHttpRequest for the upload (as the app uses). */
function serve(upload: { status: number; body: unknown }) {
  const photoGets: string[] = [];
  const sent: Sent[] = [];
  let deleted = false;
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
    const path = url.split("?")[0];
    if (path === "/api/auth/login") return Promise.resolve(json({ access_token: "a", refresh_token: "r", token_type: "bearer", expires_in: 900 }));
    if (path === "/api/auth/me") return Promise.resolve(json({ id: "u1", username: "asha", display_name: "Asha", role: "member", is_active: true, auth_provider: "local", has_photo: true, photo_version: "old1" }));
    if (path === "/api/me/preferences") return Promise.resolve(json(PREFS));
    if (path === "/api/me/photo" && init?.method === "DELETE") { deleted = true; return Promise.resolve(new Response(null, { status: 204 })); }
    if (path === "/api/me/photo") { photoGets.push(url); return Promise.resolve(new Response(new Blob([url]), { status: 200 })); }
    return Promise.resolve(json({ detail: "not found" }, 404));
  }));  // prettier-ignore
  class FakeXHR {
    status = 0;
    responseText = "";
    upload = { onprogress: null };
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    private method = "";
    private url = "";
    open(method: string, url: string) {
      this.method = method;
      this.url = url;
    }
    setRequestHeader() {}
    send(form: FormData) {
      const file = form.get("file") as File;
      sent.push({ method: this.method, url: this.url, size: file.size });
      this.status = upload.status;
      this.responseText = JSON.stringify(upload.body);
      setTimeout(() => this.onload?.(), 0);
    }
  }
  vi.stubGlobal("XMLHttpRequest", FakeXHR);
  let n = 0;
  URL.createObjectURL = () => `blob:photo-${++n}`;
  URL.revokeObjectURL = () => undefined;
  return { photoGets, sent, wasDeleted: () => deleted };
}

async function openProfile() {
  window.history.pushState({}, "", "/settings/profile");
  const user = userEvent.setup();
  render(<App />);
  await user.type(await screen.findByLabelText("Username or e-mail"), "asha");
  await user.type(screen.getByLabelText("Password"), "pw");
  await user.click(screen.getByRole("button", { name: /sign in/i }));
  await screen.findByRole("heading", { name: "Profile" });
  return user;
}

const picture = { source: {} as CanvasImageSource, width: 4032, height: 3024, close: () => undefined };

describe("Profile photo", () => {
  beforeEach(() => {
    sessionStorage.clear();
    tokens.clear();
    photoLib.read.mockReset();
    photoLib.export.mockReset();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("offers camera and gallery, crops, uploads with PUT and shows the new photo everywhere at once", async () => {
    const server = serve({ status: 200, body: { display_name: "Asha", has_photo: true, photo_version: "new2" } });
    photoLib.read.mockResolvedValue(picture);
    photoLib.export.mockResolvedValue(new File([new Uint8Array(180_000)], "photo.jpg", { type: "image/jpeg" }));
    const user = await openProfile();

    const input = screen.getByLabelText("Choose a photo") as HTMLInputElement;
    expect(input.accept).toBe("image/*,.heic,.heif");
    await waitFor(() => expect(document.querySelectorAll(".avatar img, .profile-photo img")).toHaveLength(3));
    const before = [...document.querySelectorAll<HTMLImageElement>(".avatar img, .profile-photo img")].map((i) => i.src);
    expect(server.photoGets.every((u) => u.endsWith("?v=old1"))).toBe(true);

    await user.upload(input, new File([new Uint8Array(4_000_000)], "IMG_0001.jpg", { type: "image/jpeg" }));
    const dialog = await screen.findByRole("dialog", { name: "Crop your photo" });
    expect(server.sent).toEqual([]); // nothing leaves before Save photo
    await user.click(within(dialog).getByRole("button", { name: "Zoom in" }));
    await user.click(within(dialog).getByRole("button", { name: "Save photo" }));

    expect(await screen.findByText("Photo saved.")).toBeInTheDocument();
    expect(server.sent).toEqual([{ method: "PUT", url: "/api/me/photo", size: 180_000 }]);
    expect(photoLib.export.mock.calls[0][1].zoom).toBeGreaterThan(1);
    // Header, sidebar and Settings ask for the new version (no cached old photo).
    await waitFor(() => expect(server.photoGets.filter((u) => u.endsWith("?v=new2")).length).toBeGreaterThanOrEqual(2));
    await waitFor(() => {
      const shown = [...document.querySelectorAll<HTMLImageElement>(".topbar .avatar img, .user-chip .avatar img, .profile-photo img")];
      expect(shown.map((img) => img.closest(".topbar, .user-chip, .profile-photo")?.classList[0])).toEqual([
        "topbar",
        "user-chip",
        "profile-photo",
      ]);
      // Every place switched to the new photo (none kept the old one).
      expect(shown.every((img) => !before.includes(img.src))).toBe(true);
    });
  });

  it("shows the server's reason when a photo is refused", async () => {
    serve({ status: 413, body: { detail: "Photo too large: at most 256 KB. Choose the photo again so it can be resized." } });
    photoLib.read.mockResolvedValue(picture);
    photoLib.export.mockResolvedValue(new File([new Uint8Array(10)], "photo.jpg", { type: "image/jpeg" }));
    const user = await openProfile();
    await user.upload(screen.getByLabelText("Choose a photo"), new File(["x"], "a.png", { type: "image/png" }));
    await user.click(await screen.findByRole("button", { name: "Save photo" }));
    expect(await screen.findByText(/Photo too large: at most 256 KB/)).toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Crop your photo" })).toBeInTheDocument(); // can try again
  });

  it("says plainly when a photo cannot be opened (e.g. a HEIC that cannot be converted)", async () => {
    serve({ status: 200, body: {} });
    photoLib.read.mockRejectedValue(new PhotoError("This HEIC photo could not be opened here. Choose a JPEG instead."));
    const user = await openProfile();
    await user.upload(screen.getByLabelText("Choose a photo"), new File(["x"], "IMG_0002.HEIC", { type: "" }));
    expect(await screen.findByText(/This HEIC photo could not be opened here. Choose a JPEG instead/)).toBeInTheDocument();
    expect(screen.queryByRole("dialog", { name: "Crop your photo" })).toBeNull();
  });

  it("removes the photo after asking", async () => {
    const server = serve({ status: 200, body: {} });
    const user = await openProfile();
    await user.click(await screen.findByRole("button", { name: "Remove photo" }));
    const dialog = await screen.findByRole("dialog", { name: "Remove your photo?" });
    await user.click(within(dialog).getByRole("button", { name: "Remove photo" }));
    expect(await screen.findByText("Photo removed.")).toBeInTheDocument();
    expect(server.wasDeleted()).toBe(true);
    await waitFor(() => expect(document.querySelectorAll(".avatar img, .profile-photo img")).toHaveLength(0));
  });
});
