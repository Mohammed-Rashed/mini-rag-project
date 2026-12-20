"""Operator CLI: settle expired reservations and clear expired replay bodies."""
import argparse
import asyncio
from uuid import UUID
from pathlib import Path
from db.session import postgres_pool
from helpers.config import get_settings
from services.quota_service import QuotaService, scoped


async def run(org_id):
    if Path("/run/secrets/app_settings").is_file():
        from scripts.container_runtime import configure
        configure("api")
    settings=get_settings()
    async with postgres_pool(settings.DATABASE_URL) as sessions:
        service=QuotaService(sessions,settings)
        try:
            async with sessions.begin() as session:
                await scoped(session,org_id)
                await service.policy(session,org_id)
                count=await service.recover(session,org_id)
            print("Reconciled interrupted operations:",count)
        finally:
            await service.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org-id",type=UUID,required=True)
    try:
        asyncio.run(run(parser.parse_args().org_id))
    except Exception:
        raise SystemExit("Usage reconciliation failed; check org, policy, HMAC key and database configuration") from None
