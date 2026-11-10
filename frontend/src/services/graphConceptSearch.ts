type GraphConceptSearchActions = {
  navigateToSearch: () => void;
  closeGraph: () => void;
  focusSearch: () => void;
  search: (concept: string) => Promise<void>;
};

export async function searchGraphConcept(
  concept: string,
  actions: GraphConceptSearchActions,
): Promise<void> {
  const query = concept.trim();
  if (!query) return;

  actions.navigateToSearch();
  actions.closeGraph();
  actions.focusSearch();
  await actions.search(query);
}
