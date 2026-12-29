import { useEffect, useRef } from "react";

/**
 * For a sign-in that sends the owner to another tab to copy something: puts the cursor in the box when they
 * come back, unless they are typing somewhere else. `leave` when they go, `forget` when the sign-in restarts.
 */
export function useFocusOnReturn() {
  const field = useRef<HTMLInputElement>(null);
  const away = useRef(false);
  useEffect(() => {
    const back = () => {
      const typing = document.activeElement?.matches("input, textarea, select");
      if (away.current && !typing) field.current?.focus();
      away.current = false;
    };
    window.addEventListener("focus", back);
    return () => window.removeEventListener("focus", back);
  }, []);
  return {
    field,
    leave: () => {
      away.current = true;
    },
    forget: () => {
      away.current = false;
    },
  };
}
