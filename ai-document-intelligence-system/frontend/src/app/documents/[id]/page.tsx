import { DocumentInspector } from "@/features/documents/DocumentInspector";

export default async function DocumentDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return <DocumentInspector documentId={id} />;
}
