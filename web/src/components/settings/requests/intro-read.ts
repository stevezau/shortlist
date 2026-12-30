/** Whether "How it works" has been dismissed on this browser. */
const READ_KEY = "shortlist.requests.intro-read";

export function wasIntroRead(): boolean {
  try {
    return localStorage.getItem(READ_KEY) === "1";
  } catch {
    return false;
  }
}

export function saveIntroRead(): void {
  try {
    localStorage.setItem(READ_KEY, "1");
  } catch {
    // Without storage it comes back next time.
  }
}
