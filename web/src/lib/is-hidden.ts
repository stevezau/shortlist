/** Whether a class such as `hidden lg:block` keeps this element off the screen at the window's current width. */
export function isHidden(element: Element): boolean {
  return getComputedStyle(element).display === "none";
}
