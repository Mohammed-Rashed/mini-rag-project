"""Read-only reconciliation of the MR-08 metadata and files."""
from .migrate_legacy_data import main as run_migration


def main(argv=None):
    return run_migration(argv, validate_only=True)


if __name__ == "__main__":
    raise SystemExit(main())
