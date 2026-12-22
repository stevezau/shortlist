// Brand-inspired, hand-authored SVG marks for the services Shortlist talks to. Deliberately NOT the
// pixel-official logos (drop those into web/src/assets and swap these out for a launch): they're
// clean, recognizable stand-ins so a non-technical owner spots "Sonarr" or "Trakt" at a glance.
// Colours are each brand's own — logos can't be theme-tinted — so they live here, not in Tailwind.

import { useId } from "react";

interface GlyphProps {
  className?: string;
}

// Official-ish brand colours.
const TAUTULLI_AMBER = "#DBA11E";

export function TautulliGlyph({ className }: GlyphProps) {
  // Monitoring/analytics — an amber tile with a watch-activity pulse.
  return (
    <svg viewBox="0 0 24 24" className={className} aria-hidden="true">
      <rect x="2" y="2" width="20" height="20" rx="5" fill={TAUTULLI_AMBER} />
      <path
        d="M5 13h3l2-5 3 8 2-4h4"
        fill="none"
        stroke="#241a02"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function TmdbGlyph({ className }: GlyphProps) {
  // TMDB's mark is a rounded bar with a teal->green gradient. useId keeps the gradient id unique
  // per instance so two on one page can't collide.
  const gid = useId();
  return (
    <svg viewBox="0 0 24 24" className={className} aria-hidden="true">
      <defs>
        <linearGradient id={gid} x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#01B4E4" />
          <stop offset="1" stopColor="#90CEA1" />
        </linearGradient>
      </defs>
      <rect
        x="2"
        y="6.5"
        width="20"
        height="11"
        rx="2.5"
        fill={`url(#${gid})`}
      />
      <text
        x="12"
        y="14.6"
        textAnchor="middle"
        fontSize="6"
        fontWeight="700"
        fontFamily="Arial, sans-serif"
        fill="#032541"
      >
        TMDB
      </text>
    </svg>
  );
}

export function ImdbGlyph({ className }: GlyphProps) {
  // IMDb's mark: black "IMDb" on the signature yellow, rounded rect.
  return (
    <svg viewBox="0 0 24 24" className={className} aria-hidden="true">
      <rect x="2" y="6.5" width="20" height="11" rx="2.5" fill="#F5C518" />
      <text
        x="12"
        y="14.7"
        textAnchor="middle"
        fontSize="6.5"
        fontWeight="800"
        fontFamily="Arial, sans-serif"
        fill="#000"
      >
        IMDb
      </text>
    </svg>
  );
}

export function MdblistGlyph({ className }: GlyphProps) {
  // MDBList's mark: white "MDB" on its signature blue, rounded rect — a ratings aggregator.
  return (
    <svg viewBox="0 0 24 24" className={className} aria-hidden="true">
      <rect x="2" y="6.5" width="20" height="11" rx="2.5" fill="#2b6cb0" />
      <text
        x="12"
        y="14.6"
        textAnchor="middle"
        fontSize="6"
        fontWeight="800"
        fontFamily="Arial, sans-serif"
        fill="#fff"
      >
        MDB
      </text>
    </svg>
  );
}

export function TraktGlyph({ className }: GlyphProps) {
  // Trakt's mark: a red circle with a light ring — recognizable by colour at small sizes.
  return (
    <svg viewBox="0 0 24 24" className={className} aria-hidden="true">
      <circle cx="12" cy="12" r="10" fill="#ED1C24" />
      <circle
        cx="12"
        cy="12"
        r="6"
        fill="none"
        stroke="#fff"
        strokeWidth="1.6"
        opacity="0.9"
      />
    </svg>
  );
}

export function SonarrGlyph({ className }: GlyphProps) {
  // Sonarr's mark: a light-blue rounded tile with an "S" — TV downloads.
  return (
    <svg viewBox="0 0 24 24" className={className} aria-hidden="true">
      <rect x="2" y="2" width="20" height="20" rx="5" fill="#35C5F4" />
      <text
        x="12"
        y="17"
        textAnchor="middle"
        fontSize="13"
        fontWeight="800"
        fontFamily="Arial, sans-serif"
        fill="#0b2b3a"
      >
        S
      </text>
    </svg>
  );
}

export function RadarrGlyph({ className }: GlyphProps) {
  // Radarr's mark: a gold rounded tile with an "R" — movie downloads.
  return (
    <svg viewBox="0 0 24 24" className={className} aria-hidden="true">
      <rect x="2" y="2" width="20" height="20" rx="5" fill="#FFC230" />
      <text
        x="12"
        y="17"
        textAnchor="middle"
        fontSize="13"
        fontWeight="800"
        fontFamily="Arial, sans-serif"
        fill="#3a2c00"
      >
        R
      </text>
    </svg>
  );
}
