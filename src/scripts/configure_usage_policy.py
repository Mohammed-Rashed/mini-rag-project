"""Operator CLI: apply a reviewed policy JSON file without exposing credentials."""
import argparse
import asyncio
import json
from pathlib import Path
from uuid import UUID
from db.session import postgres_pool
from helpers.config import get_settings
from services.usage_policy import UsageLimits
from services.usage_admin import configure_policy


async def run(args):
    if Path("/run/secrets/app_settings").is_file():
        from scripts.container_runtime import configure
        configure("api")
    settings=get_settings()
    limits=UsageLimits.model_validate(json.loads(args.file.read_text(encoding="utf-8")))
    async with postgres_pool(settings.DATABASE_URL) as sessions:
        async with sessions.begin() as session:
            revision=await configure_policy(session,args.org_id,limits,args.expected_revision)
    print("Usage policy saved; revision:",revision)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org-id",type=UUID,required=True)
    parser.add_argument("--file",type=Path,required=True)
    parser.add_argument("--expected-revision",type=int,required=True)
    args=parser.parse_args()
    if args.expected_revision<0:
        parser.error("expected-revision must be nonnegative")
    asyncio.run(run(args))


if __name__=="__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Policy update failed; check reviewed limits, org, revision and database configuration") from None
