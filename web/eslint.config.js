import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import globals from "globals";
import tseslint from "typescript-eslint";

const restrictedSyntax = [
  // `--destructive` is a fill colour; as text it is under 4.5:1 (see index.css).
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

// A key typed twice drifts, and the invalidation that meant to match it stops matching.
const literalQueryKey = {
  selector: "Property[key.name='queryKey'] > ArrayExpression[elements.0.type='Literal']",
  message: "Add the key to queryKeys in lib/queries.ts and use it from there.",
};

// A mock that rewrites these can only agree with itself: keep the real ones with `importOriginal`.
const rewrittenApiErrors = [
  "ObjectExpression > Property[key.name='apiErrorMessage']",
  "ObjectExpression > Property[key.name='ApiError'][value.type='ClassExpression']",
  "ClassDeclaration[id.name='ApiError']",
].map((selector) => ({ selector, message: "Mock @/lib/api with importOriginal and replace only `api`." }));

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
      "no-restricted-syntax": ["error", ...restrictedSyntax, literalQueryKey],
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
    // Tests spell a key out to check which one was used.
    files: ["src/test/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-syntax": ["error", ...restrictedSyntax, ...rewrittenApiErrors],
    },
  },
  {
    // The one number box and the hook's own test. The hold's rating box is left live: it answers a bad
    // number with a message instead of raising it to the minimum, which would send almost every match.
    files: ["src/components/fields/number-input.tsx", "src/components/fields/request-holds-field.tsx", "src/test/lib/hooks/use-number-buffer.test.tsx"],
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
