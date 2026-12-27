import os
import secrets

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials


basic_auth = HTTPBasic(realm="Dellivery Ops")


def auth_enabled():
    return bool(
        os.getenv("APP_BASIC_USER")
        or os.getenv("APP_BASIC_PASSWORD")
    )


def verify_basic_auth(
    credentials: HTTPBasicCredentials = Depends(basic_auth),
):
    expected_user = os.getenv("APP_BASIC_USER")
    expected_password = os.getenv("APP_BASIC_PASSWORD")

    if not expected_user or not expected_password:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Basic Auth credentials are not configured",
        )

    valid_user = secrets.compare_digest(
        credentials.username.encode("utf-8"),
        expected_user.encode("utf-8"),
    )
    valid_password = secrets.compare_digest(
        credentials.password.encode("utf-8"),
        expected_password.encode("utf-8"),
    )

    if not (valid_user and valid_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": 'Basic realm="Dellivery Ops"'},
        )
