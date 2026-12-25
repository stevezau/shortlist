/** The fonts arrive as CSS, which `build.license` doesn't read: it only sees what went into the JS. */
export const FONT_PACKAGES = ["@fontsource-variable/source-sans-3", "@fontsource/jetbrains-mono"];

interface Emitter {
  emitFile: (file: { type: "asset"; fileName: string; source: string }) => unknown;
}

/** A build plugin that ships each bundled font's licence beside the app. */
export function fontLicenses(readLicense: (packageName: string) => string) {
  return {
    name: "font-licenses",
    apply: "build" as const,
    generateBundle(this: Emitter) {
      for (const name of FONT_PACKAGES) {
        this.emitFile({
          type: "asset",
          fileName: `font-licenses/${name.split("/").pop()}.txt`,
          source: readLicense(name),
        });
      }
    },
  };
}
