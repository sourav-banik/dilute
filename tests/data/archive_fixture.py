"""Build a small N-PORT quarter through the same converter as a real archive."""

import csv
from io import StringIO
from zipfile import ZipFile

from src.data.nport import TABLES
from src.data.process import process_archive


def write_quarter(root, period, tables):
    archive = root / f"{period}.zip"
    with ZipFile(archive, "w") as output:
        for name, columns in TABLES.items():
            text = StringIO()
            writer = csv.DictWriter(text, fieldnames=columns, delimiter="\t", lineterminator="\n")
            writer.writeheader()
            writer.writerows(tables[name])
            output.writestr(f"{name}.tsv", text.getvalue())
    process_archive(archive, root / "processed/nport" / period)
