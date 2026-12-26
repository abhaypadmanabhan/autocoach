"""Parser-only validation with no clients, settings or credentials."""
from zipfile import ZipFile, BadZipFile
from dataclasses import dataclass

MAX_EMBEDDED_CHARACTERS = 2_000_000


@dataclass(frozen=True)
class ExtractionResult:
    units: list[dict]
    count: int
    truncated: bool = False

    def __iter__(self):
        """Keep the public units/count unpacking contract while carrying the flag."""
        yield self.units
        yield self.count


class FileRejected(ValueError):
    pass


def check_zip(source, max_unzipped: int, max_entries: int = 10000) -> None:
    try:
        with ZipFile(source) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            if "[Content_Types].xml" not in names or not any(n.startswith("ppt/") for n in names):
                raise FileRejected("This file could not be read as a PPTX document.")
            if len(entries) > max_entries or sum(e.file_size for e in entries) > max_unzipped:
                raise FileRejected("This presentation expands beyond the file safety limit.")
            actual = 0
            for entry in entries:
                with archive.open(entry) as stream:
                    while chunk := stream.read(64 * 1024):
                        actual += len(chunk)
                        if actual > max_unzipped:
                            raise FileRejected("This presentation expands beyond the file safety limit.")
    except (BadZipFile, RuntimeError, OSError) as error:
        raise FileRejected("This file could not be read as a PPTX document.") from error
