import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import globals from "globals";
import tseslint from "typescript-eslint";

// `--destructive` is a fill colour; as text it is under 4.5:1 (see index.css).
const RESTRICTED_SYNTAX = [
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
];

// A key typed at its call site can drift from the one that invalidates it. Spreads of a `queryKeys` entry pass.
const HAND_WRITTEN_QUERY_KEY = {
  selector: "Property[key.name='queryKey'] > ArrayExpression > Literal:first-child",
  message: "Add the key to queryKeys in lib/queries.ts and use it from there.",
};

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
      "no-restricted-syntax": ["error", ...RESTRICTED_SYNTAX, HAND_WRITTEN_QUERY_KEY],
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
    // Where the keys are written, and the tests that read a cache by its literal key.
    files: ["src/lib/queries.ts", "src/test/**"],
    rules: {
      "no-restricted-syntax": ["error", ...RESTRICTED_SYNTAX],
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
