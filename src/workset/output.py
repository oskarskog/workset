"""Plain, unwrapped text tables; machine-readable output remains JSON."""

from collections.abc import Iterable, Sequence

import typer


def print_table(headers: Sequence[str], rows: Iterable[Sequence[str]]) -> None:
    def cell(value: str) -> str:
        return value.replace("\r", r"\r").replace("\n", r"\n").replace("\t", r"\t")

    lines = [[cell(value) for value in headers]]
    lines.extend([cell(value) for value in row] for row in rows)
    if any(len(row) != len(headers) for row in lines):
        raise ValueError("Table rows must have the same number of columns as the header.")
    widths = [max(len(row[index]) for row in lines) for index in range(len(headers))]
    for row in lines:
        typer.echo(
            "  ".join(
                value.ljust(width) for value, width in zip(row, widths, strict=True)
            ).rstrip(),
            color=False,
        )
