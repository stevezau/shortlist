import { TitlePoster } from "@/components/title-poster";

/** Up to six posters in a line, each with its title for screen readers. */
export function PosterShelf({ picks }: { picks: { key: number; ratingKey: number | null | undefined; title: string }[] }) {
  return (
    <ul className="grid grid-cols-6 gap-1.5 sm:gap-2">
      {picks.slice(0, 6).map((pick) => (
        <li key={pick.key} className="min-w-0">
          <TitlePoster ratingKey={pick.ratingKey} className="aspect-[2/3] h-auto w-full sm:h-auto sm:w-full" />
          <span className="sr-only">{pick.title}</span>
        </li>
      ))}
    </ul>
  );
}
