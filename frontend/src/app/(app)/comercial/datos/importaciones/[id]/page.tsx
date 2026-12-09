import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { ImportDetailView } from "@/modules/commercial/imports/import-detail";

export const metadata: Metadata = { title: "Importación · Inteligencia Comercial" };

export default async function ImportPage({ params, searchParams }: PageProps<"/comercial/datos/importaciones/[id]">) {
  const { id } = await params;
  const jobId = Number(id);
  if (!Number.isSafeInteger(jobId) || jobId <= 0) notFound();
  // `?fila=` is the staged row's id (F1.8, from Calidad): only a positive integer counts, anything else is ignored.
  const { fila } = await searchParams;
  const rowId = typeof fila === "string" && /^[1-9]\d{0,15}$/.test(fila) ? Number(fila) : undefined;
  return <ImportDetailView jobId={jobId} rowId={rowId} />;
}
