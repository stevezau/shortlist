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
    // shadcn/ui primitives export cva variant objects next to their
    // components by design; fast-refresh purity doesn't apply to them.
    files: ["src/components/ui/**/*.tsx"],
    rules: {
      "react-refresh/only-export-components": "off",
    },
  },
);
