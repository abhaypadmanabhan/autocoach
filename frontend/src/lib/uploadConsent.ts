// Whether this user agreed, on this device, to their files going to outside AI companies.
// The server keeps the real record; this only decides whether to show the consent screen.
// Kept per user, so one student's answer never counts for another on a shared computer.
const key = (userId: string) => `autocoach.upload-consent.${userId}`;

export function hasUploadConsent(userId: string | null): boolean {
  try {
    return userId !== null && localStorage.getItem(key(userId)) === "yes";
  } catch {
    return false; // Storage is blocked: ask each time.
  }
}

export function setUploadConsent(userId: string | null, agreed: boolean): void {
  if (userId === null) return;
  try {
    if (agreed) localStorage.setItem(key(userId), "yes");
    else localStorage.removeItem(key(userId));
  } catch {
    // Storage is blocked: the next upload asks again.
  }
}
