/** First-run tour (14.14): seen once per person on this browser. Kept apart from
 *  WelcomeTour so the layout can check it without loading the tour. */
export const tourKey = (userId: string) => `smriti.tour.${userId}`;
