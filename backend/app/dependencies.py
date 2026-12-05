from uuid import UUID

from fastapi import HTTPException, status


async def get_current_user() -> UUID:
    """Reject protected requests until verified user authentication is implemented."""
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication is not implemented yet.",
    )
