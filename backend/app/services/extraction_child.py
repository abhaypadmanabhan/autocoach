"""Private parser entry point, invoked with a timeout by safe_files."""
import json
import logging
import resource
import sys


def main():
    memory, kind, path, caps_json, mode = sys.argv[1:]
    logging.disable(logging.CRITICAL)
    warning = False
    try:
        resource.setrlimit(resource.RLIMIT_AS, (int(memory), int(memory)))
    except (ValueError, OSError):
        if mode != "local":
            raise
        warning = True
    caps = json.loads(caps_json)
    try:
        if kind == "pptx-check":
            from app.services.file_validation import check_zip
            check_zip(path, caps["unzipped_bytes"])
            print(json.dumps({"valid": True, "memory_limit_warning": warning}))
            return
        from app.services.text_extraction import extract_pdf_pages, extract_pptx_slides
        if kind == "pdf":
            result = extract_pdf_pages(path, max_pages=caps["pdf_pages"])
        elif kind == "pptx":
            result = extract_pptx_slides(path, max_slides=caps["pptx_slides"], max_unzipped=caps["unzipped_bytes"])
        else:
            raise ValueError("This file could not be read.")
        print(json.dumps({"units": result.units, "count": result.count,
                          "truncated": result.truncated, "memory_limit_warning": warning}))
    except Exception as error:
        # Parser exception messages may contain document text or enormous data.
        from app.services.file_validation import FileRejected
        message = str(error) if isinstance(error, FileRejected) else "This file could not be read."
        print(json.dumps({"error": message, "memory_limit_warning": warning}))


if __name__ == "__main__":
    main()
