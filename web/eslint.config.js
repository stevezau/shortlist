import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist", "node_modules"] },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2022,
      globals: globals.browser,
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "react-refresh/only-export-components": [
        "warn",
        { allowConstantExport: true },
      ],
      "@typescript-eslint/no-explicit-any": "error",
      // `--destructive` is a fill colour; as text it is under 4.5:1 (see index.css).
      "no-restricted-syntax": [
        "error",
        {
          selector: "Literal[value=/text-destructive(?!-)/]",
          message: "text-destructive is the fill colour. Use text-destructive-text for words.",
        },
        {
          selector: "TemplateElement[value.raw=/text-destructive(?!-)/]",
          message: "text-destructive is the fill colour. Use text-destructive-text for words.",
        },
        {
          selector: "JSXAttribute[name.name='type'][value.value='number']",
          message: "Use NumberInput, which holds what is typed until the box is left.",
        },
      ],
      // Honor the `_`-prefix convention for intentionally-unused bindings — e.g. a mock's typed
      // parameter that exists only to satisfy a call signature, or a deliberately-ignored catch var.
      "@typescript-eslint/no-unused-vars": [
        "error",
        {
          argsIgnorePattern: "^_",
          varsIgnorePattern: "^_",
          caughtErrorsIgnorePattern: "^_",
        },
      ],
      "@typescript-eslint/consistent-type-imports": [
        "error",
        { prefer: "type-imports" },
      ],
    },
  },
  {
    // lib is what components and pages are built from; an import back the other way is a cycle in waiting.
    files: ["src/lib/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-imports": [
        "error",
        { patterns: [{ group: ["@/components/**", "@/pages/**"], message: "src/lib must not import from the UI." }] },
      ],
    },
  },
  {
    // The one number box and the hook's own test. The hold's rating box is left live: it answers a bad
    // number with a message instead of raising it to the minimum, which would send almost every match.
    files: ["src/components/number-input.tsx", "src/components/request-holds-field.tsx", "src/test/use-number-buffer.test.tsx"],
    rules: {
      "no-restricted-syntax": "off",
    },
  },
  {
    // shadcn/ui primitives export cva variant objects next to their
    // components by design; fast-refresh purity doesn't apply to them.
    files: ["src/components/ui/**/*.tsx"],
    rules: {
      "react-refresh/only-export-components": "off",
    },
  },
);
