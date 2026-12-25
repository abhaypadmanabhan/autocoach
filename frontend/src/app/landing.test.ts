import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import LandingPage from "./page";

const hiddenStyle = /style="[^"]*\bopacity:\s*0\s*(?:;|")/;

test("landing navigation and sign-in links use readable body typography", () => {
  const source = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

  for (const [name, expectedLinks] of [["Nav", 3], ["Footer", 1]] as const) {
    const body = source.match(new RegExp(`^function ${name}\\(\\) \\{([\\s\\S]*?)^\\}`, "m"))?.[1];
    assert.ok(body, `${name} must be present`);
    const links = [
      ...body.matchAll(/NAV_LINKS\.map\([\s\S]*?<a\b[\s\S]*?className="([^"]*)"/g),
      ...body.matchAll(/<Link\s+href="\/login"\s+className="([^"]*)"/g),
    ];
    assert.equal(links.length, expectedLinks, `${name} must cover each NAV_LINKS mapping and sign-in link`);

    for (const [, className] of links) {
      for (const forbidden of ["font-mono", "uppercase", "tracking-[", "text-[11px]", "text-[10.5px]"]) {
        assert.ok(!className.includes(forbidden), `${name} link must not use ${forbidden}`);
      }
      assert.ok(className.includes("text-[15px]"), `${name} link must use 15px text`);
      assert.ok(className.includes("text-[var(--fg-secondary)]"), `${name} link must use secondary ink`);
      assert.ok(className.includes("hover:text-[var(--fg-primary)]"), `${name} link must retain primary hover ink`);
    }
  }
});

test("the landing hero and both calls to action are visible before JavaScript", () => {
  const html = renderToStaticMarkup(createElement(LandingPage));
  const hero = html.match(/<section\b[^>]*>[\s\S]*?<\/section>/)?.[0];
  assert.ok(hero, "landing page must render a hero section");
  assert.match(hero, /Read it once\./);
  assert.match(hero, /Remember it/);
  assert.match(hero, /for good\./);
  assert.match(hero, /AutoCoach turns any PDF or slide deck/);
  assert.match(hero, /href="\/signup"[^>]*>Start free/);
  assert.match(hero, /href="#how"[^>]*>See how it works/);
  assert.doesNotMatch(hero, hiddenStyle, "hero content must not wait for hydration to appear");
});

test("every initially hidden landing element has a reduced-motion reveal fallback", () => {
  const html = renderToStaticMarkup(createElement(LandingPage));
  const hiddenElements = (html.match(/<[^>]+>/g) ?? []).filter((tag) => hiddenStyle.test(tag));
  assert.ok(hiddenElements.length > 0, "below-the-fold scroll reveals remain in place");
  for (const tag of hiddenElements) {
    assert.match(tag, /\bdata-reveal=""/, "hidden element must opt into the CSS fallback");
  }
});

test("reduced motion overrides reveal opacity and transform even without JavaScript", () => {
  const css = readFileSync(new URL("./globals.css", import.meta.url), "utf8");
  const rule = css.match(/@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{\s*\[data-reveal\]\s*\{([^}]+)\}/)?.[1];
  assert.ok(rule, "reduced-motion media query must include the reveal fallback");
  assert.match(rule, /opacity:\s*1\s*!important\s*;/);
  assert.match(rule, /transform:\s*none\s*!important\s*;/);
});
