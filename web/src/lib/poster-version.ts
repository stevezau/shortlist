import type { Collection } from "@/lib/types";

/** When the row's uploaded image was stored, or "" without one. */
export function posterImageVersion(poster: Collection["poster"] | undefined): string {
  // `in` type-checks before and after api-schema.d.ts is rebuilt with the field.
  return poster && "image_version" in poster && typeof poster.image_version === "string" ? poster.image_version : "";
}
