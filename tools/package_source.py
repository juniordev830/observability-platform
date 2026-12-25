"""Build the source-only reproducible local demo bundle (not a release upload)."""
import argparse
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "README.md",
    "docs/ENGENHARIA_REVERSA.md",
    "docs/GUIA_DE_VALIDACAO.md",
    "docs/specs/001-filtros-incidentes.md",
    "docs/specs/event-category-filter.md",
    "docs/specs/resumo-retencao-eventos.md",
    "monitoring.py",
    "server.py",
    "telemetry.py",
    "tests/test_architecture_map.py",
    "tests/test_diagnostics_http.py",
    "tests/test_event_pagination.py",
    "tests/test_event_query_bounds.py",
    "tests/test_event_retention_summary.py",
    "tests/test_metric_overflow.py",
    "tests/test_metric_precision.py",
    "tests/test_monitoring.py",
    "tests/test_numeric_config_types.py",
    "tests/test_package_source.py",
    "tests/test_readiness.py",
    "tests/test_report.py",
    "tests/test_server.py",
    "tests/test_telemetry.py",
    "tools/package_source.py",
    "tools/resumo-http.awk",
    "tools/update_architecture.py",
    "VERSION",
)
VERSION = "0.1.0"


def build(output: Path) -> None:
    # Collect before creating any output, so a missing input leaves no ZIP.
    assets = []
    for name in sorted(FILES):
        path = ROOT / name
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"expected a regular source file: {name}")
        assets.append((name, path.read_bytes()))
    if (ROOT / "VERSION").read_text(encoding="utf-8").strip() != VERSION:
        raise ValueError("VERSION differs from bundle version")
    # Exclusive creation avoids replacing prior artifacts or following a symlink.
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, mode="x", compression=ZIP_STORED) as archive:
        for name, content in assets:
            member = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            archive.writestr(member, content)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,
                        default=ROOT / "dist" / f"observability-platform-{VERSION}-source.zip")
    args = parser.parse_args()
    try:
        build(args.output)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"source bundle: {exc}\n")
    print(args.output)


if __name__ == "__main__":
    main()
