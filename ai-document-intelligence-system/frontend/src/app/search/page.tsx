import { AppShell } from "@/components/layout/AppShell";
import { SearchWorkspace } from "@/features/search/SearchWorkspace";

export default function SearchPage() {
  return (
    <AppShell
      title="Hybrid Search"
      description="Combine keyword relevance and pgvector semantic matching across extracted documents."
    >
      <SearchWorkspace />
    </AppShell>
  );
}
