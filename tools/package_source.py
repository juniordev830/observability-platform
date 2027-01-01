"""Build the source-only reproducible local demo bundle (not a release upload)."""
import argparse
import os
import stat
import tempfile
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
    "tests/test_event_counts_http.py",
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


MAX_SOURCE_BYTES = 2_000_000


def identity(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def source_identity(path: Path) -> tuple:
    info = path.lstat()
    if path.resolve() != path or not stat.S_ISREG(info.st_mode):
        raise ValueError(f"expected a regular source file: {path.name}")
    if info.st_size > MAX_SOURCE_BYTES:
        raise ValueError(f"source exceeds size limit: {path.name}")
    return identity(info)


def build(output: Path) -> None:
    assets = []
    for name in sorted(FILES):
        path = ROOT / name
        before = source_identity(path)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as source:
            if identity(os.fstat(source.fileno())) != before:
                raise ValueError(f"source changed: {name}")
            content = source.read(MAX_SOURCE_BYTES + 1)
            if len(content) > MAX_SOURCE_BYTES or identity(os.fstat(source.fileno())) != before:
                raise ValueError(f"source changed or exceeds size limit: {name}")
        if source_identity(path) != before:
            raise ValueError(f"source changed: {name}")
        assets.append((name, content, before))

    def confirm_sources() -> None:
        for name, _, expected in assets:
            if source_identity(ROOT / name) != expected:
                raise ValueError(f"source changed: {name}")

    version = next(content for name, content, _ in assets if name == "VERSION")
    if version.decode("utf-8").strip() != VERSION:
        raise ValueError("VERSION differs from bundle version")
    confirm_sources()
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".obs-package-", suffix=".zip", dir=output.parent)
    staged = Path(temporary)
    try:
        with os.fdopen(fd, "w+b") as stream:
            with ZipFile(stream, mode="w", compression=ZIP_STORED) as archive:
                for name, content, _ in assets:
                    member = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                    member.create_system = 3
                    member.external_attr = 0o100644 << 16
                    archive.writestr(member, content)
            stream.flush()
            os.fsync(stream.fileno())
            with ZipFile(stream) as archive:
                if archive.namelist() != sorted(FILES) or archive.testzip() is not None:
                    raise ValueError("invalid staged ZIP")
        confirm_sources()
        # Publish a complete ZIP only; link refuses existing destinations.
        os.link(staged, output)
    finally:
        staged.unlink()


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
