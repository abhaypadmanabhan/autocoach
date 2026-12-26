"""Private parser entry point, invoked with a timeout by safe_files."""
import json
import os
import resource
import sys


def main():
    memory, kind, path, caps_json = sys.argv[1:]
    try:
        resource.setrlimit(resource.RLIMIT_AS, (int(memory), int(memory)))
    except (ValueError, OSError):
        if os.environ.get("ENVIRONMENT", "production").strip().lower() not in {"development", "test"}:
            raise
        print("extraction.memory_limit_unavailable_development", file=sys.stderr)
    caps = json.loads(caps_json)
    try:
        if kind == "pptx-check":
            from app.services.safe_files import check_zip
            check_zip(path, caps["unzipped_bytes"])
            print(json.dumps({"valid": True}))
            return
        from app.services.text_extraction import extract_pdf_pages, extract_pptx_slides
        if kind == "pdf":
            units, count = extract_pdf_pages(path, max_pages=caps["pdf_pages"])
        elif kind == "pptx":
            units, count = extract_pptx_slides(path, max_slides=caps["pptx_slides"], max_unzipped=caps["unzipped_bytes"])
        else:
            raise ValueError("This file could not be read.")
        print(json.dumps({"units": units, "count": count}))
    except Exception as error:
        # Parser exception messages may contain document text or enormous data.
        from app.services.safe_files import FileRejected
        message = str(error) if isinstance(error, FileRejected) else "This file could not be read."
        print(json.dumps({"error": message}))


if __name__ == "__main__":
    main()
