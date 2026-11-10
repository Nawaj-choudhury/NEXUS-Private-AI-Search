import { apiRequest } from "./api";

export type CrawlResponse = {
  pages_discovered: number;
  pages_fetched: number;
  pages_skipped: number;
  pages_failed: number;
  documents_indexed: number;
};

export async function indexPublicWebsite(url: string): Promise<CrawlResponse> {
  const response = await apiRequest("/api/crawl", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url }),
  });
  return response.json() as Promise<CrawlResponse>;
}
