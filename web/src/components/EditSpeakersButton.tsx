import { UserPen } from "lucide-react";

/** The id of the meeting page's Speakers card (plan 10.26). */
export const SPEAKERS_CARD_ID = "speakers";

/**
 * "Edit speakers" on the transcript (plan 10.26): owners and editors jump to the
 * speaker editor, where names, merges, splits and moved lines are corrected.
 * Nothing is shown to viewers, or before there are speakers to edit.
 */
export function EditSpeakersButton({
  canEdit, hasSpeakers, onOpen,
}: { canEdit: boolean; hasSpeakers: boolean; onOpen?: () => void }) {
  if (!canEdit || !hasSpeakers) return null;
  const focusCard = () => {
    const card = document.getElementById(SPEAKERS_CARD_ID);
    card?.scrollIntoView({ behavior: "smooth", block: "start" });
    card?.focus({ preventScroll: true });
  };
  const open = () => {
    if (!onOpen) return focusCard();
    onOpen(); // e.g. switch to the Speakers tab (14.9), then focus it once shown
    window.setTimeout(focusCard, 0);
  };
  return (
    <button type="button" className="btn btn-sm" onClick={open}>
      <UserPen size={15} /> Edit speakers
    </button>
  );
}
