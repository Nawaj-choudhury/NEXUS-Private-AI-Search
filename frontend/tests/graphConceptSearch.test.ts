import assert from "node:assert/strict";
import test from "node:test";

import { searchGraphConcept } from "../src/services/graphConceptSearch.ts";

test("searching a graph concept reveals Search and submits that concept", async () => {
  const calls: string[] = [];

  await searchGraphConcept("  machine learning  ", {
    navigateToSearch: () => calls.push("navigate"),
    closeGraph: () => calls.push("close-graph"),
    focusSearch: () => calls.push("focus-search"),
    search: async (concept) => calls.push(`search:${concept}`),
  });

  assert.deepEqual(calls, [
    "navigate",
    "close-graph",
    "focus-search",
    "search:machine learning",
  ]);
});

test("blank graph concept does not navigate or submit a search", async () => {
  const calls: string[] = [];

  await searchGraphConcept("  ", {
    navigateToSearch: () => calls.push("navigate"),
    closeGraph: () => calls.push("close-graph"),
    focusSearch: () => calls.push("focus-search"),
    search: async (concept) => calls.push(`search:${concept}`),
  });

  assert.deepEqual(calls, []);
});
