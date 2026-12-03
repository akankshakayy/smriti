import { UserPen } from "lucide-react";

/** The id of the meeting page's Speakers card (plan 10.26). */
export const SPEAKERS_CARD_ID = "speakers";

/**
 * "Edit speakers" on the transcript (plan 10.26): owners and editors jump to the
 * speaker editor, where names, merges, splits and moved lines are corrected.
 * Nothing is shown to viewers, or before there are speakers to edit.
 */
export function EditSpeakersButton({ canEdit, hasSpeakers }: { canEdit: boolean; hasSpeakers: boolean }) {
  if (!canEdit || !hasSpeakers) return null;
  const open = () => {
    const card = document.getElementById(SPEAKERS_CARD_ID);
    card?.scrollIntoView({ behavior: "smooth", block: "start" });
    card?.focus({ preventScroll: true });
  };
  return (
    <button type="button" className="btn btn-sm" onClick={open}>
      <UserPen size={15} /> Edit speakers
    </button>
  );
}
