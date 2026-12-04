import js from "@eslint/js";
import globals from "globals";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist", "node_modules", "coverage"] },
  js.configs.recommended,
  tseslint.configs.recommended,
  reactHooks.configs.flat.recommended,
  {
    files: ["src/**/*.{ts,tsx}"],
    languageOptions: { globals: globals.browser },
    plugins: { "react-refresh": reactRefresh },
    rules: {
      // Warning only: a hot reload of a file that also exports non-components falls back to a full reload
      "react-refresh/only-export-components": ["warn", { allowConstantExport: true }],
    },
  },
  {
    // nginx's njs runtime: `ngx` and `process` are its globals
    files: ["nginx/*.js"],
    languageOptions: { globals: { ngx: "readonly", process: "readonly" } },
  },
  {
    // Config files run in Node
    files: ["*.config.{js,ts}"],
    languageOptions: { globals: globals.node },
  },
);
