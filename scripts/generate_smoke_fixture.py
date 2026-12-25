"""Rebuild the small, original-text PDF used by the deployed-stack smoke."""
from pathlib import Path
import textwrap


PAGES = (
    (
        "The Alder Field Station: water observations",
        "Alder Field Station is a fictional teaching garden. Its rain gauge stands in the open meadow, "
        "twelve metres from the nearest tree. The gauge opening is twenty centimetres above the ground. "
        "Keeping the opening level helps the team compare rain measurements between days.",
        "Mira reads the gauge each morning at eight o'clock. She records the depth in millimetres, "
        "empties the collector, and writes the date in a blue notebook. An empty collector after a dry "
        "night is recorded as zero, rather than left blank. A blank entry means that nobody took a reading.",
        "The garden's water tank holds six hundred litres. A painted line at one hundred and fifty "
        "litres marks the reserve. Below that line the team stops watering decorative beds. The reserve "
        "is kept for the young orchard trees. A mesh screen at the inlet catches leaves before water "
        "enters the tank. The screen is cleaned every Friday.",
        "On the first teaching day the gauge contained seven millimetres of rain. On the second day "
        "it contained three millimetres. The two-day rainfall total was therefore ten millimetres. "
        "The team adds daily depths to obtain a total; it does not average them when reporting the "
        "amount of rain over the whole period.",
    ),
    (
        "The Alder Field Station: soil and compost",
        "The teaching garden contains three soil beds. The sandy bed drains fastest because its large "
        "grains leave wider spaces for water. The clay bed drains slowest. The loam bed combines sand, "
        "silt and clay. Learners compare equal cups of water poured into equal volumes of each soil.",
        "Compost is made in a shaded wooden bay. Dry leaves supply carbon-rich material and fresh "
        "grass clippings supply nitrogen-rich material. The team mixes two buckets of dry leaves "
        "with one bucket of clippings. It turns the pile on Tuesdays to admit air. A sour smell is "
        "a signal to add dry leaves and turn the pile, rather than add more water.",
        "A probe measures the temperature at the centre of the compost pile. The station's target "
        "range is forty-five to sixty degrees Celsius during the active phase. The temperature is "
        "written on a green record sheet. The team wears gloves when handling unfinished compost "
        "and washes its hands before eating.",
        "A mulch layer covers the orchard soil. The layer is five centimetres deep and leaves a "
        "clear ring around each trunk. Mulch slows evaporation and reduces weed growth. It is kept "
        "away from the bark so that the trunk does not remain constantly damp. The mulch depth is "
        "checked on the first Monday of each month.",
    ),
    (
        "The Alder Field Station: wildlife and records",
        "Alder's pollinator survey follows a fixed route of four flower beds. Each bed is observed "
        "for five minutes, giving twenty minutes of observation for the entire route. Learners count "
        "visits to flowers rather than trying to recognise individual insects. They record the wind "
        "and cloud cover because weather can change how many insects visit.",
        "The team distinguishes three visitor groups: bees, butterflies and hoverflies. Hoverflies "
        "often remain almost still in the air before landing. Butterflies rest with large visible "
        "wings. Bees collect pollen on their bodies. Observers keep their distance and never handle "
        "the insects during the survey.",
        "Nest boxes face east at the edge of the orchard. Each box has a code beginning with the "
        "letter N, followed by a number. The team observes boxes from the path and does not open "
        "occupied boxes. A red mark in the notebook means the observation was interrupted; it does "
        "not mean that the box was empty.",
        "At the end of a teaching week, Jonas copies the paper records into a shared table. He keeps "
        "the original dates and units. If a value appears unusual, he checks the paper record and "
        "adds a note instead of silently replacing it. This preserves the difference between a "
        "measurement, a missing observation and a later correction. All people, places and "
        "measurements in this fixture were invented for this software check.",
    ),
)


def pdf_bytes() -> bytes:
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    page_ids = []
    for page in PAGES:
        lines = []
        for paragraph in page:
            lines.extend(textwrap.wrap(paragraph, width=84))
            lines.append("")
        stream = ["BT /F1 12 Tf 15 TL 50 790 Td"]
        for line in lines:
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream.append(f"({escaped}) Tj T*")
        stream.append("ET")
        content = "\n".join(stream).encode("ascii")
        page_id = len(objects) + 1
        page_ids.append(page_id)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents {page_id + 1} 0 R >>".encode())
        objects.append(f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream")
    objects[1] = f"<< /Type /Pages /Count {len(page_ids)} /Kids [{' '.join(f'{page_id} 0 R' for page_id in page_ids)}] >>".encode()
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


if __name__ == "__main__":
    target = Path(__file__).resolve().parent / "fixtures/stage-smoke.pdf"
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(pdf_bytes())
    print(f"stage-smoke.pdf: {len(PAGES)} pages, {target.stat().st_size} bytes")
