// Lint configuration for the management UI.
//
// The rules are deliberately narrow: this is a type-checked React/TypeScript
// project, and `tsc` already covers most of what a linter would duplicate. What
// is enforced here is the class of mistake the compiler does not catch — an
// unused binding left behind by a refactor, a `console` call that would ship to
// the browser, or an `any` that erases a wire type.
import js from "@eslint/js";
import tseslint from "typescript-eslint";

export default tseslint.config(
  {
    ignores: ["dist/**", "node_modules/**", "src/gen/**", "*.tsbuildinfo"],
  },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
    },
    rules: {
      // `any` defeats the point of generated wire types; allow an explicit
      // escape hatch only where it is written as `unknown` and narrowed.
      "@typescript-eslint/no-explicit-any": "error",
      "@typescript-eslint/no-unused-vars": [
        "error",
        { argsIgnorePattern: "^_", varsIgnorePattern: "^_" },
      ],
      // The browser console is not a log sink: records go through the engine.
      "no-console": "error",
      eqeqeq: ["error", "smart"],
      "prefer-const": "error",
    },
  },
  {
    // Tests and the dev-only probe helpers may print and may need to construct
    // deliberately malformed frames.
    files: ["**/*.test.ts", "**/*.test.tsx", "src/api/testing.ts"],
    rules: {
      "no-console": "off",
      "@typescript-eslint/no-explicit-any": "off",
    },
  },
  {
    // Node build scripts run outside the browser, so Node globals exist there.
    files: ["scripts/**/*.mjs"],
    languageOptions: {
      globals: {
        process: "readonly",
        console: "readonly",
        __dirname: "readonly",
        __filename: "readonly",
      },
    },
  },
);
