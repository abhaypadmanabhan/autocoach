import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import ts from "typescript";

const srcRoot = new URL("../src/", import.meta.url);

// Node >= 22.15: run app TSX with the existing TypeScript dependency, no bundler.
registerHooks({
  resolve(specifier, context, nextResolve) {
    let url;
    if (specifier.startsWith("@/")) {
      url = new URL(specifier.slice(2), srcRoot);
    } else if (specifier.startsWith(".") && context.parentURL) {
      url = new URL(specifier, context.parentURL);
    }

    if (url?.href.startsWith(srcRoot.href)) {
      if (!/\.[^/]+$/.test(url.pathname)) {
        for (const suffix of [".ts", ".tsx", "/index.ts", "/index.tsx"]) {
          const candidate = new URL(url.href + suffix);
          if (existsSync(candidate)) return nextResolve(candidate.href, context);
        }
      }
      return nextResolve(url.href, context);
    }

    try {
      return nextResolve(specifier, context);
    } catch (error) {
      // Next exposes extensionless subpaths such as next/link as .js files.
      if (error.code === "ERR_MODULE_NOT_FOUND" && /^[\w@][^:]*\//.test(specifier) && !specifier.endsWith(".js")) {
        return nextResolve(`${specifier}.js`, context);
      }
      throw error;
    }
  },
  load(url, context, nextLoad) {
    if (url.startsWith(srcRoot.href) && /\.tsx?$/.test(url)) {
      const { outputText } = ts.transpileModule(readFileSync(new URL(url), "utf8"), {
        fileName: new URL(url).pathname,
        compilerOptions: {
          jsx: ts.JsxEmit.ReactJSX,
          module: ts.ModuleKind.ESNext,
          target: ts.ScriptTarget.ESNext,
        },
      });
      return { format: "module", source: outputText, shortCircuit: true };
    }
    return nextLoad(url, context);
  },
});
