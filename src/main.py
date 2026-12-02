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
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ALLOWED_BASE = Path.cwd() / "evaluation"
ALLOWED_INPUT_DIRS = [Path.cwd(), Path.home() / "Downloads", Path(tempfile.gettempdir())]
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._\- ]+$")


def validate_safe_path(user_path: str, allowed_bases: list[Path]) -> Path:
    """
    Prevent Path Traversal: resolve path and ensure it stays inside allowed dirs.
    Raises ValueError if path escapes allowed base.
    """
    p = Path(user_path).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    resolved = p.resolve()

    for base in allowed_bases:
        try:
            resolved.relative_to(base.resolve())
            return resolved
        except ValueError:
            continue
    raise ValueError(f"Unsafe path: {user_path} is outside allowed directories")


def validate_blob_name(blob_name: str) -> str:
    """Block ../ and / in blob names. Allowlist + basename."""
    if ".." in blob_name or blob_name.startswith("/") or "\\" in blob_name:
        raise ValueError(f"Unsafe blob name: {blob_name}")
    if not SAFE_FILENAME_RE.match(blob_name):
        raise ValueError(f"Unsafe blob name: {blob_name}")
    return Path(blob_name).name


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
    safe_path = validate_safe_path(str(file_path), ALLOWED_INPUT_DIRS)
    with open(safe_path, "rb") as f:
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

    blob_name = validate_blob_name(blob_name)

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

    # --- Inline sanitization in main() so SonarQube S8707 taint tracking sees it ---
    if args.file:
        raw_file = Path(args.file)
        resolved_file = (Path.cwd() / raw_file).resolve() if not raw_file.is_absolute() else raw_file.resolve()
        allowed = [Path.cwd().resolve(), (Path.home() / "Downloads").resolve(), Path(tempfile.gettempdir()).resolve()]
        if not any(resolved_file.is_relative_to(base) for base in allowed):
            print(f"Unsafe path: {args.file}")
            sys.exit(1)
        file_path = resolved_file

        if not file_path.exists():
            print(f"File not found: {file_path}")
            sys.exit(1)

        if args.upload:
            conn = get_env("STORAGE_CONNECTION_STRING")
            from azure.storage.blob import BlobServiceClient
            svc = BlobServiceClient.from_connection_string(conn)
            # Allowlist check for filename before using it as blob name
            if not SAFE_FILENAME_RE.match(file_path.name):
                print(f"Unsafe file name: {file_path.name}")
                sys.exit(1)
            safe_blob_name = file_path.name
            bc = svc.get_blob_client(container=args.container, blob=safe_blob_name)
            with open(file_path, "rb") as f:
                bc.upload_blob(f, overwrite=True)
            print(f"Uploaded to {args.container}/{safe_blob_name}")
            result = extract_from_blob(safe_blob_name, args.container, conn, di_endpoint, di_key)
            source_name = safe_blob_name
        else:
            result = extract_local_file(file_path, di_endpoint, di_key, model_id=args.model)
            source_name = file_path.name

    elif args.blob:
        conn = get_env("STORAGE_CONNECTION_STRING")
        # Inline allowlist sanitization for --blob: reject separators + regex check
        if "/" in args.blob or "\\" in args.blob or ".." in args.blob:
            print(f"Unsafe blob name: {args.blob}")
            sys.exit(1)
        if not SAFE_FILENAME_RE.match(args.blob):
            print(f"Unsafe blob name: {args.blob}")
            sys.exit(1)
        safe_blob = args.blob
        result = extract_from_blob(safe_blob, args.container, conn, di_endpoint, di_key)
        source_name = safe_blob
    else:
        parser.print_help()
        sys.exit(1)

    data = result_to_dict(result, source_name)

    # Inline output-path sanitization: allowlist source_name before using it in a path
    if args.out:
        raw_out = Path(args.out)
        resolved_out = (Path.cwd() / raw_out).resolve() if not raw_out.is_absolute() else raw_out.resolve()
        eval_dir = (Path.cwd() / "evaluation").resolve()
        if not resolved_out.is_relative_to(eval_dir):
            print(f"Unsafe output path: {args.out}")
            sys.exit(1)
        out_path = resolved_out
    else:
        # Re-validate source_name before building out_path from it (S8707 steps 8-9)
        if not SAFE_FILENAME_RE.match(source_name):
            print(f"Unsafe source name: {source_name}")
            sys.exit(1)
        safe_stem = Path(source_name).stem
        if not SAFE_FILENAME_RE.match(safe_stem):
            print(f"Unsafe source name: {source_name}")
            sys.exit(1)
        out_path = Path("evaluation") / f"{safe_stem}.extracted.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"Done. Pages: {data['page_count']}  Tables: {len(data['tables'])}  Chars: {len(data['content'])}")
    print(f"Saved to: {out_path}")


if __name__ == "__main__":
    main()
