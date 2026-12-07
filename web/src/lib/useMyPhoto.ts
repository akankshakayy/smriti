import { useEffect, useState } from "react";

import * as api from "../api/endpoints";
import type { User } from "../api/types";

/** My photo as an object URL, or undefined (initials). Reloaded whenever the photo
 *  changes version, so the header, sidebar and Settings show a new photo at once (14.16). */
export function useMyPhoto(user: Pick<User, "has_photo" | "photo_version">): string | undefined {
  const [photo, setPhoto] = useState<string>();
  const version = user.has_photo ? (user.photo_version ?? "1") : null;
  useEffect(() => {
    if (!version) {
      setPhoto(undefined);
      return;
    }
    let url: string | undefined;
    let live = true;
    api.myPhotoUrl(version).then(
      (u) => {
        url = u;
        if (live) setPhoto(u);
        else URL.revokeObjectURL(u);
      },
      () => live && setPhoto(undefined),
    );
    return () => {
      live = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [version]);
  return photo;
}
