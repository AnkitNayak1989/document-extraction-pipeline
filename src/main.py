"""
Document Extraction Pipeline - src/main.py
On-demand Blob + Document Intelligence extraction

Flow:
  1. Upload PDF to Blob container (submissions-eager / submissions-lazy)
  2. Call Document Intelligence prebuilt-layout
  3. Extract text + tables + paragraphs
  4. Save JSON to evaluation/ or local output

Env vars (set in .env, never commit keys):
  DI_ENDPOINT
  DI_KEY
  STORAGE_CONNECTION_STRING
  STORAGE_CONTAINER  (default: submissions-eager)

Usage:
  python src/main.py --blob <blob-name-in-container>
  python src/main.py --file ./sample.pdf --upload
  python src/main.py --file ./sample.pdf --local-only
"""

import argparse
import json
import os
import sys
from pathlib import Path
from datetime import datetime, timezone

# Optional dotenv - works without it
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def get_env(name: str, default: str = "") -> str:
    val = os.getenv(name, default)
    if not val:
        print(f"Missing env var: {name}. Set it in .env or export it.")
        sys.exit(1)
    return val


def extract_local_file(file_path: Path, di_endpoint: str, di_key: str, model_id: str = "prebuilt-layout"):
    """Extract from a local file using Document Intelligence."""
    from azure.ai.documentintelligence import DocumentIntelligenceClient
    from azure.core.credentials import AzureKeyCredential

    client = DocumentIntelligenceClient(
        endpoint=di_endpoint,
        credential=AzureKeyCredential(di_key),
    )

    with open(file_path, "rb") as f:
        poller = client.begin_analyze_document(
            model_id=model_id,
            body=f,
            content_type="application/octet-stream",
        )

    result = poller.result()
    return result


def extract_from_blob(blob_name: str, container: str, connection_string: str, di_endpoint: str, di_key: str):
    """Download blob to temp, then extract. Avoids SAS URL complexity."""
    from azure.storage.blob import BlobServiceClient
    import tempfile

    blob_service = BlobServiceClient.from_connection_string(connection_string)
    blob_client = blob_service.get_blob_client(container=container, blob=blob_name)

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        data = blob_client.download_blob().readall()
        tmp.write(data)
        tmp_path = Path(tmp.name)

    try:
        return extract_local_file(tmp_path, di_endpoint, di_key)
    finally:
        tmp_path.unlink(missing_ok=True)


def result_to_dict(result, source_name: str) -> dict:
    """Normalize DI result to our pipeline JSON format."""
    pages = []
    for page in (result.pages or []):
        pages.append({
            "page_number": page.page_number,
            "width": page.width,
            "height": page.height,
            "unit": page.unit,
            "lines": [line.content for line in (page.lines or [])],
        })

    tables = []
    for table in (result.tables or []):
        cells = []
        for cell in (table.cells or []):
            cells.append({
                "row_index": cell.row_index,
                "column_index": cell.column_index,
                "content": cell.content,
                "row_span": cell.row_span,
                "column_span": cell.column_span,
            })
        tables.append({
            "row_count": table.row_count,
            "column_count": table.column_count,
            "cells": cells,
        })

    # Flattened text for search / LLM prompt
    full_text = result.content or ""

    return {
        "source": source_name,
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "model_id": "prebuilt-layout",
        "page_count": len(pages),
        "content": full_text,
        "pages": pages,
        "tables": tables,
        "paragraphs": [
            {"role": p.role, "content": p.content}
            for p in (result.paragraphs or [])
        ],
        "key_value_pairs": [
            {"key": kv.key.content if kv.key else "", "value": kv.value.content if kv.value else ""}
            for kv in (result.key_value_pairs or [])
        ] if hasattr(result, "key_value_pairs") else [],
    }


def main():
    parser = argparse.ArgumentParser(description="Extract PDF via Document Intelligence")
    parser.add_argument("--blob", help="Blob name in container, e.g. SUB-2026-001.pdf")
    parser.add_argument("--file", help="Local PDF path")
    parser.add_argument("--container", default=os.getenv("STORAGE_CONTAINER", "submissions-eager"))
    parser.add_argument("--upload", action="store_true", help="Upload --file to Blob first")
    parser.add_argument("--out", help="Output JSON path, default: evaluation/<stem>.extracted.json")
    parser.add_argument("--model", default="prebuilt-layout")
    args = parser.parse_args()

    di_endpoint = get_env("DI_ENDPOINT")
    di_key = get_env("DI_KEY")

    if args.file:
        file_path = Path(args.file)
        if not file_path.exists():
            print(f"File not found: {file_path}")
            sys.exit(1)

        if args.upload:
            conn = get_env("STORAGE_CONNECTION_STRING")
            from azure.storage.blob import BlobServiceClient
            svc = BlobServiceClient.from_connection_string(conn)
            bc = svc.get_blob_client(container=args.container, blob=file_path.name)
            with open(file_path, "rb") as f:
                bc.upload_blob(f, overwrite=True)
            print(f"Uploaded to {args.container}/{file_path.name}")
            # Now extract from blob path for consistency
            result = extract_from_blob(file_path.name, args.container, conn, di_endpoint, di_key)
            source_name = file_path.name
        else:
            result = extract_local_file(file_path, di_endpoint, di_key, model_id=args.model)
            source_name = file_path.name

    elif args.blob:
        conn = get_env("STORAGE_CONNECTION_STRING")
        result = extract_from_blob(args.blob, args.container, conn, di_endpoint, di_key)
        source_name = args.blob
    else:
        parser.print_help()
        sys.exit(1)

    data = result_to_dict(result, source_name)

    out_path = Path(args.out) if args.out else Path("evaluation") / f"{Path(source_name).stem}.extracted.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"Done. Pages: {data['page_count']}  Tables: {len(data['tables'])}  Chars: {len(data['content'])}")
    print(f"Saved to: {out_path}")


if __name__ == "__main__":
    main()
