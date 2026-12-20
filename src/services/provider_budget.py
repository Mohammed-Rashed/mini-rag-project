from contextvars import ContextVar

# A metered invocation is one upstream attempt; schema fallback needs a new reservation.
budgeted_call = ContextVar("budgeted_provider_call", default=False)
