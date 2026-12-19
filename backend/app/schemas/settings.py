"""User-settings + device-token schemas (preference sync + APNs registration).

Preferences are stored as one JSONB blob so the ~20 heterogeneous client keys
(appearance + notification toggles + general prefs, currently @AppStorage on iOS)
can evolve without a schema change. The push service reads the `notify_*` keys.
"""

import re

from pydantic import BaseModel, field_validator
from typing import Any, Dict, Optional


class UserSettingsResponse(BaseModel):
    preferences: Dict[str, Any] = {}


class UpdateUserSettingsRequest(BaseModel):
    preferences: Dict[str, Any]


#: Generous on purpose: Apple does not fix a token's length, and simulator tokens are longer than
#: a phone's 64 characters.
MAX_DEVICE_TOKEN_CHARS = 400
_DEVICE_TOKEN_RE = re.compile(r"(?:[0-9a-fA-F]{2})+")


class DeviceUnregisterRequest(BaseModel):
    """DELETE: the token is not checked, so a junk row stored before the check can be detached."""

    token: str                       # hex-encoded APNs device token
    platform: str = "ios"
    environment: Optional[str] = None  # sandbox | production


class DeviceRegisterRequest(DeviceUnregisterRequest):
    @field_validator("token")
    @classmethod
    def _token_is_hex(cls, value: str) -> str:
        token = value.strip()
        if len(token) > MAX_DEVICE_TOKEN_CHARS or not _DEVICE_TOKEN_RE.fullmatch(token):
            raise ValueError("token must be an APNs device token: even-length hex")
        return token


class DeviceRegisterResponse(BaseModel):
    registered: bool
