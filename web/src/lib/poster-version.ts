import type { Collection } from "@/lib/types";

/** When the row's uploaded image was stored, or "" without one. */
export function posterImageVersion(poster: Collection["poster"] | undefined): string {
  return poster?.image_version ?? "";
}
