"""Entry point for talking to the LMS (the real TKU iClass). See agent/iclass_client.py."""


# One error type for every iClass problem, so callers only need to catch this.
class LMSError(RuntimeError):
    pass


# Create the iClass connector (the rest of the agent never builds it directly).
def make_client(cfg: dict | None = None):
    from agent.iclass_client import RealTronClassClient
    return RealTronClassClient()
